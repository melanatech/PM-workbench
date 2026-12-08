"""Shared helpers for the session-memory hooks (Plan E Part 2). Standard library only.

Every hook fails open: any error, an unrecognized payload, a subagent payload, or
SESSION_MEMORY_INTERNAL=1 means exit 0 with no output. Works on both Claude Code
and Cursor payloads. Session memory never writes a project's own files (pm-brain,
registers); it only writes under its data home.
"""
import datetime
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager

HERE = os.path.dirname(os.path.abspath(__file__))
MODULE = os.path.dirname(HERE)
INSTRUCTIONS = os.path.join(MODULE, "haiku-instructions.md")
SNAPSHOT_SECTIONS = ("Goal", "Where it stands")
SECTIONS = SNAPSHOT_SECTIONS + ("Decisions", "Constraints", "Corrections", "Don't retry", "Open questions")
CURSOR_KEYS = ("cursor_version", "conversation_id", "workspace_roots", "generation_id")
CORRECTION_WORDS = re.compile(r"\b(no|don't|dont|wrong|instead|stop|undo|actually|scratch that)\b", re.I)
USER_QUERY_RE = re.compile(r"<user_query>\s*(.*?)\s*</user_query>", re.S)

PREFACE = (
    "The conversation was just compacted. These decisions, constraints and corrections from earlier in this "
    "session still apply and take precedence over the summary. If one conflicts with something said more "
    "recently, the more recent statement wins; point out the conflict in one line. "
    "Precedence: within this session, the newer statement wins. For a durable fact the project keeps in its own "
    "memory file (for example reference/context/pm-brain.md), the newer of the two wins: if an entry below is "
    "newer, follow the project's own rule for saving a PM correction (CLAUDE.md) so the file agrees; if the file "
    "was updated after the entry, the file wins. Session memory never edits that file itself."
)


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def data_home():
    return os.path.expanduser(os.environ.get("SESSION_MEMORY_HOME") or "~/.claude/session-memory")


def is_cursor(payload):
    """True when the hook payload came from Cursor Agent rather than Claude Code."""
    return isinstance(payload, dict) and (
        bool(payload.get("_is_cursor")) or any(key in payload for key in CURSOR_KEYS)
    )


def is_subagent(payload):
    """True when the hook fired inside a subagent or background worker rather than the main chat."""
    if not isinstance(payload, dict):
        return False
    if payload.get("is_background_agent") or payload.get("parent_agent_id") or payload.get("subagent_id"):
        return True
    parent_conv = payload.get("parent_conversation_id")
    conv = payload.get("conversation_id")
    if parent_conv and conv and parent_conv != conv:
        return True
    tp = str(payload.get("transcript_path") or "")
    if "/subagents/" in tp:
        return True
    return False


def read_payload():
    """The normalized hook payload, or None when this hook must stay silent."""
    if os.environ.get("SESSION_MEMORY_INTERNAL") == "1":
        return None
    try:
        data = json.load(sys.stdin)
    except Exception:
        return None
    if not isinstance(data, dict) or is_subagent(data):
        return None
    cursor = is_cursor(data)
    sid = data.get("session_id") or data.get("conversation_id")
    if not sid:
        return None
    out = dict(data)
    out["session_id"] = str(sid)
    out["_is_cursor"] = cursor
    if not out.get("cwd"):
        roots = out.get("workspace_roots")
        if isinstance(roots, list) and roots:
            out["cwd"] = str(roots[0])
    return out


def slug(cwd):
    return (cwd or "unknown").replace("/", "-")


def project_root(cwd=None):
    """The project a session belongs to, not the folder the agent last moved into.

    The hook payload's cwd follows the agent into subfolders, so keying by it filed one chat's
    register under many folders and /pickup, which looks under the project, found none of them.
    Claude Code sets CLAUDE_PROJECT_DIR (and Cursor sets CURSOR_PROJECT_DIR) to the folder the
    session started in. Without it, use the nearest parent that holds a .claude folder (a symlink
    counts), stopping before the home folder.
    """
    env = os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("CURSOR_PROJECT_DIR")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    start = os.path.abspath(cwd or os.getcwd())
    home = os.path.abspath(os.path.expanduser("~"))
    here = start
    while here not in ("/", home):
        if os.path.lexists(os.path.join(here, ".claude")):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            break
        here = parent
    return start


def project_dir(payload):
    path = os.path.join(data_home(), slug(project_root(payload.get("cwd"))))
    os.makedirs(path, exist_ok=True)
    return path


def register_path(payload, session_id=None):
    return os.path.join(project_dir(payload), f"{session_id or payload['session_id']}.jsonl")


def pending_context_path(payload):
    return register_path(payload) + ".pending-context.json"


def restore_pending_path(payload):
    return register_path(payload) + ".restore-pending"


def mark_restore_pending(payload):
    try:
        with open(restore_pending_path(payload), "w", encoding="utf-8") as handle:
            handle.write(now_iso() + "\n")
    except OSError:
        pass


def consume_restore_text(payload, rows=None):
    """If compaction just happened (via preCompact marker or a new summary row in Cursor), return restore text."""
    path = register_path(payload)
    marker = restore_pending_path(payload)
    triggered = os.path.exists(marker)
    compaction_count = count_compactions(rows) if rows is not None else 0
    seen_path = path + ".compactions-seen"
    try:
        seen = int(open(seen_path, encoding="utf-8").read().strip() or 0)
    except (OSError, ValueError):
        seen = 0
    if compaction_count > seen:
        triggered = True
    if not triggered:
        return None
    try:
        if os.path.exists(marker):
            os.remove(marker)
    except OSError:
        pass
    if compaction_count > seen:
        try:
            with open(seen_path, "w", encoding="utf-8") as handle:
                handle.write(str(compaction_count))
        except OSError:
            pass
    with locked(path, wait=10):
        active = active_entries(load_entries(path))
    if not active:
        return None
    log_event(payload, "restore", entries=len(active))
    return PREFACE + "\n\n" + render(active)


def queue_pending_context(payload, text):
    if not text or not text.strip():
        return
    p = pending_context_path(payload)
    with locked(p, wait=2) as got:
        if not got:
            return
        try:
            items = json.load(open(p, encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except (OSError, ValueError):
            items = []
        if text.strip() not in items:
            items.append(text.strip())
        with open(p, "w", encoding="utf-8") as handle:
            json.dump(items, handle, ensure_ascii=False)


def pop_pending_context(payload):
    p = pending_context_path(payload)
    if not os.path.exists(p):
        return []
    with locked(p, wait=2) as got:
        if not got:
            return []
        try:
            items = json.load(open(p, encoding="utf-8"))
        except (OSError, ValueError):
            items = []
        try:
            os.remove(p)
        except OSError:
            pass
        return [str(x) for x in items if isinstance(x, str) and x.strip()] if isinstance(items, list) else []


def now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


def log_event(payload, event, **fields):
    try:
        with open(os.path.join(project_dir(payload), "log.jsonl"), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": now_iso(), "session": payload.get("session_id"), "event": event,
                                     **fields}, ensure_ascii=False) + "\n")
    except OSError:
        pass


@contextmanager
def locked(path, wait=10.0):
    """Exclusive lock on <path>.lock. Yields True if taken within `wait` seconds."""
    handle = open(path + ".lock", "a+")
    deadline, got = time.time() + wait, False
    try:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except OSError:
                if time.time() >= deadline:
                    break
                time.sleep(0.1)
        yield got
    finally:
        if got:
            fcntl.flock(handle, fcntl.LOCK_UN)
        handle.close()


# ---- register (same supersession rule as pm-workbench/scripts/register_view.py) ----

def superseded_ids(entries):
    """Ids a later entry lists in `supersedes`, plus entries an audit dropped."""
    seen, gone = set(), set()
    for entry in entries:
        for old in entry.get("supersedes") or []:
            if old in seen and old != entry.get("id"):
                gone.add(old)
        if entry.get("dropped"):
            gone.add(entry.get("id"))
        seen.add(entry.get("id"))
    return gone


def active_entries(entries):
    gone = superseded_ids(entries)
    return [e for e in entries if e.get("id") not in gone and e.get("section") != "audit"]


def load_entries(path):
    out = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        pass
    return out


def append_entries(path, new):
    with open(path, "a", encoding="utf-8") as handle:
        for entry in new:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def next_id(entries):
    nums = [int(e["id"][1:]) for e in entries if re.fullmatch(r"e\d+", str(e.get("id", "")))]
    return f"e{max(nums, default=0) + 1}"


def apply_ops(entries, ops, turn=None):
    """Turn model operations into new register lines. Unknown ops and sections are ignored."""
    new, known = [], {e.get("id") for e in entries}
    active = active_entries(entries)
    for op in ops if isinstance(ops, list) else []:
        if not isinstance(op, dict):
            continue
        kind, section, text = op.get("op"), op.get("section"), (op.get("text") or "").strip()
        ids = [i for i in op.get("ids") or [] if i in known]
        if kind == "drop" and ids:
            for i in ids:
                new.append({"id": next_id(entries + new), "section": "audit", "text": f"dropped {i}",
                            "date": now_iso(), "turn": turn, "supersedes": [i], "dropped": False})
            continue
        if kind not in ("add", "supersede") or section not in SECTIONS or not text:
            continue
        if section == "Goal" and kind == "add" and any(e.get("section") == "Goal" for e in active):
            # A second Goal is a next step the model misfiled. The subject stays; the text goes to Where it stands.
            section = "Where it stands"
            ids = [e["id"] for e in active if e.get("section") == "Where it stands"]
        if section == "Where it stands":
            ids = sorted(set(ids) | {e["id"] for e in active if e.get("section") == section})
        if kind == "add" and section != "Where it stands":
            ids = []
        new.append({"id": next_id(entries + new), "section": section, "text": text[:1200], "date": now_iso(),
                    "turn": turn, "supersedes": ids, "dropped": False})
    return new


def render(entries, heading=True):
    lines = []
    for section in SECTIONS:
        items = [e for e in entries if e.get("section") == section]
        if items:
            if heading:
                lines.append(f"## {section}")
            lines += [f"- [{e['id']}, {str(e.get('date', ''))[:10]}] {e['text']}" for e in items]
    return "\n".join(lines)


def word_count(entries):
    return sum(len((e.get("text") or "").split()) for e in entries)


# ---- index ----

def update_index(payload, **fields):
    path = os.path.join(project_dir(payload), "index.json")
    with locked(path, wait=5) as got:
        if not got:
            return
        try:
            index = json.load(open(path, encoding="utf-8"))
        except (OSError, ValueError):
            index = {}
        rec = index.setdefault(payload["session_id"], {"first": now_iso(), "captures": 0})
        rec["last"] = now_iso()
        for key, value in fields.items():
            if key == "captures_add":
                rec["captures"] = rec.get("captures", 0) + value
            elif key == "picked_from":
                rec.setdefault("picked_from", []).append(value)
            else:
                rec[key] = value
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(index, handle, indent=1, ensure_ascii=False)
    return rec


def read_index(payload):
    try:
        return json.load(open(os.path.join(project_dir(payload), "index.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ---- transcript ----

def transcript_entries(path):
    out = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                role = row.get("type") or row.get("role")
                if role in ("user", "assistant") and not row.get("isSidechain"):
                    if "type" not in row:
                        row = {**row, "type": role}
                    out.append(row)
    except (OSError, TypeError):
        pass
    return out


def _raw_row_text(row):
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list) and not any(b.get("type") == "tool_result" for b in content if isinstance(b, dict)):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return None


def count_compactions(rows):
    count = 0
    for row in rows or []:
        if (row.get("type") or row.get("role")) != "user":
            continue
        raw = _raw_row_text(row) or ""
        if "<summary_content>" in raw or "Your conversation was summarized due to context constraints" in raw:
            count += 1
    return count


def user_text(row):
    """Text the user typed, or None for tool results, system wrappers, and compaction rows."""
    raw = _raw_row_text(row)
    if not raw:
        return None
    m = USER_QUERY_RE.search(raw)
    if m:
        extracted = m.group(1).strip()
        return extracted or None
    if "<available_subagent_types>" in raw or "<summary_content>" in raw:
        return None
    return raw


def assistant_text(row):
    content = (row.get("message") or {}).get("content")
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return content if isinstance(content, str) else ""


def tool_errors(row):
    content = (row.get("message") or {}).get("content")
    if not isinstance(content, list):
        return ""
    errs = []
    for block in content:
        if isinstance(block, dict) and block.get("type") == "tool_result" and block.get("is_error"):
            body = block.get("content")
            errs.append(body if isinstance(body, str) else json.dumps(body)[:300])
    return " ".join(errs)


def exchanges(rows):
    """[(user_prompt, assistant_text, tool_errors)] in order."""
    out = []
    for row in rows:
        if row.get("type") == "user":
            text = user_text(row)
            if text is not None:
                out.append([text, "", ""])
            elif out:
                out[-1][2] += tool_errors(row)
        elif out:
            out[-1][1] += (" " if out[-1][1] else "") + assistant_text(row)
    return [tuple(x) for x in out]


def last_usage(rows, payload=None):
    """(timestamp, context_tokens) of the last assistant row with usage, or fallback to index metadata."""
    for row in reversed(rows):
        usage = (row.get("message") or {}).get("usage") if row.get("type") == "assistant" else None
        if usage:
            tokens = sum(int(usage.get(k) or 0) for k in
                         ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            return row.get("timestamp"), tokens
    if payload:
        rec = read_index(payload).get(payload.get("session_id") or "") or {}
        if rec.get("last_tokens") and rec.get("last"):
            return rec.get("last"), int(rec.get("last_tokens") or 0)
    return None, 0


def parse_ts(text):
    try:
        return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None


def prompt_hash(text):
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


# ---- model calls ----

def call_budget_ok(record=True):
    """Daily cap on headless model calls across all projects (SESSION_MEMORY_DAILY_CALLS, default 200)."""
    cap = env_int("SESSION_MEMORY_DAILY_CALLS", 200)
    path = os.path.join(data_home(), f"calls-{datetime.date.today().isoformat()}.count")
    os.makedirs(data_home(), exist_ok=True)
    with locked(path, wait=2) as got:
        if not got:
            return False
        try:
            used = int(open(path).read().strip() or 0)
        except (OSError, ValueError):
            used = 0
        if used >= cap:
            return False
        if record:
            with open(path, "w") as handle:
                handle.write(str(used + 1))
    return True


LEAN_SYSTEM = "Answer the prompt. Reply with JSON only."


def lean_cwd():
    """A folder with no CLAUDE.md and no project hooks, so a question-only call stays small."""
    path = os.path.join(tempfile.gettempdir(), "claude-lean-call")
    os.makedirs(path, exist_ok=True)
    return path


def lean_args():
    """A question-only call: no tools, no MCP, no skills, no default system prompt, not saved."""
    return ["--tools", "", "--strict-mcp-config", "--disable-slash-commands",
            "--system-prompt", LEAN_SYSTEM, "--no-session-persistence"]


def _clean_claude_env():
    env = {**os.environ, "SESSION_MEMORY_INTERNAL": "1"}
    if not os.environ.get("SESSION_MEMORY_CLAUDE"):
        try:
            user_cfg = json.load(open(os.path.expanduser("~/.claude/settings.json"), encoding="utf-8"))
            if user_cfg.get("apiKeyHelper"):
                env.pop("ANTHROPIC_AUTH_TOKEN", None)
        except (OSError, ValueError):
            pass
    return env


def _cursor_agent_model(requested):
    m = (requested or "haiku").lower()
    if m == "haiku":
        return "claude-4.5-haiku-thinking"
    return requested or "claude-4.5-haiku-thinking"


def ask_model(prompt, timeout=60, model=None):
    """Run the headless model once. Falls back to Cursor's `agent` CLI when `claude -p` is unavailable."""
    if not call_budget_ok():
        return None
    override = os.environ.get("SESSION_MEMORY_CLAUDE")
    claude = override or "claude"
    chosen_model = model or os.environ.get("SESSION_MEMORY_MODEL", "haiku")
    env = _clean_claude_env()
    try:
        result = subprocess.run([claude, "-p", prompt, *lean_args(), "--permission-mode", "dontAsk",
                                 "--model", chosen_model],
                                capture_output=True, text=True, timeout=timeout, env=env, cwd=lean_cwd())
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout
        if override:
            return result.stdout if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        if override:
            return None

    agent_bin = os.environ.get("SESSION_MEMORY_CURSOR_AGENT") or shutil.which("agent")
    if not agent_bin:
        return None
    try:
        fallback = subprocess.run(
            [
                agent_bin,
                "-p",
                f"{LEAN_SYSTEM}\n\n{prompt}",
                "--output-format",
                "text",
                "--mode",
                "ask",
                "--trust",
                "--workspace",
                lean_cwd(),
                "--model",
                _cursor_agent_model(chosen_model),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "SESSION_MEMORY_INTERNAL": "1"},
            cwd=lean_cwd(),
        )
        return fallback.stdout if fallback.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def parse_json(text):
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        return json.loads(match.group(0))
    except ValueError:
        return None


def instructions():
    try:
        return open(INSTRUCTIONS, encoding="utf-8").read()
    except OSError:
        return ""


def emit_context(event, text, user_message=None, payload=None):
    if payload and is_cursor(payload):
        raw_ev = str(payload.get("hook_event_name") or event)
        if raw_ev in ("beforeSubmitPrompt", "UserPromptSubmit"):
            queue_pending_context(payload, text)
            print("{}")
            return
        print(json.dumps({"additional_context": text}, ensure_ascii=False))
        return
    out = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    if user_message:
        out["systemMessage"] = user_message
    print(json.dumps(out))
