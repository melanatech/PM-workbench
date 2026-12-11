#!/usr/bin/env python3
"""Non-Claude models by family, never by version number. Standard library only.

A task whose lane is `claude:<alias>` (brainstorms) runs on that Claude model through `claude -p` instead of a gateway model.

routes.json `alt_models` names a family per lane (luna = cheap, terra = mid, sol = high, astra = top). This script
resolves a family to the newest id a source actually lists, so a new release is picked up with no edit, and an old
one is never named. Tiers: luna cheap, terra mid, sol high, astra top. Each task takes the cheapest tier that does it. It can also send one prompt to that model through an Anthropic-compatible gateway, so any chat,
Claude Code included, can have an OpenAI model draft or judge a piece of text and get plain text back.

  python3 scripts/alt_model.py resolve --lane creative                 # newest id on the gateway
  python3 scripts/alt_model.py resolve --family astra --source cursor  # newest id Cursor lists, with effort
  python3 scripts/alt_model.py ask --lane creative --prompt-file brief.md [--system "..."] [--max-tokens 4000]
  python3 scripts/alt_model.py ask --task voice-check --prompt-file draft.md
  python3 scripts/alt_model.py ask --task synthesis --prompt-file sources.md   # pure multi-document synthesis: sol, then terra, then Claude sonnet
  python3 scripts/alt_model.py why-not-auto                            # the benchmark evidence for routing by task tier instead of `auto`
  python3 scripts/alt_model.py sync-codex [--dry-run]                  # set Codex's default model to the newest of codex_family
  python3 scripts/alt_model.py search "question" ["question 2" ...] [--out file.md]   # web research on the web-search lane

Sources: `gateway` (GET /v1/models on ANTHROPIC_BASE_URL, with the key from ANTHROPIC_API_KEY or the apiKeyHelper in
~/.claude/settings.json) and `cursor` (`agent --list-models`). `ask` prints the reply on stdout and one cost line on
stderr (list-price estimate from the gateway's price table when it publishes one). Exit 2 means no model on the chain was
available, so a caller can fall back to a Claude model.

Fallback: not every environment lists every family. `resolve` and `ask` walk the lane's chain in routes.json
`alt_models.fallbacks` (high: sol, then terra, then Claude sonnet; mid: terra, then sonnet; cheap: luna, then Claude haiku)
and say on stderr which one answered. `--no-fallback` stops at the first family. `--family` is a single choice with no chain.

Why not the gateway's `auto` routers: reference/model-routing-evidence.md (`why-not-auto` prints the summary).

`search` is explicit, never automatic: Claude Code's own WebSearch stays the default, and this is the call to make when a question
needs depth. It runs Cursor's agent CLI (native web search and fetch) on the web-search lane's model, in an empty temp directory,
read-only, with no saved chat, and kills the run the moment it starts a shell, sub-task, browser or MCP tool call, so it cannot open
tabs. Exit 2 (engine missing, timed out, or killed) means: use native WebSearch instead and say so. Settings: `alt_models.web_search`.

A task lane (routes.json `task_lanes`) says which tier a kind of work uses: voice checks cheap; generic writing, drafts a person
will read, prototype design plans and brainstorms mid. Claude Code subagents stay Claude-only; this is the
bridge for everything else.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUTES = ROOT / ".claude" / "workflows" / "routes.json"
UNAVAILABLE = 2
COOLDOWN_REL = Path("state") / "hooks" / "alt-model-cooldown.json"
COOLDOWN_SECONDS = 1800
# Non-Claude family -> the Claude tier the routing hook (.claude/hooks/enforce_model_routing.py CURSOR_TIER_MAP) bills it as.
# By measured cost per agent call (state/side-by-side/2026-12-10/results.csv): haiku $0.01, sonnet $0.27, opus $0.57;
# hydrogen $0.45, neon $1.14, argon $1.18, carbon $1.33. Gemini pro and flash were not measured: pro is top tier, flash cheap.
CLAUDE_TIER_OF_FAMILY = {
    "luna": "haiku", "terra": "sonnet", "sol": "sonnet", "astra": "opus",
    "hydrogen": "sonnet", "neon": "opus", "argon": "opus", "carbon": "opus",
    "flash": "haiku", "pro": "opus",
}
_BUDGET_ERR_RE = re.compile(r"\b(ExceededBudget|over budget|insufficient_quota)\b", re.I)


def _cooldown_path(root: Path | None = None) -> Path | None:
    if os.environ.get("ALT_MODEL_NO_COOLDOWN") == "1":
        return None
    base = root if root is not None else Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    if root is None and not (base / "state").is_dir():
        return None
    return base / COOLDOWN_REL


def read_cooldown(key: str, root: Path | None = None) -> str:
    """Active cooldown reason for ``key`` ('gateway' or 'search'), or ''."""
    path = _cooldown_path(root)
    if path is None or not path.is_file():
        return ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = (data or {}).get(key) or {}
        if float(entry.get("until") or 0) > time.time():
            return str(entry.get("reason") or "cooldown active")
    except (OSError, ValueError, TypeError):
        return ""
    return ""


def write_cooldown(key: str, reason: str, root: Path | None = None, ttl_s: int = COOLDOWN_SECONDS) -> None:
    path = _cooldown_path(root)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(data, dict):
            data = {}
        data[key] = {"until": round(time.time() + ttl_s, 1), "reason": reason[:200]}
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def load_alt(routes_path: Path = ROUTES) -> dict:
    data = json.loads(routes_path.read_text(encoding="utf-8"))
    alt = data.get("alt_models")
    if not isinstance(alt, dict) or not alt.get("lanes"):
        raise SystemExit("routes.json has no alt_models.lanes")
    return alt


def version_key(text: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", text))


def newest(ids: list[str], family: str, provider: str = "gpt", effort: str = "") -> str | None:
    """Highest-version plain id of `family`. Cursor ids carry an effort suffix; the gateway's do not."""
    tail = rf"-{re.escape(effort)}" if effort else ""
    pattern = re.compile(rf"^{re.escape(provider)}-(\d+(?:\.\d+)?)-{re.escape(family)}{tail}$")
    hits = [(version_key(m.group(1)), i) for i in ids if (m := pattern.match(i))]
    return max(hits)[1] if hits else None


def run_key_helper(helper) -> str:
    """Run settings.json `apiKeyHelper` without a shell: split it like a shell would, expand `~` in every token, and return
    its stdout. A non-string, a malformed command line (unbalanced quote), a missing program or a timeout gives ''."""
    if not isinstance(helper, str) or not helper.strip():
        return ""
    try:
        argv = [os.path.expanduser(token) for token in shlex.split(helper)]
    except ValueError:
        return ""
    if not argv:
        return ""
    try:
        return subprocess.run(argv, shell=False, capture_output=True, text=True, timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def gateway_credentials() -> tuple[str, str] | None:
    settings = {}
    try:
        settings = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    base = os.environ.get("ANTHROPIC_BASE_URL") or (settings.get("env") or {}).get("ANTHROPIC_BASE_URL") or ""
    key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
    helper = settings.get("apiKeyHelper")
    if not key and helper:
        key = run_key_helper(helper)
    return (base.rstrip("/"), key) if base and key else None


def _headers(key: str) -> dict:
    return {"content-type": "application/json", "anthropic-version": "2023-06-01", "x-api-key": key,
            "authorization": "Bearer " + key}


def gateway_ids(creds=None) -> list[str]:
    creds = creds or gateway_credentials()
    if not creds:
        return []
    base, key = creds
    try:
        req = urllib.request.Request(base + "/v1/models?limit=1000", headers=_headers(key))
        return [m["id"] for m in json.load(urllib.request.urlopen(req, timeout=30)).get("data", [])]
    except (OSError, ValueError, KeyError):
        return []


def agent_binary() -> str | None:
    """Cursor's agent CLI. ALT_MODEL_AGENT names another binary (tests use it)."""
    return os.environ.get("ALT_MODEL_AGENT") or shutil.which("agent")


def cursor_ids() -> list[str]:
    try:
        out = subprocess.run([agent_binary() or "agent", "--list-models"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.split(" - ")[0].strip() for line in out.splitlines() if " - " in line]


def resolve(family: str, source: str = "gateway", alt: dict | None = None, ids: list[str] | None = None) -> str | None:
    alt = alt or load_alt()
    provider = alt.get("provider", "gpt")
    if source == "cursor":
        effort = (alt.get("cursor_effort") or {}).get(family) or alt.get("cursor_effort_default", "high")
        return newest(ids if ids is not None else cursor_ids(), family, provider, effort)
    return newest(ids if ids is not None else gateway_ids(), family, provider)


def lane_family(alt: dict, lane: str = "", task: str = "") -> str:
    if task:
        lane = (alt.get("task_lanes") or {}).get(task, "")
        if not lane:
            raise SystemExit(f"task '{task}' has no lane in routes.json alt_models.task_lanes")
    if lane.startswith("claude:"):
        return lane  # a Claude alias: this task runs on Claude, not on a gateway model
    family = alt["lanes"].get(lane)
    if not family:
        raise SystemExit(f"lane '{lane}' is not in routes.json alt_models.lanes: {', '.join(alt['lanes'])}")
    return family


def family_chain(alt: dict, lane: str = "", task: str = "", family: str = "") -> list[str]:
    """Ordered families to try: the lane's own family, then routes.json `alt_models.fallbacks[lane]`.
    An explicit `family` is a single choice with no fallback. A `claude:` lane runs on Claude alone."""
    if family:
        return [family]
    if task:
        lane = (alt.get("task_lanes") or {}).get(task, "")
    first = lane_family(alt, lane, task)
    if first.startswith("claude:"):
        return [first]
    chain = [first]
    for later in (alt.get("fallbacks") or {}).get(lane, []):
        if later not in chain:
            chain.append(later)
    return chain


def pick(alt: dict, chain: list[str], source: str, ids: list[str] | None = None) -> tuple[str, str] | None:
    """First (family, model) in `chain` that `source` lists. A `claude:<alias>` entry always resolves, to itself."""
    for family in chain:
        if family.startswith("claude:"):
            return family, family
        model = resolve(family, source, alt, ids)
        if model:
            return family, model
    return None


EVIDENCE = ROOT / "reference" / "model-routing-evidence.md"


def why_not_auto(path: Path = EVIDENCE) -> str:
    """The summary section of the benchmark evidence, with the path to the whole page."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return f"The evidence page is missing: {path}"
    match = re.search(r"^## Summary\n(.*?)(?=^## )", text, re.M | re.S)
    summary = match.group(1).strip() if match else text[:1500]
    return f"{summary}\n\nFull evidence, tables and raw results: {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}"


def prices(creds=None) -> dict:
    """{model id: (input $/MTok, output $/MTok)} when the gateway publishes it (the models endpoint may not)."""
    return {}


def ask(model: str, prompt: str, system: str = "", max_tokens: int = 4000, creds=None, root: Path | None = None,
        timeout_s: int = 300) -> tuple[str, dict]:
    if "ALT_MODEL_FAKE_REPLY" in os.environ:
        return os.environ["ALT_MODEL_FAKE_REPLY"], {"input_tokens": 1, "output_tokens": 1}
    cooled = read_cooldown("gateway", root)
    if cooled:
        raise RuntimeError(f"gateway cooldown active: {cooled}")
    creds = creds or gateway_credentials()
    if not creds:
        raise RuntimeError("no gateway credentials (set ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY, or use apiKeyHelper)")
    base, key = creds
    body = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if system:
        body["system"] = system
    req = urllib.request.Request(base + "/v1/messages", data=json.dumps(body).encode(), headers=_headers(key))
    try:
        reply = json.load(urllib.request.urlopen(req, timeout=timeout_s))
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:200]
        msg = f"gateway {exc.code}: {detail!r}"
        if exc.code in {402, 422, 429} and _BUDGET_ERR_RE.search(detail.decode("utf-8", errors="replace")):
            write_cooldown("gateway", msg, root, ttl_s=3600)
        raise RuntimeError(msg) from exc
    except (OSError, ValueError) as exc:
        if isinstance(exc, TimeoutError):  # a gateway that hangs is skipped for a few minutes, not retried on every call
            write_cooldown("gateway", f"gateway timed out after {timeout_s} s", root, ttl_s=600)
        raise RuntimeError(str(exc) or type(exc).__name__) from exc
    text = "".join(b.get("text", "") for b in reply.get("content", []) if b.get("type") == "text")
    return text, reply.get("usage", {})


CURSOR_ASK_TIMEOUT_S = 120
CURSOR_RETRY_PAUSE_S = 5


def ask_cursor(family: str, prompt: str, system: str = "", timeout_s: int = CURSOR_ASK_TIMEOUT_S,
               alt: dict | None = None) -> str:
    """One prompt through Cursor's agent CLI, the route `search` uses: newest Cursor model of `family`, read-only ask mode,
    an empty temp directory, no saved chat. Returns the reply text; raises RuntimeError when the CLI is missing, lists no
    model of that family, times out, exits non-zero or answers nothing."""
    binary = agent_binary()
    if not binary:
        raise RuntimeError("Cursor's agent CLI is not installed")
    if family.startswith("claude:"):
        raise RuntimeError(f"{family} is a Claude lane; Cursor has no route for it")
    alt = alt or load_alt()
    model = resolve(family, "cursor", alt)
    if not model:
        raise RuntimeError(f"Cursor lists no {family} model")
    full = (system.strip() + "\n\n" if system.strip() else "") + prompt
    failure = ""
    for attempt in range(2):
        # One retry, only when something outside the CLI killed it (a negative return code is a signal).
        # macOS sends SIGKILL (-9) to processes when it runs out of memory, which happens when several agent
        # runs share the machine; the second try lands after that pressure has eased.
        if attempt:
            time.sleep(CURSOR_RETRY_PAUSE_S)
        work = tempfile.mkdtemp(prefix="alt-ask-")
        started = time.time()
        try:
            proc = subprocess.Popen([binary, "-p", "--mode", "ask", "--trust", "--sandbox", "enabled", "--model", model,
                                     "--output-format", "text", full], cwd=work, text=True, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            try:
                out, err = proc.communicate(timeout=timeout_s)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                proc.communicate()
                raise RuntimeError(f"Cursor agent gave no answer within {timeout_s} s") from None
        except OSError as exc:
            raise RuntimeError(f"Cursor agent could not start: {exc}") from exc
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if proc.returncode and proc.returncode < 0:
            name = signal.Signals(-proc.returncode).name if -proc.returncode in signal.valid_signals() else str(-proc.returncode)
            failure = (f"Cursor agent was killed by {name} after {round(time.time() - started)} s, by something outside "
                       "this script (macOS ends processes when the machine runs out of memory; other agent runs "
                       "on the machine can cause it)")
            continue
        if proc.returncode or not out.strip():
            detail = (err or out or "").strip().splitlines()
            raise RuntimeError(f"Cursor agent exited {proc.returncode}: {detail[0][:200] if detail else 'no output'}")
        return out
    raise RuntimeError(failure + "; retried once")


# ---------------------------------------------------------------- web research on the web-search lane

SEARCH_DEFAULTS = {"timeout_s": 90, "max_parallel": 3}
SEARCH_PROMPT = (
    "Research the question below using live web search and page fetches only. Plan several distinct searches, open "
    "primary sources (official documentation, release notes, and standards for product/technical facts; community "
    "forums, support threads, and published research for user problems) and cross-check claims across them; prefer "
    "them over third-party summaries. Do not run commands, start sub-tasks, open a browser, read local "
    "files or use any other tool.\n\n"
    "Return a concise Markdown answer. Every claim carries its source URL and that source's date; write 'undated' "
    "when a source shows none. Mark anything you could not confirm from a source as 'unverified'. Where sources "
    "disagree, say so and name both. No speculation, no filler.\n\n"
    "Question: {question}"
)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
REGISTER_PREFIXES = ("INIT", "COM", "DEC", "RISK", "TODO", "EV", "DQ")
KEY_PREFIX = re.compile(r"^[A-Z][A-Z0-9]{1,11}$")
# A tool call that could open a page, run a program or change something ends the run. Native search and fetch are
# the only tools the lane exists for; listing MCP tools is harmless and stays allowed.
FORBIDDEN_TOOL_PARTS = ("shell", "task", "browser", "computer", "edit", "write", "delete", "terminal")


def search_settings(alt: dict) -> dict:
    return {**SEARCH_DEFAULTS, **{k: v for k, v in (alt.get("web_search") or {}).items() if k in SEARCH_DEFAULTS}}


def forbidden_tool(name: str) -> bool:
    low = name.lower()
    if "mcp" in low:
        return low != "getmcptoolstoolcall"
    return any(part in low for part in FORBIDDEN_TOOL_PARTS)


def ticket_prefixes(root: Path) -> set[str]:
    """Ticket key prefixes the PM's systems map lists in the first column of its table; none without a map."""
    try:
        text = (root / "reference" / "context" / "systems-map.md").read_text(encoding="utf-8")
    except OSError:
        return set()
    return {cell for line in text.splitlines() if line.startswith("|")
            for cell in [line.strip().strip("|").split("|")[0].strip()] if KEY_PREFIX.match(cell)}


def search_refusal(question: str, prefixes: set[str] | frozenset[str] = frozenset()) -> str:
    """Why a question must not go to an outside service, or ''."""
    if EMAIL.search(question):
        return "it contains an email address"
    names = sorted(set(REGISTER_PREFIXES) | set(prefixes))
    hit = re.search(r"\b(?:%s)-\d+\b" % "|".join(re.escape(n) for n in names), question)
    return "it names a workspace id (%s)" % hit.group(0) if hit else ""


def search_command(binary: str, model: str, question: str) -> list[str]:
    return [binary, "-p", "--mode", "ask", "--trust", "--sandbox", "enabled", "--model", model,
            "--output-format", "stream-json", SEARCH_PROMPT.format(question=question.strip())]


def search_one(binary: str, model: str, question: str, timeout_s: int) -> dict:
    """One question. Streams the agent's events so a forbidden tool call ends the run at once."""
    result = {"question": question, "ok": False, "text": "", "tools": {}, "error": "", "seconds": 0}
    work = tempfile.mkdtemp(prefix="alt-search-")
    started = time.time()
    proc = None
    try:
        proc = subprocess.Popen(search_command(binary, model, question), cwd=work, text=True, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        killed = []

        def kill(reason: str) -> None:
            if not killed:
                killed.append(reason)
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass

        timer = threading.Timer(timeout_s, kill, args=("no answer within %d s" % timeout_s,))
        timer.start()
        answer, texts = "", []
        try:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                kind = event.get("type")
                if kind == "tool_call" and event.get("subtype") == "started":
                    call = event.get("tool_call") or {}
                    name = next(iter(call), "") if isinstance(call, dict) else ""
                    result["tools"][name] = result["tools"].get(name, 0) + 1
                    if name and forbidden_tool(name):
                        kill("stopped: the run started %s" % name)
                        break
                elif kind == "assistant":
                    for block in (event.get("message") or {}).get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "text":
                            texts.append(block.get("text", ""))
                elif kind == "result" and event.get("result"):
                    answer = event["result"]
        finally:
            timer.cancel()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill("did not exit")
        if killed:
            result["error"] = killed[0]
            return result
        answer = (answer or "".join(texts)).strip()
        if proc.returncode != 0 or not answer:
            result["error"] = "exit %s with no answer" % proc.returncode
            return result
        result.update(ok=True, text=answer)
        return result
    except OSError as exc:
        result["error"] = str(exc)
        return result
    finally:
        result["seconds"] = round(time.time() - started)
        shutil.rmtree(work, ignore_errors=True)


def search_render(results: list[dict]) -> str:
    if len(results) == 1 and results[0]["ok"]:
        return results[0]["text"] + "\n"
    return "\n".join("## %s\n\n%s\n" % (r["question"], r["text"] if r["ok"] else
                                          "UNVERIFIED: this search returned nothing (%s)." % r["error"]) for r in results)


def run_search(args, alt: dict) -> int:
    cfg = search_settings(alt)
    root = Path(args.root)
    prefixes = ticket_prefixes(root)
    for question in args.questions:
        why = search_refusal(question, prefixes)
        if why:
            print("refused: %s. Rephrase it with public terms only." % why, file=sys.stderr)
            return 1
    cooled = read_cooldown("search", root)
    if cooled:
        print("web search unavailable: cooldown active (%s). Use native WebSearch and say so." % cooled, file=sys.stderr)
        return UNAVAILABLE
    binary = agent_binary()
    if not binary:
        print("web search unavailable: Cursor's agent CLI is not installed. Use native WebSearch.", file=sys.stderr)
        return UNAVAILABLE
    model = resolve(lane_family(alt, task="web-search"), "cursor", alt)
    if not model:
        print("web search unavailable: Cursor lists no model for the web-search lane. Use native WebSearch.", file=sys.stderr)
        return UNAVAILABLE
    timeout_s = args.timeout or int(cfg["timeout_s"])
    workers = max(1, min(len(args.questions), int(cfg["max_parallel"])))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(lambda q: search_one(binary, model, q, timeout_s), args.questions))
    done = [r for r in results if r["ok"]]
    if not done:
        errors = [r["error"] for r in results if r["error"]]
        reason = "; ".join(sorted(set(errors)))[:300] or "no answer"
        if errors and all(e.startswith(("no answer within ", "exit ")) for e in errors):
            write_cooldown("search", reason, root)
        print("web search unavailable: %s. Use native WebSearch and say so." % reason, file=sys.stderr)
        return UNAVAILABLE
    text = search_render(results)
    sys.stdout.write(text)
    if args.out:
        target = Path(args.out) if os.path.isabs(args.out) else root / args.out
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("# Web search, %s\n\nRun on %s through Cursor's agent CLI.\n\n%s" % (time.strftime("%Y-%m-%d"), model, text),
                          encoding="utf-8")
    calls = sum(sum(r["tools"].values()) for r in results)
    print("[web search %s: %d of %d answered, %d tool calls, %s s at most]"
          % (model, len(done), len(results), calls, max(r["seconds"] for r in results)), file=sys.stderr)
    return 0


def sync_codex(config: Path, alt: dict, ids: list[str] | None = None, dry_run: bool = False) -> tuple[str, str] | None:
    """Rewrite only the top-level `model = "..."` line of a Codex config. Returns (old, new), or None when nothing changes."""
    family = alt.get("codex_family")
    if not family:
        raise SystemExit("routes.json alt_models has no codex_family")
    new = resolve(family, "gateway", alt, ids)
    if not new:
        raise SystemExit(f"no {family} model is listed by the gateway; Codex config left alone")
    text = config.read_text(encoding="utf-8")
    head, sep, tail = text.partition("\n[")  # top-level keys end at the first table
    match = re.search(r'^model\s*=\s*"([^"]*)"', head, re.M)
    if not match:
        raise SystemExit("no top-level model = line in the Codex config")
    if match.group(1) == new:
        return None
    if not dry_run:
        config.with_name(config.name + ".bak-model").write_text(text, encoding="utf-8")
        config.write_text(head[:match.start(1)] + new + head[match.end(1):] + sep + tail, encoding="utf-8")
    return match.group(1), new


def ask_claude(alias: str, prompt: str, system: str = "") -> int:
    """One prompt on a Claude alias: no tools, no saved session. Same call shape as the voice judge's Claude fallback."""
    if "ALT_MODEL_FAKE_REPLY" in os.environ:
        print(os.environ["ALT_MODEL_FAKE_REPLY"])
        return 0
    cmd = ["claude", "-p", prompt, "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
           "--system-prompt", system or "You are drafting a document. Reply with the draft only.",
           "--no-session-persistence", "--model", alias, "--permission-mode", "dontAsk"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd="/tmp", stdin=subprocess.DEVNULL,
                             env={**os.environ, "SESSION_MEMORY_INTERNAL": "1"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"claude {alias} unavailable: {exc}", file=sys.stderr)
        return UNAVAILABLE
    if out.returncode or not out.stdout.strip():
        print(f"claude {alias} unavailable: {(out.stderr or out.stdout).strip()[:200]}", file=sys.stderr)
        return UNAVAILABLE
    sys.stdout.write(out.stdout if out.stdout.endswith("\n") else out.stdout + "\n")
    print(f"[claude {alias}]", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("resolve", "ask"):
        p = sub.add_parser(name)
        p.add_argument("--lane", default="")
        p.add_argument("--task", default="")
        p.add_argument("--family", default="")
        p.add_argument("--source", choices=("gateway", "cursor"), default="gateway")
        p.add_argument("--no-fallback", action="store_true",
                       help="stop at the lane's first family; by default an unlisted or failing family falls through routes.json alt_models.fallbacks")
    sub.add_parser("why-not-auto", aliases=["evidence"], help="print why the suite routes by task tier and not through an auto router")
    codex = sub.add_parser("sync-codex")
    codex.add_argument("--config", default=str(Path.home() / ".codex" / "config.toml"))
    codex.add_argument("--dry-run", action="store_true")
    search = sub.add_parser("search")
    search.add_argument("questions", nargs="+")
    search.add_argument("--root", default=os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    search.add_argument("--out", default="")
    search.add_argument("--timeout", type=int, default=0)
    sub.choices["ask"].add_argument("--prompt-file", required=True)
    sub.choices["ask"].add_argument("--system", default="")
    sub.choices["ask"].add_argument("--max-tokens", type=int, default=4000)
    args = ap.parse_args(argv)
    if args.cmd in ("why-not-auto", "evidence"):
        print(why_not_auto())
        return 0
    alt = load_alt()
    if args.cmd == "sync-codex":
        change = sync_codex(Path(args.config), alt, None, args.dry_run)
        print("Codex model already current" if change is None else f"Codex model: {change[0]} -> {change[1]}" + (" (dry run)" if args.dry_run else ""))
        return 0
    if args.cmd == "search":
        return run_search(args, alt)
    chain = family_chain(alt, args.lane, args.task, args.family)
    if args.no_fallback:
        chain = chain[:1]
    fake = "ALT_MODEL_FAKE_REPLY" in os.environ and args.cmd == "ask"
    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.cmd == "ask" else ""
    last = ""
    for index, family in enumerate(chain):
        if family.startswith("claude:"):
            note = f"[fallback: {chain[0]} unavailable, using {family}]" if index else ""
            if args.cmd == "resolve":
                print(family)
            else:
                code = ask_claude(family.split(":", 1)[1], prompt, args.system)
                if code:
                    last = f"{family} unavailable"
                    continue
            if note:
                print(note, file=sys.stderr)
            return 0
        model = f"gpt-fake-{family}" if fake else resolve(family, args.source, alt)
        if not model:
            last = f"no {family} model is listed by {args.source}"
            continue
        if args.cmd == "resolve":
            print(model)
            if index:
                print(f"[fallback: {chain[0]} unavailable, using {family}]", file=sys.stderr)
            return 0
        try:
            text, usage = ask(model, prompt, args.system, args.max_tokens)
        except RuntimeError as exc:
            last = f"alt model {model} unavailable: {exc}"
            print(last, file=sys.stderr)
            continue
        sys.stdout.write(text if text.endswith("\n") else text + "\n")
        print(f"[alt model {model}: {usage.get('input_tokens', 0)} in, {usage.get('output_tokens', 0)} out]", file=sys.stderr)
        if index:
            print(f"[fallback: {chain[0]} unavailable, using {family}]", file=sys.stderr)
        return 0
    print(last or "no model available", file=sys.stderr)
    return UNAVAILABLE


if __name__ == "__main__":
    sys.exit(main())
