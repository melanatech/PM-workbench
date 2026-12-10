#!/usr/bin/env python3
"""run_scheduled.py — the one entry point for unattended runs (cron, launchd, Task Scheduler). Standard library only.

An OS scheduler calls this instead of calling `claude` directly, so every unattended run gets the same
guardrails (Plan D):
  * state/PAUSE exists            -> nothing runs; logged as skipped-paused
  * more than --max-runs-per-day  -> nothing runs; logged as skipped-cap, with today's last failure in the note.
    The cap counts ok runs and failed runs of 5 minutes or more; a fast failure (gateway refused, over budget)
    does not use up a slot
  * the previous run still holds state/.scheduled.lock -> skipped-running (stale after 2 hours)
  * --if-new-inbox and nothing new in inbox/ since the last successful run -> skipped-nothing-new
  * --if-checkback-due and state/ship-checkbacks.json lists nothing -> skipped-nothing-new
  * --once-per-day and this task already logged `ok` today -> skipped-done-today (lets the installer add
    catch-up slots without running the job twice)
  * the engine's endpoint refuses a TCP connection after three tries -> skipped-offline (a laptop waking for
    maintenance often has no network yet; the next slot retries). Claude: ANTHROPIC_BASE_URL (environment,
    else ~/.claude/settings.json "env"). Cursor: CURSOR_API_ENDPOINT, else api2.cursor.sh. Codex: no probe.
  * otherwise it runs the engine in this folder:
      claude (default): `claude -p` with `--permission-mode dontAsk` (anything that would need an answer is
        denied; Claude Code 2.1+ has no `--permission-prompts` flag), an append-system-prompt that says nobody
        can answer (CLAUDE.md rule 22), and a narrow allow-list.
      cursor: the Cursor CLI (`cursor-agent` / `agent`, signed in once with `agent login`) in print mode, on
        the Cursor account instead of the Claude gateway. `--force` because print mode cannot ask; `--sandbox
        enabled` keeps shell writes inside the workspace and off the network; MCP servers stay unapproved, so
        nothing reaches Jira, Slack or Confluence. The rule 22 note goes in the prompt.
      codex: `codex exec` in the workspace-write sandbox, with the rule 22 note in the prompt. This script does
        not switch off MCP servers listed in ~/.codex/config.toml, so keep write-capable ones out of it for
        unattended runs. GoCode is the launcher in front of `claude` and `codex` (its shims), so both engines
        already run through it; it has no engine of its own.
    Pick the engine with --engine, PM_SCHED_ENGINE, or the list in ~/.pm-workbench/scheduler-engines (engine
    names in priority order, one or more per line; a later one runs only when the one before it is out of
    credits), so an installed LaunchAgent switches without a reinstall. With no list, Claude goes first and the
    first installed of codex, cursor is the fallback. The older one-word file ~/.pm-workbench/scheduler-engine
    still works.
    A non-zero exit appends a BLOCKED row to logs/run-log.csv so tomorrow's brief and the session-start notice
    (scripts/session_notice.py) show it. No desktop banners. Each prompt gets --timeout-minutes (default 45)
    of awake time; a run past that is killed, logged failed with exit 124, and BLOCKED, so a hung run cannot
    hold the lock and make the next job skip.
Script tasks (SCRIPT_TASKS) run a kit script directly: no `claude`, no model, no permission questions. They obey
state/PAUSE, take their own lock (state/.scheduled-script.lock, so a long model run never makes a weekly
measurement skip its slot), do not count toward --max-runs-per-day, and save their output to
state/scheduled/<task>.txt. A failure is logged and BLOCKED the same way.
Every invocation, run or skipped, is one row in logs/scheduled-runs.csv.

  python3 scripts/run_scheduled.py daily-brief
  python3 scripts/run_scheduled.py inbox-watch --if-new-inbox
  python3 scripts/run_scheduled.py metrics-snapshot
  python3 scripts/run_scheduled.py daily-brief --dry-run        # print the command, run nothing, log nothing
  python3 scripts/run_scheduled.py --list

Deep-mode workflows (prd-package, strategy-refresh, experiment-package) are deliberately not in TASKS:
unattended runs use Fast or Standard mode only.
"""
import argparse
import csv
import datetime
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOCK_STALE_SECONDS = 2 * 60 * 60
SCHEDULED_LOG = os.path.join("logs", "scheduled-runs.csv")
RUN_LOG = os.path.join("logs", "run-log.csv")
SEEN = os.path.join("state", "inbox-seen.json")
PAUSE = os.path.join("state", "PAUSE")
LOCK = os.path.join("state", ".scheduled.lock")
SCRIPT_LOCK = os.path.join("state", ".scheduled-script.lock")
SCRIPT_OUTPUT = os.path.join("state", "scheduled")
ENGINES = ("claude", "codex", "cursor")
FALLBACK_ENGINES = ("codex", "cursor")  # after Claude, the first one installed
ENGINE_FILE = os.path.join("~", ".pm-workbench", "scheduler-engine")
ENGINE_LIST_FILE = os.path.join("~", ".pm-workbench", "scheduler-engines")
ENGINE_LABELS = {"claude": "claude", "codex": "Codex CLI (codex)", "cursor": "Cursor CLI (cursor-agent)"}
SIGN_IN_HINTS = {"claude": "run `claude` once to sign in", "codex": "Codex CLI: run `codex login` once",
                 "cursor": "Cursor CLI: run `agent login` once"}
CURSOR_ENDPOINT = "https://api2.cursor.sh"
# A failed model run shorter than this did no model work and does not count toward the daily cap.
CAP_FAILED_SECONDS = 300

# task name -> list of prompts, run in order inside this one invocation
TASKS = {
    "daily-brief": ["/brief daily-brief"],
    "process-inbox": ["/capture process-inbox"],
    "inbox-watch": ["/capture process-inbox", "/todo propose queue"],
    "todo-sweep": ["/todo sweep"],
    "weekly-update-draft": ["/report weekly-update"],
    "okr-refresh": ["/report okr-refresh"],
    "jira-reconcile": ["/sync jira-reconcile"],
    "discovery-delta": ["/discover discovery what's new since the last run"],
    "monthly-review": ["/report monthly-review"],
    "usage-review": ["/report workbench-health"],
    "ship-signal-due": ["/report ship-signal start the first stage for each initiative listed in "
                        "state/ship-checkbacks.json; stop at the first gate"],
}
# task name -> kit script and its arguments, run with this python, no model (Plan E schedules)
SCRIPT_TASKS = {
    "ship-detect": ["scripts/ship_detect.py", "--refresh"],
    "metrics-snapshot": ["scripts/workbench_metrics.py", "--snapshot"],
    "workbench-health": ["scripts/workbench_health.py", "--rotate-if-needed"],
    "decisions-integrity": ["scripts/register_view.py", "integrity", "decisions"],
    "complaints-remeasure": ["scripts/workbench_complaints.py"],
    "editor-insights": ["scripts/editor_insights.py"],
}
# Deliberately short. Writes, edits and `python3 scripts/*` are already allowed (and scoped to outputs/, registers/,
# state/ and logs/) by .claude/settings.json, which also applies to `claude -p`; listing a bare Write or Edit here
# would widen that scope. This list only adds what settings.json does not already allow.
ALLOWED_TOOLS = ["Read", "Glob", "Grep", "Agent", "Bash(printf *)"]
UNATTENDED_NOTE = (
    "This is an unattended scheduled run. Nobody can answer questions. Follow CLAUDE.md rule 22: finish what "
    "you can, label every gap in the output, append a BLOCKED line to logs/run-log.csv for anything you needed, "
    "and stop. Use Fast or Standard execution mode only, never Deep. Never send, post or submit anything. "
    "Read only exports and files already in the workbench; do not use the browser.")


def p(*parts):
    return os.path.join(ROOT, *parts)


def now():
    return datetime.datetime.now()


def log_row(task, status, code="", seconds="", note=""):
    path = p(SCHEDULED_LOG)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.islink(path) or os.path.islink(os.path.dirname(path)):
        return
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    stamp = now()
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        if new:
            writer.writerow(["date", "time", "task", "status", "exit_code", "seconds", "note"])
        writer.writerow([stamp.date().isoformat(), stamp.strftime("%H:%M:%S"), task, status, code, seconds, note])


def log_blocked(task, note):
    """Make a failed run visible in tomorrow's brief and the session-start notice (both read BLOCKED lines)."""
    path = p(RUN_LOG)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.islink(path):
        return
    new = not os.path.exists(path) or os.path.getsize(path) == 0
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        if new:
            writer.writerow(["timestamp", "workflow", "approx_duration_min", "success", "note"])
        writer.writerow([now().isoformat(timespec="seconds"), f"scheduled:{task}", "", "blocked", f"BLOCKED: {note}"])


def todays_rows():
    path = p(SCHEDULED_LOG)
    if not os.path.isfile(path):
        return []
    today = now().date().isoformat()
    with open(path, newline="", encoding="utf-8", errors="replace") as handle:
        return [r for r in csv.DictReader(handle) if r.get("date") == today]


def runs_today(task_filter=None):
    """Model runs that count toward --max-runs-per-day: every ok run, and a failed run only when it spent
    real model time (CAP_FAILED_SECONDS or longer). A fast failure (gateway refused, over budget, bad flag)
    costs nothing, so it must not use up the slots a real run needs and then hide behind skipped-cap."""
    count = 0
    for r in todays_rows():
        if r.get("task") in SCRIPT_TASKS:
            continue
        if r.get("status") == "ok":
            count += 1
        elif r.get("status") == "failed":
            try:
                seconds = float(r.get("seconds") or 0)
            except ValueError:
                seconds = 0
            if seconds >= CAP_FAILED_SECONDS:
                count += 1
    return count


def last_failure_today():
    """Note of the most recent failed row today, so a skipped-cap row still names the cause."""
    for r in reversed(todays_rows()):
        if r.get("status") == "failed" and r.get("note"):
            return r["note"]
    return ""


def done_today(task):
    return any(r.get("task") == task and r.get("status") == "ok" for r in todays_rows())


def gateway_address(engine="claude"):
    """(host, port) the engine talks to, else None. Cursor: CURSOR_API_ENDPOINT or api2.cursor.sh, never the
    Claude gateway. Claude: ANTHROPIC_BASE_URL from the environment or ~/.claude/settings.json."""
    if engine == "codex":
        return None  # its provider lives in ~/.codex/config.toml; nothing to probe here
    if engine == "cursor":
        url = os.environ.get("CURSOR_API_ENDPOINT") or CURSOR_ENDPOINT
    else:
        url = os.environ.get("ANTHROPIC_BASE_URL")
    if not url:
        try:
            with open(os.path.join(os.path.expanduser("~"), ".claude", "settings.json"), encoding="utf-8") as handle:
                url = (json.load(handle).get("env") or {}).get("ANTHROPIC_BASE_URL")
        except (OSError, ValueError, AttributeError):
            url = None
    if not url:
        return None
    parsed = urllib.parse.urlparse(url)
    if not parsed.hostname:
        return None
    return parsed.hostname, parsed.port or (80 if parsed.scheme == "http" else 443)


def gateway_reachable(address, tries=3, wait=None):
    wait = float(os.environ.get("PM_SCHED_PROBE_WAIT", "20")) if wait is None else wait
    for attempt in range(tries):
        try:
            socket.create_connection(address, timeout=5).close()
            return True
        except OSError:
            if attempt < tries - 1:
                time.sleep(wait)
    return False


CREDIT_MARKERS = ("usage limit", "exceededbudget", "request higher limits", "out of credits", "insufficient credit",
                  "credit balance", "spend budget", "quota", "rate limit", "limit reached", "actionrequirederror")


def out_of_credits(output):
    """True when an engine's output says the account is out of credits or over a limit (not a task failure)."""
    text = (output or "").lower()
    return any(marker in text for marker in CREDIT_MARKERS)


def engine_installed(binary):
    return bool(binary) and (shutil.which(binary) is not None or os.path.isfile(binary))


def listed_engines():
    """Engine names from ~/.pm-workbench/scheduler-engines, in order (spaces, commas or lines; # starts a comment).
    None when there is no list; an unknown name stays in so the caller can refuse it."""
    try:
        with open(os.path.expanduser(ENGINE_LIST_FILE), encoding="utf-8") as handle:
            words = [w for line in handle for w in line.split("#")[0].replace(",", " ").split()]
    except OSError:
        return None
    return list(dict.fromkeys(w.lower() for w in words)) or None


def engine_order(flag, binaries=None):
    """An explicit --engine or PM_SCHED_ENGINE pins ONE engine. Otherwise a list in scheduler-engines sets the
    order: the first engine runs, the next only if it reports it is out of credits. With no list, a non-auto
    one-word scheduler-engine file pins one engine, and anything else means Claude first and the first installed
    of FALLBACK_ENGINES after it. Every run starts at the first engine again, so it switches back by itself when
    credits refresh. None means an unknown engine name."""
    binaries = binaries or {}
    explicit = flag or os.environ.get("PM_SCHED_ENGINE", "")
    listed = None if explicit else listed_engines()
    if listed:
        return listed if all(name in ENGINES for name in listed) else None
    pinned = chosen_engine(flag, default="auto")
    if pinned is None:
        return None
    if pinned != "auto":
        return [pinned]
    later = next((name for name in FALLBACK_ENGINES if engine_installed(binaries.get(name, name))), None)
    return ["claude", later] if later else ["claude"]


def failure_note(prompt, code, output, engine="claude"):
    tail = " ".join((output or "").strip().splitlines()[-2:])[:200]
    if "ExceededBudget" in (output or ""):
        return (f"{prompt} exited {code}: the model gateway says the account is over its spend budget. "
                f"Ask the gateway admin to reset or raise it, or put another engine in "
                f"~/.pm-workbench/scheduler-engines. {tail}")
    if "not logged in" in (output or "").lower():
        return (f"{prompt} exited {code}: the engine is not signed in "
                f"({SIGN_IN_HINTS.get(engine, 'sign in to it once')}). {tail}")
    return f"{prompt} exited {code}. {tail}"


def inbox_snapshot():
    found = {}
    base = p("inbox")
    for directory, names, files in os.walk(base):
        names[:] = [n for n in names if not n.startswith(".")]
        for name in files:
            if name.startswith("."):
                continue
            full = os.path.join(directory, name)
            found[os.path.relpath(full, ROOT)] = int(os.path.getmtime(full))
    return found


def inbox_has_new():
    try:
        with open(p(SEEN), encoding="utf-8") as handle:
            seen = json.load(handle)
    except (OSError, ValueError):
        seen = {}
    current = inbox_snapshot()
    return any(seen.get(path) != mtime for path, mtime in current.items())


def checkback_due():
    """True when state/ship-checkbacks.json (written by scripts/ship_detect.py) lists a launched initiative whose
    check_back date has come and that has no release folder yet."""
    try:
        with open(p("state", "ship-checkbacks.json"), encoding="utf-8") as handle:
            return bool(json.load(handle).get("due"))
    except (OSError, ValueError, AttributeError):
        return False


def remember_inbox():
    path = p(SEEN)
    if os.path.islink(os.path.dirname(path)) or os.path.islink(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(inbox_snapshot(), handle)


def take_lock(lock=LOCK):
    path = p(lock)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        if time.time() - os.path.getmtime(path) < LOCK_STALE_SECONDS:
            return False
        os.remove(path)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(str(os.getpid()))
    return True


def drop_lock(lock=LOCK):
    try:
        os.remove(p(lock))
    except OSError:
        pass


def build_command(claude, prompt, task=""):
    # dontAsk: unattended runs must not hang on permission prompts. Claude Code 2.1+
    # rejects the older --permission-prompts flag (unknown option).
    # -n names the saved session so a scheduled run reads as a job in the resume list.
    name = ["-n", f"scheduled: {task}"] if task else []
    return [claude, "-p", prompt, *name, "--permission-mode", "dontAsk",
            "--allowedTools", ",".join(ALLOWED_TOOLS), "--append-system-prompt", UNATTENDED_NOTE]


def plain_prompt(prompt):
    """An engine with no system-prompt flag (Cursor, Codex): the rule 22 note leads the prompt, and the router
    file is named in case print mode does not expand the slash command."""
    command, _, rest = prompt.lstrip("/").partition(" ")
    args = f" with the arguments `{rest}`" if rest else ""
    return (f"{UNATTENDED_NOTE}\n\nRun the workbench command `{prompt}`: read `.claude/commands/{command}.md` "
            f"and follow it{args}.")


cursor_prompt = plain_prompt  # the name older callers and tests use


def build_codex_command(codex, prompt):
    # exec is Codex's non-interactive mode. workspace-write keeps shell writes in the workspace and off the
    # network; --cd pins the workspace so a LaunchAgent's working directory does not matter.
    return [codex, "exec", "--sandbox", "workspace-write", "--cd", ROOT, "--skip-git-repo-check",
            plain_prompt(prompt)]


def build_cursor_command(agent, prompt, model=""):
    # --force: print mode cannot answer approvals. --sandbox enabled: shell stays in the workspace, no network.
    # No --approve-mcps, so MCP servers (Jira, Slack, Confluence) stay off in unattended runs.
    chosen = ["--model", model] if model else []
    return [agent, "-p", cursor_prompt(prompt), "--output-format", "text", "--force", "--trust",
            "--sandbox", "enabled", "--workspace", ROOT, *chosen]


def find_cursor_agent():
    for name in ("cursor-agent", "agent"):
        found = shutil.which(name)
        if found:
            return found
    fallback = os.path.join(os.path.expanduser("~"), ".local", "bin", "cursor-agent")
    return fallback if os.path.isfile(fallback) else "cursor-agent"


def chosen_engine(flag, default="claude"):
    """--engine, else PM_SCHED_ENGINE, else the first word of ~/.pm-workbench/scheduler-engine, else `default`."""
    value = flag or os.environ.get("PM_SCHED_ENGINE", "")
    if not value:
        try:
            with open(os.path.expanduser(ENGINE_FILE), encoding="utf-8") as handle:
                value = next((line.split()[0] for line in handle if line.strip() and not line.startswith("#")), "")
        except OSError:
            value = ""
    value = value.strip().lower() or default
    return value if value in ENGINES or value == default else None


def seed_catalog():
    """Python-only safety net: any archived file the model run did not catalogue still gets a searchable row
    (auto description from its name and text) so nothing is unfindable. Written descriptions stay the model's job."""
    script = p("scripts", "research_catalog.py")
    if not os.path.isfile(script):
        return
    try:
        subprocess.run([sys.executable, script, "seed", "--root", ROOT], cwd=ROOT, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=300, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def run_script_task(task, dry_run=False):
    command = [sys.executable, *SCRIPT_TASKS[task]]
    if dry_run:
        print(" ".join(command))
        return 0
    os.chdir(ROOT)
    if os.path.exists(p(PAUSE)):
        log_row(task, "skipped-paused", note="state/PAUSE exists")
        return 0
    if not take_lock(SCRIPT_LOCK):
        log_row(task, "skipped-running", note="previous script run still holds the lock")
        return 0
    started = time.time()
    note = ""
    try:
        result = subprocess.run(command, cwd=ROOT, text=True, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, check=False)
        save_output(task, result.stdout)
        lines = (result.stdout or "").strip().splitlines()
        if result.returncode:
            tail = " ".join(lines[-2:])[:200]
            note = f"{' '.join(SCRIPT_TASKS[task])} exited {result.returncode}. {tail}"
            log_blocked(task, note)
        else:
            wrote = [line[len("wrote "):].strip() for line in lines if line.startswith("wrote ")]
            note = f"wrote {wrote[-1]}" if wrote else ""
    finally:
        drop_lock(SCRIPT_LOCK)
    log_row(task, "ok" if not result.returncode else "failed", result.returncode, int(time.time() - started), note)
    return 1 if result.returncode else 0


def save_output(task, text):
    """Keep the last run's full output in state/scheduled/<task>.txt; the logs only hold a two-line tail."""
    out_dir = p(SCRIPT_OUTPUT)
    if os.path.islink(os.path.dirname(out_dir)):
        return
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, f"{task}.txt"), "w", encoding="utf-8") as handle:
        handle.write(text or "")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("task", nargs="?")
    parser.add_argument("--if-new-inbox", action="store_true", help="run only if inbox/ has a new or changed file")
    parser.add_argument("--if-checkback-due", action="store_true",
                        help="run only if state/ship-checkbacks.json lists a due ship-signal check-back")
    parser.add_argument("--max-runs-per-day", type=int, default=5)
    parser.add_argument("--once-per-day", action="store_true", help="skip if this task already ran ok today")
    parser.add_argument("--timeout-minutes", type=float, default=45, help="per prompt; 0 means no limit")
    parser.add_argument("--no-probe", action="store_true", help="do not check the model gateway first")
    parser.add_argument("--claude", default=os.environ.get("CLAUDE_BIN") or "claude")
    parser.add_argument("--engine", choices=ENGINES, help="claude, codex or cursor (default: PM_SCHED_ENGINE, then "
                        "~/.pm-workbench/scheduler-engines, then claude with the first installed fallback)")
    parser.add_argument("--codex", default=os.environ.get("CODEX_BIN") or "codex",
                        help="Codex CLI path (default: codex on PATH)")
    parser.add_argument("--cursor-agent", default=os.environ.get("CURSOR_AGENT_BIN") or "",
                        help="Cursor CLI path (default: cursor-agent or agent on PATH, then ~/.local/bin)")
    parser.add_argument("--cursor-model", default=os.environ.get("PM_SCHED_CURSOR_MODEL") or "",
                        help="model for the Cursor engine (default: the account's default)")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--list", action="store_true")
    args = parser.parse_args(argv)
    if args.list or not args.task:
        for name, prompts in TASKS.items():
            print(f"{name:22} {' ; '.join(prompts)}")
        for name, command in SCRIPT_TASKS.items():
            print(f"{name:22} script: {' '.join(command)}")
        return 0 if args.list else 2
    if args.task in SCRIPT_TASKS:
        return run_script_task(args.task, args.dry_run)
    if args.task not in TASKS:
        print(f"Unknown task '{args.task}'. Known: {', '.join([*TASKS, *SCRIPT_TASKS])}", file=sys.stderr)
        return 2
    prompts = TASKS[args.task]
    binaries = {"claude": args.claude, "codex": args.codex, "cursor": args.cursor_agent or find_cursor_agent()}
    order = engine_order(args.engine, binaries)
    if order is None:
        print(f"Unknown engine. Known: {', '.join(ENGINES)}, auto", file=sys.stderr)
        return 2
    engine = order[0]
    binary = binaries[engine]

    def command_for(prompt, which=None):
        which = which or engine
        if which == "cursor":
            return build_cursor_command(binaries["cursor"], prompt, args.cursor_model)
        if which == "codex":
            return build_codex_command(binaries["codex"], prompt)
        return build_command(binaries["claude"], prompt, args.task)

    if args.dry_run:
        for prompt in prompts:
            print(" ".join(repr(x) if " " in x else x for x in command_for(prompt)))
        return 0
    os.chdir(ROOT)
    if os.path.exists(p(PAUSE)):
        log_row(args.task, "skipped-paused", note="state/PAUSE exists")
        return 0
    if runs_today() >= args.max_runs_per_day:
        cause = last_failure_today()
        note = f"{args.max_runs_per_day} runs already today"
        log_row(args.task, "skipped-cap", note=f"{note}; last failure: {cause}"[:300] if cause else note)
        return 0
    if args.once_per_day and done_today(args.task):
        log_row(args.task, "skipped-done-today")
        return 0
    if args.if_new_inbox and not inbox_has_new():
        log_row(args.task, "skipped-nothing-new")
        return 0
    if args.if_checkback_due and not checkback_due():
        log_row(args.task, "skipped-nothing-new", note="no ship-signal check-back is due")
        return 0
    if shutil.which(binary) is None and not os.path.isfile(binary):
        label = ENGINE_LABELS[engine]
        log_row(args.task, "failed", 127, 0, f"{label} not found on PATH")
        log_blocked(args.task, f"{label} command not found when the scheduler ran")
        return 1
    address = None if args.no_probe else gateway_address(engine)
    if address and not gateway_reachable(address):
        log_row(args.task, "skipped-offline", note=f"{engine} endpoint {address[0]}:{address[1]} not reachable")
        return 0
    if not take_lock():
        log_row(args.task, "skipped-running", note="previous run still holds the lock")
        return 0
    started, worst, note, outputs, used = time.time(), 0, "", [], []
    timeout = args.timeout_minutes * 60 if args.timeout_minutes > 0 else None
    try:
        for prompt in prompts:
            result = None
            for which in order:
                if which != order[0] and shutil.which(binaries[which]) is None and not os.path.isfile(binaries[which]):
                    break
                try:
                    result = subprocess.run(command_for(prompt, which), cwd=ROOT, text=True, timeout=timeout,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
                                            env={**os.environ, "PM_SCHEDULED_TASK": args.task})
                except subprocess.TimeoutExpired:
                    worst = 124
                    note = f"{prompt} ran past {args.timeout_minutes:g} minutes and was stopped"
                    log_blocked(args.task, note)
                    result = None
                    break
                outputs.append(f"$ [{which}] {prompt}\n{result.stdout or ''}")
                if which not in used:
                    used.append(which)
                if result.returncode and out_of_credits(result.stdout) and which != order[-1]:
                    continue  # out of credits on this engine: try the next one for the same prompt
                break
            if worst == 124 or result is None:
                break
            if result.returncode and "prompt is too long" in (result.stdout or "").lower() and order[0] == "claude":
                # A runner's context overflowed (seen on the Haiku daily brief). Retry once on Sonnet with a note to
                # read digests and line ranges, and log the fallback so the brief shows it.
                retry = prompt + " (retry: the last run overflowed its context; read digests and line ranges only)"
                cmd = build_command(binaries["claude"], retry, args.task)
                cmd += ["--model", "sonnet"]
                try:
                    result = subprocess.run(cmd, cwd=ROOT, text=True, timeout=timeout, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, check=False,
                                            env={**os.environ, "PM_SCHEDULED_TASK": args.task})
                    outputs.append(f"$ [claude sonnet retry] {prompt}\n{result.stdout or ''}")
                    note = "prompt too long on the routed model; retried on sonnet" + (f" | {note}" if note else "")
                except subprocess.TimeoutExpired:
                    worst = 124
                    note = f"{prompt} sonnet retry ran past {args.timeout_minutes:g} minutes and was stopped"
                    log_blocked(args.task, note)
                    break
            worst = worst or result.returncode
            if result.returncode:
                note = failure_note(prompt, result.returncode, result.stdout, used[-1] if used else engine)
                log_blocked(args.task, note)
                break
        if not worst and args.if_new_inbox:
            remember_inbox()
        if len(order) > 1 and any(name != order[0] for name in used):
            fell = [name for name in used if name != order[0]][-1]
            why = f"{order[0]} out of credits, fell back to {fell}" if order[0] in used else f"ran on {fell}"
            note = f"engine: {'+'.join(used)} ({why})" + (f" | {note}" if note else "")
    finally:
        drop_lock()
        save_output(args.task, "\n".join(outputs))
        if args.task in ("inbox-watch", "process-inbox"):
            seed_catalog()
    log_row(args.task, "ok" if not worst else "failed", worst, int(time.time() - started), note[:300])
    return 1 if worst else 0


if __name__ == "__main__":
    sys.exit(main())
