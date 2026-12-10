#!/usr/bin/env python3
"""session_notice.py — open every new chat with one line about scheduled runs since the last notice.

One script for both IDEs. It reads hook JSON on stdin and answers in that IDE's format:
  * Cursor `sessionStart`            -> {"additional_context": ...}
  * Claude Code `SessionStart`       -> {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": ...}}
  * Cursor `postToolUse` (backup)    -> {"additional_context": ...} once per chat, on its first tool call, with the
    same line sessionStart computed for that chat (or a fresh one if sessionStart never fired)
Subagent sessions (a parent conversation or parent tool-call id, the background-agent flag, or a transcript under
`subagents/`) and
unattended runs (PM_SCHEDULED_TASK set by run_scheduled.py, or a `claude -p` entrypoint) get nothing and do not use
up the notice.

The line lists every row in logs/scheduled-runs.csv since the last notice, failures and successes, with the
cause of a failure (from the row note, else the matching BLOCKED row in logs/run-log.csv). With nothing new it
still says "no scheduled runs since last chat", so a silent hook shows up as a missing line. It does not depend
on macOS notification settings or on the daily brief, which is itself a scheduled job that can fail.

State: state/session-notice.json (last notice time, chats already told). Every fire is logged to
state/session-notice-log.jsonl with the payload keys, so the first real chat proves which event delivered it.
Never raises; a broken notice must not block a chat.

  python3 scripts/session_notice.py --print       # show the line now, change nothing
"""
import csv
import datetime
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEDULED_LOG = os.path.join("logs", "scheduled-runs.csv")
RUN_LOG = os.path.join("logs", "run-log.csv")
STATE = os.path.join("state", "session-notice.json")
FIRE_LOG = os.path.join("state", "session-notice-log.jsonl")
FIRST_WINDOW_DAYS = 3
QUIET = {"skipped-nothing-new": "nothing new", "skipped-done-today": "already done today",
         "skipped-cap": "skipped (daily cap)", "skipped-offline": "skipped (gateway offline)",
         "skipped-paused": "skipped (state/PAUSE)", "skipped-running": "skipped (previous run still going)"}


def p(*parts):
    return os.path.join(ROOT, *parts)


def now():
    return datetime.datetime.now()


def read_csv(rel):
    try:
        with open(p(rel), newline="", encoding="utf-8", errors="replace") as handle:
            return list(csv.DictReader(handle))
    except OSError:
        return []


def stamp(row):
    try:
        return datetime.datetime.fromisoformat(f"{row['date']}T{row['time']}")
    except (KeyError, TypeError, ValueError):
        return None


def blocked_cause(task, when, blocked):
    """Note of the BLOCKED run-log row for this task closest to `when` (within 10 minutes)."""
    best, gap = "", None
    for row in blocked:
        if row.get("workflow") != f"scheduled:{task}":
            continue
        try:
            at = datetime.datetime.fromisoformat(row["timestamp"][:19])
        except (KeyError, ValueError):
            continue
        delta = abs((at - when).total_seconds())
        if delta <= 600 and (gap is None or delta < gap):
            best, gap = row.get("note", ""), delta
    return best


def short_cause(note):
    text = (note or "").replace("BLOCKED:", "").strip()
    if "spend budget" in text or "ExceededBudget" in text:
        return "the model gateway says the account is over its spend budget"
    if "Prompt is too long" in text:
        return "prompt too long"
    if "ECONNREFUSED" in text or "Connection refused" in text:
        return "model gateway refused the connection"
    if "ran past" in text:
        return "timed out"
    return text[:120] if text else "no cause recorded"


def summarize(since):
    rows = [r for r in read_csv(SCHEDULED_LOG) if (stamp(r) or datetime.datetime.min) >= since.replace(microsecond=0)]
    if not rows:
        return "no scheduled runs since last chat"
    blocked = [r for r in read_csv(RUN_LOG) if "BLOCKED" in (r.get("note") or "")]
    tasks = {}
    for row in rows:
        tasks.setdefault(row.get("task") or "?", []).append(row)
    parts = []
    for task, items in tasks.items():
        bits = []
        ok = [r for r in items if r.get("status") == "ok"]
        failed = [r for r in items if r.get("status") == "failed"]
        if failed:
            causes = []
            for r in failed:
                cause = short_cause(r.get("note") or blocked_cause(task, stamp(r), blocked))
                if cause not in causes:
                    causes.append(cause)
            bits.append(f"failed {len(failed)}x ({'; '.join(causes)}; see logs/run-log.csv)")
        if ok:
            wrote = [r["note"] for r in ok if (r.get("note") or "").startswith("wrote ")]
            bits.append(f"ran ok {len(ok)}x" + (f" and {wrote[-1]}" if wrote else ""))
        other = {}
        for r in items:
            status = r.get("status") or "?"
            if status not in ("ok", "failed"):
                other[status] = other.get(status, 0) + 1
        for status, count in other.items():
            label = QUIET.get(status, status)
            bits.append(f"{label} {count}x")
        parts.append(f"{task} " + ", ".join(bits))
    failures = sum(1 for r in rows if r.get("status") == "failed")
    head = f"{failures} failed run(s)" if failures else "no failures"
    fell = [r for r in rows if "fell back to " in (r.get("note") or "") or "ran on " in (r.get("note") or "")]
    engine = (f"engine: Claude first; {len(fell)} run(s) used a fallback engine (last {fell[-1].get('date')} {fell[-1].get('time')[:5]})"
              if fell else "engine: Claude first, no fallback needed")
    return f"{head}. " + "; ".join(parts) + f". {engine}"


def load_state():
    try:
        with open(p(STATE), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def save_state(state):
    try:
        os.makedirs(os.path.dirname(p(STATE)), exist_ok=True)
        with open(p(STATE), "w", encoding="utf-8") as handle:
            json.dump(state, handle, indent=1)
    except OSError:
        pass


def log_fire(payload, event, delivered):
    try:
        os.makedirs(os.path.dirname(p(FIRE_LOG)), exist_ok=True)
        with open(p(FIRE_LOG), "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": now().isoformat(timespec="seconds"), "event": event,
                                     "delivered": delivered, "keys": sorted(payload),
                                     "source": payload.get("source"),
                                     "is_background_agent": payload.get("is_background_agent"),
                                     "conversation_id": payload.get("conversation_id") or payload.get("session_id"),
                                     "transcript_path": payload.get("transcript_path")})
                         + "\n")
    except OSError:
        pass


REVIEW_DUE_DAYS = 9


INSIGHTS_DUE_DAYS = 35


def insights_overdue():
    """One clause when Claude Code's /insights report is old; it needs the PM's session, so it cannot be scheduled."""
    folder = os.path.join(os.path.expanduser("~"), ".claude", "usage-data")
    try:
        stamps = [os.path.getmtime(os.path.join(folder, n)) for n in os.listdir(folder) if n.startswith("report") and n.endswith(".html")]
    except OSError:
        stamps = []
    if not stamps:
        return "No /insights report yet; the monthly editor-insights job writes one."
    age = (now() - datetime.datetime.fromtimestamp(max(stamps))).days
    return (f"/insights is {age} days old: the monthly editor-insights job has not run "
            "(python3 scripts/run_scheduled.py editor-insights).") if age > INSIGHTS_DUE_DAYS else ""


def review_overdue():
    """One clause when the weekly usage review is late, so a stopped schedule shows up in every new chat."""
    folder = p("outputs", "usage")
    try:
        names = sorted(n for n in os.listdir(folder) if re.match(r"\d{4}-\d{2}-\d{2}-(review|story)\.md$", n)
                       or re.match(r"\d{4}-\d{2}-\d{2}-story\.md$", n))
    except OSError:
        names = []
    if not names:
        return "No usage review on file yet: run /report workbench-health."
    last = datetime.datetime.strptime(names[-1][:10], "%Y-%m-%d")
    age = (now() - last).days
    if age > REVIEW_DUE_DAYS:
        return f"The usage review is {age} days old (last {names[-1][:10]}); the weekly run has not happened."
    return ""


def ship_notice():
    """Likely ships and due ship-signal check-backs, from scripts/ship_detect.py's state files. Empty when none."""
    try:
        sys.path.insert(0, os.path.join(ROOT, "scripts"))
        import ship_detect
        return " ".join(ship_detect.notice_lines(ROOT))
    except Exception:
        return ""


def notice_line(state):
    last = state.get("last_shown")
    try:
        since = datetime.datetime.fromisoformat(last) if last else None
    except ValueError:
        since = None
    if since is None:
        since = now() - datetime.timedelta(days=FIRST_WINDOW_DAYS)
        label = f"Scheduled jobs in the last {FIRST_WINDOW_DAYS} days"
    else:
        label = f"Scheduled jobs since your last chat ({since.strftime('%b %d %H:%M')})"
    summary = summarize(since)
    late = " ".join(x for x in (review_overdue(), insights_overdue(), ship_notice()) if x)
    tail = f" {late}" if late else ""
    if summary == "no scheduled runs since last chat":
        return "Scheduled jobs: no scheduled runs since last chat." + tail
    return f"{label}: {summary}." + tail


def instruction(line):
    return ("Workbench session notice. Open your first reply in this chat with the line below, verbatim, as its "
            "own first line, then answer the PM. Do not add commentary about it unless the PM asks.\n\n" + line)


def main():
    if "--print" in sys.argv[1:]:
        print(notice_line(load_state()))
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except ValueError:
        payload = {}
    event = payload.get("hook_event_name") or ""
    state = load_state()
    chat = payload.get("conversation_id") or payload.get("session_id") or ""
    transcript = str(payload.get("transcript_path") or "")
    subagent = bool(payload.get("is_background_agent") or payload.get("parent_conversation_id")
                    or payload.get("parent_tool_call_id") or "/subagents/" in transcript)
    lines = state.setdefault("lines", {})
    tool_told = state.setdefault("tool_told", [])

    unattended = bool(os.environ.get("PM_SCHEDULED_TASK")) or os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "sdk-cli"
    if event not in ("sessionStart", "SessionStart", "postToolUse") or subagent or unattended:
        print("{}")
        return 0
    if event == "SessionStart" and payload.get("source") == "compact":
        print("{}")
        return 0
    if event == "postToolUse":
        # Backup for a sessionStart whose context did not land: repeat this chat's line once, on its first tool call.
        if not chat or chat in tool_told:
            print("{}")
            return 0
        tool_told.append(chat)
        state["tool_told"] = tool_told[-200:]
    line = lines.get(chat) if chat else None
    if line is None:
        line = notice_line(state)
        state["last_shown"] = now().isoformat(timespec="seconds")
        if chat:
            lines[chat] = line
            state["lines"] = dict(list(lines.items())[-200:])
    save_state(state)
    log_fire(payload, event, True)
    if event == "SessionStart":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                 "additionalContext": instruction(line)}}))
    else:
        print(json.dumps({"additional_context": instruction(line)}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        print("{}")
        sys.exit(0)
