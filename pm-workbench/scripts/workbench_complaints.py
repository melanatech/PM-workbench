#!/usr/bin/env python3
"""workbench_complaints.py — monthly re-measure of PM complaint turns in agent chats. Standard library only.

Counts complaint turns per 100 human turns in chats newer than the last run, in both the Cursor and the
Claude Code transcripts for this workspace, grouped by eight cause classes. Writes
outputs/monthly/<date>-workbench-complaints.md with this period next to the reference line, and prints
`wrote <path>` so run_scheduled.py can put the path in its log row and banner.

There is no separate baseline pass. The first run (no state file yet) counts every chat that started
before --reference-before as the reference line, and every chat from that date on as the first period.
Later runs count chats started after the previous run. State: state/complaints-remeasure.json.

The classifier is a loose keyword pattern, not a judgment. It is good for a trend line against the same
pattern, not for an exact count; the report says so.

  python3 scripts/workbench_complaints.py                              # scheduled monthly
  python3 scripts/workbench_complaints.py --reference-before 2026-11-10  # first run: set the reference line
  python3 scripts/workbench_complaints.py --dry-run                    # print the counts, write nothing
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE = os.path.join("state", "complaints-remeasure.json")

CLASSES = [
    ("unasked-work", "Did work that was not asked for",
     r"\b(didn'?t|did not|never) ask|not what i asked|i only asked|who asked|why (did|would) you "
     r"(add|change|redesign|rewrite|remove|drop|publish|put)|i didn'?t want|out of scope"),
    ("example-not-class", "Fixed the named example, not the class",
     r"root (issue|cause|problem)|only (fixed|changed|made changes)|every (single )?(time|chat|artifact)|"
     r"without fail|same (mistake|issue|problem)|keeps? (happening|doing)|happen(ed|ing|s)? again"),
    ("skipped-workbench", "Did not read the workbench or its sources before acting",
     r"why (didn'?t|did not|wouldn'?t) you (use|read|look|check|follow|open)|you (skipped|ignored|missed)|"
     r"what else did you skip|i'?ve uploaded|i uploaded|didn'?t (read|follow)|follow the workflow"),
    ("unverified-done", "Said done without verifying, or contradicted itself",
     r"not true|that'?s (wrong|not right|incorrect)|you said|contradict|i thought you (fixed|did|said)|are you sure|(still|is|it'?s) (broken|failing|"
     r"not working)|didn'?t work|doesn'?t work|not (fixed|working)|you (claimed|reported)"),
    ("missing-pieces", "Workbench pieces missing in this IDE (agents, models, workflows)",
     r"low[- ]cost|cheap(er)? model|low intelligence|wrong model|which model|workflow-runner|"
     r"subagents? (didn'?t|did not|aren'?t|isn'?t)"),
    ("noisy-gates", "Gates or hooks firing on non-issues",
     r"too strict|ridiculously strict|claim table|false positive|keeps? (blocking|failing)|the (gate|hook)"),
    ("always-on-noise", "Too long, too technical, or wasted tokens",
     r"wasting (my )?tokens|token (cost|waste|burn)|(really|too|so) long|wall of text|too (complex|technical)|"
     r"overly (complex|technical|focused)|less technical|verbose"),
    ("context-drop", "Context dropped between drafts or sessions",
     r"i (already|just) (told|said|gave)|as i said|do i (need|have) to repeat|we (discussed|agreed|decided)|you forgot|from (before|last time)"),
]
# "<quoted agent text> -> <correction>" is how the PM marks a wrong line, so the arrow counts as a complaint.
FRUSTRATION = (r"why are you|stupid|bad at this|ridiculous|terrible|useless|frustrat|fix your mess|wtf|"
               r"\?\?\?|seriously\?|freaking|why would you|\s->\s")
COMPILED = [(cid, label, re.compile(rx, re.I)) for cid, label, rx in CLASSES]
FRUSTRATION_RE = re.compile(FRUSTRATION, re.I)

QUERY_RE = re.compile(r"<user_query>(.*?)</user_query>", re.S)
STAMP_RE = re.compile(r"<timestamp>([^<]+)</timestamp>")
# Turns that are not the PM typing: IDE follow-ups after a subagent or task, hook follow-up messages,
# compaction summaries, slash-command echoes, and local command output.
AUTO_PREFIXES = ("Perform any necessary follow-up actions", "Briefly inform the user about the task result",
                 "Shared-artifact gate failed", "This session is being continued from a previous conversation",
                 "<task-notification>", "<system_notification>", "[WORKBENCH DISPATCH BLOCK")
CLAUDE_SKIP = AUTO_PREFIXES + ("<command-", "<local-command", "Caveat:", "Stop hook feedback", "PreToolUse:",
                               "PostToolUse:", "[Request interrupted")


def p(*parts):
    return os.path.join(ROOT, *parts)


def slug(root):
    return root.strip(os.sep).replace(os.sep, "-")


def birth(path):
    st = os.stat(path)
    return datetime.datetime.fromtimestamp(getattr(st, "st_birthtime", st.st_mtime))


def parse_cursor_stamp(text):
    """'Friday, Nov 6, 2026, 4:11 PM (UTC-5)' -> naive local datetime, or None."""
    m = STAMP_RE.search(text)
    if not m:
        return None
    raw = re.sub(r"\s*\(UTC[^)]*\)", "", m.group(1)).strip()
    for fmt in ("%A, %b %d, %Y, %I:%M %p", "%A, %B %d, %Y, %I:%M %p"):
        try:
            return datetime.datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def cursor_chats(root, home):
    base = os.path.join(home, ".cursor", "projects", slug(root), "agent-transcripts")
    files = glob.glob(os.path.join(base, "*.jsonl")) + glob.glob(os.path.join(base, "*", "*.jsonl"))
    for path in files:
        if f"{os.sep}subagents{os.sep}" in path:
            continue
        turns, started = [], None
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("role") != "user":
                        continue
                    content = (row.get("message") or {}).get("content")
                    text = " ".join(c.get("text", "") for c in content if isinstance(c, dict)) \
                        if isinstance(content, list) else str(content or "")
                    m = QUERY_RE.search(text)
                    if not m:
                        continue
                    started = started or parse_cursor_stamp(text)
                    query = m.group(1).strip()
                    if not query or query.startswith(AUTO_PREFIXES):
                        continue
                    turns.append(query)
        except OSError:
            continue
        if turns:
            yield {"ide": "cursor", "id": os.path.basename(path)[:-6], "started": started or birth(path), "turns": turns}


def claude_text(message):
    content = (message or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return ""
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def claude_chats(root, home):
    base = os.path.join(home, ".claude", "projects", "-" + slug(root))
    for path in glob.glob(os.path.join(base, "*.jsonl")):
        turns, started = [], None
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if row.get("type") != "user" or row.get("isSidechain") or row.get("isMeta"):
                        continue
                    # Headless runs (scheduled jobs, `claude -p`) are not the PM typing. The VS Code panel also
                    # marks typed turns promptSource=sdk, so only the entrypoint tells the two apart.
                    if row.get("entrypoint") == "sdk-cli":
                        continue
                    text = claude_text(row.get("message")).strip()
                    if not text or text.startswith(CLAUDE_SKIP):
                        continue
                    if started is None and row.get("timestamp"):
                        try:
                            started = datetime.datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")) \
                                .astimezone().replace(tzinfo=None)
                        except ValueError:
                            pass
                    turns.append(text)
        except OSError:
            continue
        if turns:
            yield {"ide": "claude", "id": os.path.basename(path)[:-6], "started": started or birth(path), "turns": turns}


def classify(text):
    hits = [cid for cid, _, rx in COMPILED if rx.search(text)]
    return hits, bool(hits or FRUSTRATION_RE.search(text))


def tally(chats):
    out = {"chats": 0, "turns": 0, "complaints": 0, "by_ide": {}, "classes": {cid: 0 for cid, _, _ in COMPILED},
           "first": None, "last": None}
    for chat in chats:
        out["chats"] += 1
        ide = out["by_ide"].setdefault(chat["ide"], {"chats": 0, "turns": 0, "complaints": 0})
        ide["chats"] += 1
        day = chat["started"].date().isoformat()
        out["first"] = min(out["first"] or day, day)
        out["last"] = max(out["last"] or day, day)
        for turn in chat["turns"]:
            out["turns"] += 1
            ide["turns"] += 1
            hits, complaint = classify(turn)
            if complaint:
                out["complaints"] += 1
                ide["complaints"] += 1
            for cid in hits:
                out["classes"][cid] += 1
    return out


def per100(n, d):
    return f"{100.0 * n / d:.1f}" if d else "n/a"


def render(today, period, reference, window):
    lines = [
        f"# Workbench complaint re-measure, {today}",
        "",
        f"Period: chats started {window}. Reference line: chats started {reference['window']} "
        f"(set on the first run, {reference['set_on']}).",
        "",
        "Complaint turns are human turns that match a loose keyword pattern (scripts/workbench_complaints.py). "
        "Use it for the trend against the same pattern, not as an exact count. Rates are per 100 human turns.",
        "",
        "| | Reference line | This period |",
        "|---|---|---|",
        f"| Chats | {reference['chats']} | {period['chats']} |",
        f"| Human turns | {reference['turns']} | {period['turns']} |",
        f"| Complaint turns | {reference['complaints']} | {period['complaints']} |",
        f"| Complaint turns per 100 | {per100(reference['complaints'], reference['turns'])} | "
        f"{per100(period['complaints'], period['turns'])} |",
    ]
    for ide in ("cursor", "claude"):
        r = reference["by_ide"].get(ide, {"turns": 0, "complaints": 0})
        c = period["by_ide"].get(ide, {"turns": 0, "complaints": 0})
        name = "Cursor" if ide == "cursor" else "Claude Code"
        lines.append(f"| {name}: per 100 ({r['turns']} / {c['turns']} turns) | "
                     f"{per100(r['complaints'], r['turns'])} | {per100(c['complaints'], c['turns'])} |")
    lines += ["", "By cause class (per 100 human turns; a turn can match more than one class):", "",
              "| Cause class | Reference line | This period |", "|---|---|---|"]
    for cid, label, _ in COMPILED:
        lines.append(f"| {label} | {per100(reference['classes'].get(cid, 0), reference['turns'])} | "
                     f"{per100(period['classes'].get(cid, 0), period['turns'])} |")
    if period["turns"] < 50:
        lines += ["", f"This period has {period['turns']} human turns, too few to read a change from."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=ROOT)
    parser.add_argument("--home", default=os.path.expanduser("~"))
    parser.add_argument("--reference-before", help="first run only: chats before this date form the reference line")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    state_path = os.path.join(root, STATE)
    try:
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    now = datetime.datetime.now()
    chats = list(cursor_chats(root, args.home)) + list(claude_chats(root, args.home))
    if not state.get("reference"):
        before = args.reference_before or state.get("reference_before")
        if not before:
            print("No reference line yet. Run once with --reference-before YYYY-MM-DD, or put "
                  '{"reference_before": "YYYY-MM-DD"} in state/complaints-remeasure.json '
                  "(the day the process changes started).", file=sys.stderr)
            return 2
        cut = datetime.datetime.fromisoformat(before)
        ref = tally(c for c in chats if c["started"] < cut)
        ref["window"] = f"before {before}"
        ref["set_on"] = now.date().isoformat()
        since = cut
        state["reference"] = ref
    else:
        since = datetime.datetime.fromisoformat(state["last_run"])
    period = tally(c for c in chats if since <= c["started"] < now)
    window = f"{since.date().isoformat()} to {now.date().isoformat()}"
    text = render(now.date().isoformat(), period, state["reference"], window)
    if args.dry_run:
        print(text)
        return 0
    out_rel = os.path.join("outputs", "monthly", f"{now.date().isoformat()}-workbench-complaints.md")
    os.makedirs(os.path.dirname(os.path.join(root, out_rel)), exist_ok=True)
    with open(os.path.join(root, out_rel), "w", encoding="utf-8") as handle:
        handle.write(text)
    state["last_run"] = now.isoformat(timespec="seconds")
    state.setdefault("runs", []).append({"date": now.date().isoformat(), "chats": period["chats"],
                                         "turns": period["turns"], "complaints": period["complaints"],
                                         "file": out_rel})
    os.makedirs(os.path.dirname(state_path), exist_ok=True)
    with open(state_path, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=1)
    print(f"counted {period['chats']} chats, {period['turns']} human turns, {period['complaints']} complaint turns")
    print(f"wrote {out_rel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
