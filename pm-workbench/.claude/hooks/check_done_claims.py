#!/usr/bin/env python3
"""Stop hook: a reply that says work is done must show the check that proves it.

The usage review found the assistant saying "fixed", "pushed", "processed" or "all done" when it was not, which
cost the PM a correction round each time. This reads the last reply and the tool calls of the same turn. A done
claim passes when the turn ran something that verifies it: a test or check command, a read-back of the file, a
git log or status, or a live-record read after a write. It also passes when the reply says "not verified".

Blocks once per reply (exit 0 with a block decision, so Claude can add the check or soften the claim); a second
stop on the same reply is allowed through. Fails open.
"""
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _common import payload, root  # noqa: E402

CLAIM = re.compile(
    r"\b(I(?:'ve| have)?|it'?s|it is|that'?s|this is|all|everything(?: is)?|now)\s+"
    r"(?:been\s+)?(fixed|pushed|deployed|processed|published|merged|done|completed|resolved|working)\b"
    r"|\b(fixed|pushed|published|merged) (?:and|it)\b"
    r"|^\s*(?:[-*]\s*)?(?:\*\*)?(Fixed|Done|Pushed|Published|Merged)(?:\*\*)?[.:]",
    re.I | re.M)
HEDGE = re.compile(r"not verified|unverified|haven'?t (?:checked|verified|run|tested)|did not (?:check|verify|run)|"
                   r"couldn'?t (?:check|verify)|was denied|is blocked|not (?:yet )?pushed|isn'?t pushed", re.I)
VERIFY = re.compile(r"\b(unittest|pytest|npm (?:run )?test|check_[a-z_]+\.py|--check|--dry-run|git (?:log|status|diff|show)|"
                    r"gh (?:pr|run) (?:view|checks|status)|launchctl list|diff |cmp |md5|wc -l|grep -c|test -[ef]|ls -la|"
                    r"register_guard\.py check|workbench_health\.py|curl -s)", re.I)
READ_TOOLS = {"Read", "Grep", "Glob"}
LIVE_READS = re.compile(r"get[A-Z]\w*|search\w*|list\w*|executeRead|fetch\w*", re.I)
STATE = os.path.join("state", "hooks", "done-claims.json")


def turn_events(path):
    """(last assistant text, tool calls since the PM's last message)."""
    calls, text = [], ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                role = ev.get("type") or ev.get("role")
                msg = ev.get("message") or {}
                content = msg.get("content")
                if role == "user" and not ev.get("isSidechain"):
                    is_result = isinstance(content, list) and any(
                        isinstance(c, dict) and c.get("type") == "tool_result" for c in content)
                    typed = isinstance(content, str) or (isinstance(content, list) and any(
                        isinstance(c, dict) and c.get("type") == "text" for c in content))
                    if typed and not is_result:
                        joined = content if isinstance(content, str) else " ".join(
                            c.get("text") or "" for c in content if isinstance(c, dict) and c.get("type") == "text"
                        )
                        if "<available_subagent_types>" not in joined or "<user_query>" in joined:
                            calls, text = [], ""
                elif role == "assistant" and isinstance(content, list):
                    parts = [c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text"]
                    if any(p.strip() for p in parts):
                        text = "\n".join(parts)
                    calls += [c for c in content if isinstance(c, dict) and c.get("type") == "tool_use"]
    except OSError:
        pass
    return text, calls


def verified(calls):
    wrote = False
    for c in calls:
        name, i = c.get("name", ""), c.get("input") or {}
        if name in ("Bash", "Shell") and VERIFY.search(str(i.get("command", ""))):
            return True
        if name in ("Write", "Edit", "StrReplace", "MultiEdit"):
            wrote = True
        elif wrote and (name in READ_TOOLS or (name.startswith("mcp__") and LIVE_READS.search(name.split("__")[-1]))):
            return True
    return False


def main():
    data = payload()
    if data.get("stop_hook_active"):
        return
    text, calls = turn_events(data.get("transcript_path") or "")
    claim = CLAIM.search(text or "")
    if not claim or HEDGE.search(text) or verified(calls):
        return
    base = root()
    key = hashlib.sha1((text or "").encode()).hexdigest()[:16]
    path = os.path.join(base, STATE)
    try:
        seen = json.load(open(path))
    except (OSError, ValueError):
        seen = {}
    if seen.get(key):
        return
    seen[key] = 1
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(dict(list(seen.items())[-200:]), open(path, "w"))
    phrase = claim.group(0).strip()[:60]
    print(json.dumps({"decision": "block", "reason": (
        f"The reply says \"{phrase}\" but this turn ran nothing that checks it. Run the check (the test, the "
        "read-back, git log or status, or a read of the live record) and name it in the reply, or say "
        "\"not verified\" next to the claim.")}))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # fail open
        sys.stderr.write(f"[workbench hook] check_done_claims skipped: {exc}\n")
    sys.exit(0)
