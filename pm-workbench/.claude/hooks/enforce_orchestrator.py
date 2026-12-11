#!/usr/bin/env python3
"""PreToolUse (Write|Edit|MultiEdit|NotebookEdit|Bash): an Opus main chat plans and orchestrates; subagents do the work.

OPT-IN, OFF by default. The hook does nothing (exit 0 before the transcript is read) unless the env var
PM_ORCHESTRATOR_ONLY is 1, true or on, or .claude/workflows/routes.json has "orchestrator_only": true.

Applies only to the MAIN session (no agent id in the payload) while its model is Opus. The model is read from the
last assistant row's `message.model` in the tail of `transcript_path` (the hook payload carries no model). Never
blocked: subagents, a main session on any other model (for example after `/model sonnet`), scheduled runs
(PM_SCHEDULED_TASK), and any call where the model cannot be read (fail open, logged).

An Opus main session may write only planning files: job cards (state/job-card.md, state/job-cards/*.md), the Claude
memory folder (~/.claude/projects/*/memory/), ~/.claude/plans/, and the `draft:` file of an approved, active
`size: plan` card. Bash is allowed only when every command in it is on a read-only list (cat, ls, grep, git status,
`python3 scripts/job_card.py check`, ...). When unsure, it blocks. Tests count as execution work.
state/model-exceptions.json is never writable from the main session: only the PM grants exceptions. A PM grant
{"inline_until": "<ISO time>", "reason": "..."} in that file lifts the block until that time.
Every decision for an Opus main session is appended to state/hooks/orchestrator-log.jsonl. Errors fail open.
"""
import json
import os
import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, rel, root  # noqa: E402

WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
TAIL_BYTES = 600_000
EXCEPTIONS_FILE = "state/model-exceptions.json"
WHO = "the PM"

HOW = ("ORCHESTRATOR (required): this chat runs on Opus, which plans and hands the work to subagents. {why} "
       "Dispatch a subagent with `Task class: <class>` in its prompt and a model from routes.json `task_classes` "
       "(code-edit, test-fix, draft, review: sonnet; read, extract, format, bulk-edit, lookup: haiku). "
       "To work inline for a while, " + WHO + " can grant a timed exception: "
       "{{\"inline_until\": \"<ISO time>\", \"reason\": \"...\"}} in state/model-exceptions.json. "
       "Do not write that file yourself.")

# ---------------------------------------------------------------- the main session's model

def agent_identity(data):
    """(state key, agent type, is a sub-agent): the same detection gate_checkpoints uses."""
    from gate_checkpoints import agent_identity as shared
    return shared(data)


def main_model(path):
    """The model on the last assistant row in the transcript tail, or ''."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - TAIL_BYTES))
            raw = fh.read()
    except (OSError, TypeError):
        return ""
    lines = raw.split(b"\n")
    if size > TAIL_BYTES:
        lines = lines[1:]
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict) or (row.get("type") or row.get("role")) != "assistant" or row.get("isSidechain"):
            continue
        model = str((row.get("message") or {}).get("model") or "")
        if model and not model.startswith("<"):
            return model
    return ""


# ---------------------------------------------------------------- allowed write targets

def home_dir():
    return Path(os.environ.get("HOME") or os.path.expanduser("~"))


def planning_target(base, target):
    """Why a write to this path is allowed for an Opus main session, or ''."""
    relative = rel(target)
    if relative == "state/job-card.md" or (relative.startswith("state/job-cards/") and relative.endswith(".md")
                                            and ".." not in relative):
        return "job card"
    resolved = Path(os.path.realpath(target))
    home = home_dir()
    for anchor in (home, Path(os.path.realpath(home))):
        try:
            parts = resolved.relative_to(anchor / ".claude").parts
        except ValueError:
            continue
        if len(parts) >= 3 and parts[0] == "projects" and parts[2] == "memory":
            return "memory"
        if len(parts) >= 2 and parts[0] == "plans":
            return "plan"
    if plan_card_draft(base, resolved):
        return "plan-card draft"
    return ""


def plan_card_draft(base, resolved):
    try:
        sys.path.insert(0, os.path.join(str(base), "scripts"))
        import job_card
        for card in job_card.load_cards(Path(base)):
            if card.kind != "plan" or not job_card.card_ok(card) or not job_card.job_active(card, Path(base)):
                continue
            draft = job_card.draft_path(card, Path(base))
            if draft is not None and Path(os.path.realpath(draft)) == resolved:
                return True
    except Exception:
        return False
    return False


# ---------------------------------------------------------------- Bash classifier

READ_ONLY = {
    "cat", "head", "tail", "ls", "grep", "egrep", "fgrep", "rg", "wc", "diff", "cmp", "pwd", "echo", "printf", "date",
    "which", "stat", "file", "basename", "dirname", "realpath", "readlink", "tree", "du", "df", "jq", "cd", "true",
    "false", "test", "[", "sort", "uniq", "cut", "nl", "column", "tac", "rev", "md5", "shasum", "id", "whoami",
    "uname", "env", "printenv", "type",
}
GIT_READ = {"status", "diff", "log", "show", "branch", "rev-parse", "ls-files", "blame", "describe", "shortlog",
            "grep", "remote", "config", "ls-tree", "cat-file", "rev-list", "name-rev"}
GIT_BRANCH_FLAGS = {"-a", "-r", "-v", "-vv", "--list", "--show-current", "--merged", "--no-merged", "--contains",
                    "--all", "--remotes", "--verbose"}
FM_READ = {"pull", "recall", "archive-search", "status", "waiting", "pause-status", "reflect"}
FIND_WRITE = {"-delete", "-exec", "-execdir", "-ok", "-okdir", "-fprint", "-fprint0", "-fprintf", "-fls"}
MUTATING_NAMES = {"rm", "rmdir", "mv", "cp", "mkdir", "touch", "chmod", "chown", "ln", "tee", "truncate", "dd",
                  "install", "patch", "unlink", "rsync"}
TEST_WORDS = {"unittest", "pytest", "test", "tests"}


def split_segments(command):
    """(segments, reason). Segments are unquoted-operator-split command strings; reason is set when the text holds
    something that is never safe (a heredoc, command substitution, a redirect to a file)."""
    if "<<" in command:
        return [], "a heredoc or here-string can carry a script or a file write"
    segments, buf = [], []
    quote = None
    i, n = 0, len(command)
    while i < n:
        ch = command[i]
        if quote == "'":
            buf.append(ch)
            if ch == "'":
                quote = None
        elif quote == '"':
            if ch == "\\" and i + 1 < n:
                buf.append(ch + command[i + 1])
                i += 2
                continue
            if ch == "$" and command[i + 1:i + 2] == "(" or ch == "`":
                return [], "command substitution can hide a mutating command"
            buf.append(ch)
            if ch == '"':
                quote = None
        elif ch == "\\" and i + 1 < n:
            buf.append(ch + command[i + 1])
            i += 2
            continue
        elif ch in "'\"":
            quote = ch
            buf.append(ch)
        elif ch == "`" or (ch == "$" and command[i + 1:i + 2] == "(") or (ch in "<>" and command[i + 1:i + 2] == "("):
            return [], "command or process substitution can hide a mutating command"
        elif ch in ";\n|&":
            if ch == "&" and (command[i + 1:i + 2] == ">" or (buf and buf[-1].endswith((">", "<")))):
                buf.append(ch)  # `&>` file redirect or `>&` fd dup: handled below
            else:
                segments.append("".join(buf))
                buf = []
                if ch in "|&" and command[i + 1:i + 2] == ch:
                    i += 1
        elif ch == ">":
            j = i + 1
            if command[j:j + 1] == ">":
                j += 1
            if command[j:j + 1] == "&" and re.match(r"[0-9-]", command[j + 1:j + 2] or ""):
                buf.append(command[i:j + 2])  # `2>&1`: a file descriptor copy, no file
                i = j + 2
                continue
            if command[j:j + 1] == "&":
                j += 1
            while j < n and command[j] in " \t":
                j += 1
            target = re.match(r"[^\s;|&]*", command[j:]).group(0).strip("'\"")
            if target != "/dev/null":
                return [], "an output redirect writes a file"
            buf.append(command[i:j + len(target) + 0])
            i = j + len(target)
            continue
        else:
            buf.append(ch)
        i += 1
    segments.append("".join(buf))
    return [s for s in segments if s.strip()], ""


def classify_segment(segment):
    """'' when the command is read-only, else the reason it is not."""
    try:
        tokens = shlex.split(segment, comments=False, posix=True)
    except ValueError:
        return "it could not be parsed"
    while tokens and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
        tokens = tokens[1:]
    while tokens and tokens[0] in ("time", "command", "nohup"):
        tokens = tokens[1:]
    if not tokens:
        return ""
    name = os.path.basename(tokens[0])
    args = tokens[1:]
    if name in MUTATING_NAMES:
        return f"`{name}` changes files"
    if name == "git":
        rest = list(args)
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
        sub = rest[0] if rest else ""
        if sub not in GIT_READ:
            return f"`git {sub}` is not on the read-only git list (status, diff, log, show, branch)"
        if sub == "branch" and any(a not in GIT_BRANCH_FLAGS for a in rest[1:]):
            return "`git branch` with arguments can create or delete a branch"
        if sub == "config" and not any(a in ("--get", "--list", "-l", "--get-all") for a in rest[1:]):
            return "`git config` can write settings"
        if sub == "remote" and any(a in ("add", "remove", "rm", "rename", "set-url", "prune") for a in rest[1:]):
            return "`git remote` with that argument changes the repo"
        return ""
    if name == "find":
        bad = [a for a in args if a in FIND_WRITE]
        return f"`find {bad[0]}` changes files" if bad else ""
    if name == "sed":
        if any(a == "--in-place" or (a.startswith("-") and not a.startswith("--") and "i" in a) for a in args):
            return "`sed -i` edits files"
        script = [a for a in args if not a.startswith("-")]
        if "-n" in args and script and re.fullmatch(r"\$?\d*(,\$?\d+)?p", script[0]):
            return ""
        return "`sed` is read-only only as `sed -n 'N,Mp' file`"
    if name in ("python3", "python"):
        pos = [a for a in args if not a.startswith("-")]
        if pos[:2] == ["scripts/job_card.py", "check"]:
            return ""
        return "`python3` can write files or run tests; only `python3 scripts/job_card.py check` is read-only"
    if name == "sort" and any(a == "-o" or a.startswith("--output") for a in args):
        return "`sort -o` writes a file"
    if name == "uniq" and len([a for a in args if not a.startswith("-")]) > 1:
        return "`uniq` with two files writes the second"
    if name == "gh":
        if len(args) >= 2 and args[0] in ("pr", "issue", "run", "repo") and args[1] in ("view", "list", "diff", "checks", "status"):
            return ""
        return "`gh` is read-only only for `pr|issue|run|repo view|list|diff|checks|status`"
    if name == "forge-memory":
        sub = args[0] if args else ""
        if sub in FM_READ or (sub == "kb" and len(args) > 1 and args[1] == "query"):
            return ""
        return "that `forge-memory` command is not on the read-only list"
    if name in ("npm", "pnpm", "yarn", "pip", "pip3", "npx", "make", "node", "bash", "sh", "zsh", "xargs", "curl", "wget"):
        words = {a for a in args}
        if words & TEST_WORDS:
            return f"`{name}` running tests is execution work for a subagent"
        return f"`{name}` can install, build or write files"
    if name in READ_ONLY:
        if name == "env" and args:
            return "`env` running another command is not read-only"
        return ""
    return f"`{name}` is not on the read-only list"


def bash_problem(command):
    """'' when every part of the command is read-only, else the reason."""
    segments, reason = split_segments(command)
    if reason:
        return reason
    for segment in segments:
        problem = classify_segment(segment)
        if problem:
            return problem
    return ""


# ---------------------------------------------------------------- decision and log

def log(base, entry):
    try:
        folder = Path(base) / "state" / "hooks"
        folder.mkdir(parents=True, exist_ok=True)
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
        with (folder / "orchestrator-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def is_opus(model):
    from enforce_model_routing import tier
    return tier(model) == "opus"


def target_of(tool, ti):
    return ti.get("file_path") or ti.get("notebook_path") or ti.get("path") or ""


def decide(base, tool, ti):
    """(allowed, reason, label). Called only for an Opus main session."""
    from enforce_model_routing import exception_active
    granted = exception_active(Path(base), "inline_until")
    if tool == "Bash":
        command = str(ti.get("command") or "")
        problem = bash_problem(command)
        if problem and "model-exceptions" in command:
            return False, "state/model-exceptions.json is granted by " + WHO + ", never written from this chat.", command[:120]
        if not problem:
            return True, "read-only command", command[:120]
        if granted:
            return True, "inline_until exception active", command[:120]
        return False, f"This command is not read-only: {problem}.", command[:120]
    target = target_of(tool, ti)
    if not target:
        return True, "no path in the call", ""
    if rel(target) == EXCEPTIONS_FILE:
        return False, "state/model-exceptions.json is granted by " + WHO + ", never written from this chat.", rel(target)
    why = planning_target(base, target)
    if why:
        return True, "planning file: " + why, rel(target)
    if granted:
        return True, "inline_until exception active", rel(target)
    return False, f"{rel(target)} is a work file, not a planning file.", rel(target)


def switch_on(base):
    """True when the opt-in switch is set: env var PM_ORCHESTRATOR_ONLY, or routes.json "orchestrator_only": true."""
    if os.environ.get("PM_ORCHESTRATOR_ONLY", "").strip().lower() in ("1", "true", "on"):
        return True
    try:
        routes = json.loads((Path(base) / ".claude" / "workflows" / "routes.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(routes, dict) and routes.get("orchestrator_only") is True


def main():
    try:
        data = payload()
        tool = data.get("tool_name") or ""
        ti = data.get("tool_input") or {}
        if tool not in WRITE_TOOLS and tool != "Bash":
            sys.exit(0)
        if not switch_on(root()):
            sys.exit(0)
        if not isinstance(ti, dict) or os.environ.get("PM_SCHEDULED_TASK"):
            sys.exit(0)
        _, _, is_sub = agent_identity(data)
        if is_sub:
            sys.exit(0)
        base = Path(root())
        model = main_model(data.get("transcript_path") or "")
        if not model:
            log(base, {"tool": tool, "allowed": True, "model": "", "reason": "model unknown: failed open"})
            sys.exit(0)
        if not is_opus(model):
            sys.exit(0)
        allowed, reason, label = decide(base, tool, ti)
        log(base, {"tool": tool, "allowed": allowed, "model": model, "target": label[:160], "reason": reason[:160]})
        if not allowed:
            block(HOW.format(why=reason))
    except SystemExit:
        raise
    except Exception as exc:  # fail open: a broken hook must not stop the work
        sys.stderr.write(f"[workbench hook] enforce_orchestrator skipped: {exc}\n")
        sys.exit(0)


if __name__ == "__main__":
    main()
