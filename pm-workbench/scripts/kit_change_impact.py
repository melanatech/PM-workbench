#!/usr/bin/env python3
"""Did a kit change line up with fewer complaints? Reads the change ledger and the chat transcripts. Standard library only.

The ledger is state/kit-changes.csv, one row per architectural decision or fix:
  date,id,summary,class,signal,baseline_value,commit
`class` names the problem the change targets ("invented a fact", "asked again for something already given").
`signal` names how to see it move. `complaints` scores all complaint turns; `complaints:<class id>` scores one
cause class from scripts/workbench_complaints.py (unasked-work, example-not-class, skipped-workbench,
unverified-done, missing-pieces, noisy-gates, always-on-noise, context-drop). Any other signal (re-ask rate,
tokens per turn, hook-block rate, scheduled-job failure rate) is recorded and not scored here. A change with no
measurable signal says `judgment only`.

For each change this compares the 21 days before its date with the 21 days after, using the same turn-level
measures as workbench_complaints.py (the same loose keyword pattern, per 100 human turns; chats count by the day
they started). Verdicts:
  IMPROVED       the rate fell by a fifth or more
  WORSE          the rate rose by a fifth or more
  NO CHANGE      it moved less than that
  TOO FEW TURNS  fewer than 50 human turns on one side, so nothing can be read
  OVERLAPPED     another change landed within 21 days either side, so the two cannot be told apart
It prints correlation, not cause. Complaint counts are noisy: never say a change worked on a TOO FEW TURNS result.

  python3 scripts/kit_change_impact.py                     # write outputs/monthly/<date>-kit-change-impact.md
  python3 scripts/kit_change_impact.py --dry-run           # print it
  python3 scripts/kit_change_impact.py add --summary "..." --class "..." --signal complaints:unverified-done
  python3 scripts/kit_change_impact.py add --summary "..." --class "..." --signal "judgment only"
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import workbench_complaints as wc  # noqa: E402

LEDGER = Path("state") / "kit-changes.csv"
COLUMNS = ["date", "id", "summary", "class", "signal", "baseline_value", "commit"]
WINDOW_DAYS = 21
MIN_TURNS = 50
MOVE = 0.20          # a fifth, relative
MIN_ABSOLUTE = 1.0   # and at least one complaint per 100 turns
CLASS_IDS = [cid for cid, _, _ in wc.CLASSES]
JUDGMENT = "judgment only"


def read_ledger(root: Path) -> list[dict]:
    """Rows from the ledger. An older ledger with `change` instead of `summary` still reads."""
    path = root / LEDGER
    if not path.is_file():
        return []
    with open(path, newline="", encoding="utf-8", errors="replace") as handle:
        rows = list(csv.DictReader(handle))
    out = []
    for position, row in enumerate(rows, start=1):
        text = (row.get("date") or "")[:10]
        if not re.match(r"\d{4}-\d{2}-\d{2}$", text):
            continue
        try:
            when = dt.date.fromisoformat(text)
        except ValueError:
            continue
        out.append({"date": when, "id": row.get("id") or f"row-{position}",
                    "summary": row.get("summary") or row.get("change") or "",
                    "class": row.get("class") or row.get("category") or "",
                    "signal": (row.get("signal") or "").strip(), "baseline": row.get("baseline_value") or "",
                    "commit": row.get("commit") or ""})
    return out


def signal_kind(signal: str) -> tuple[str, str | None]:
    """('complaints', None | class id), ('judgment', None) or ('other', text)."""
    text = (signal or "").strip().lower()
    if not text or text.startswith("judgment"):
        return "judgment", None
    if text == "complaints" or text.startswith("complaints:"):
        class_id = text.split(":", 1)[1].strip() if ":" in text else None
        return ("complaints", class_id) if class_id in (None, *CLASS_IDS) else ("other", signal)
    return "other", signal


def window(chats: list[dict], start: dt.date, end: dt.date, class_id: str | None) -> dict:
    inside = [chat for chat in chats if start <= chat["started"].date() < end]
    stats = wc.tally(inside)
    count = stats["classes"][class_id] if class_id else stats["complaints"]
    rate = 100.0 * count / stats["turns"] if stats["turns"] else None
    return {"turns": stats["turns"], "count": count, "rate": rate, "chats": stats["chats"]}


def judge(change: dict, ledger: list[dict], chats: list[dict], today: dt.date, window_days: int = WINDOW_DAYS,
          min_turns: int = MIN_TURNS) -> dict:
    kind, class_id = signal_kind(change["signal"])
    result = {"change": change, "kind": kind, "class_id": class_id}
    if kind != "complaints":
        result["verdict"] = "JUDGMENT ONLY" if kind == "judgment" else "NOT SCORED HERE"
        return result
    span = dt.timedelta(days=window_days)
    when = change["date"]
    before = window(chats, when - span, when, class_id)
    after_end = min(when + span, today + dt.timedelta(days=1))
    after = window(chats, when, after_end, class_id)
    result.update(before=before, after=after, after_days=max((after_end - when).days, 0))
    if before["turns"] < min_turns or after["turns"] < min_turns:
        result["verdict"] = "TOO FEW TURNS"
        return result
    near = [other["id"] for other in ledger
            if other["id"] != change["id"] and abs((other["date"] - when).days) < window_days]
    if near:
        result["verdict"] = "OVERLAPPED"
        result["overlaps"] = near
        return result
    old, new = before["rate"], after["rate"]
    if abs(new - old) < MIN_ABSOLUTE:
        result["verdict"] = "NO CHANGE"
    elif new <= old * (1 - MOVE):
        result["verdict"] = "IMPROVED"
    elif new >= old * (1 + MOVE):
        result["verdict"] = "WORSE"
    else:
        result["verdict"] = "NO CHANGE"
    return result


def cell(stats: dict | None) -> str:
    if not stats or stats["rate"] is None:
        return "no turns"
    return f"{stats['rate']:.1f} ({stats['count']} of {stats['turns']})"


def render(results: list[dict], today: dt.date, window_days: int = WINDOW_DAYS) -> str:
    lines = [
        f"# Kit change impact, {today.isoformat()}",
        "",
        f"For each change in state/kit-changes.csv: complaint turns per 100 human turns in the {window_days} days before its date and "
        f"the {window_days} days after, with the same loose keyword pattern as the monthly complaint re-measure "
        "(scripts/workbench_complaints.py). This shows what moved at the same time as a change. It does not show the change caused it. "
        "A TOO FEW TURNS or OVERLAPPED row says nothing about whether a change worked.",
        "",
    ]
    if not results:
        lines.append("No changes recorded yet. Add one with `python3 scripts/kit_change_impact.py add --summary ... --class ... --signal ...`.")
        return "\n".join(lines) + "\n"
    scored = [item for item in results if item["kind"] == "complaints"]
    if scored:
        lines += ["| Date | Change | Signal | Before per 100 (complaints of turns) | After per 100 | Verdict |",
                  "|---|---|---|---|---|---|"]
        for item in scored:
            change = item["change"]
            note = ""
            if item["verdict"] == "OVERLAPPED":
                note = " with " + ", ".join(item["overlaps"])
            elif item["after_days"] < window_days and item["verdict"] != "TOO FEW TURNS":
                note = f" (after window open: {item['after_days']} of {window_days} days)"
            lines.append(f"| {change['date'].isoformat()} | {change['id']}: {change['summary']} | {change['signal']} | "
                         f"{cell(item['before'])} | {cell(item['after'])} | {item['verdict']}{note} |")
        lines.append("")
    other = [item for item in results if item["kind"] != "complaints"]
    if other:
        lines += ["Recorded, not scored here:", ""]
        for item in other:
            change = item["change"]
            what = "judgment only" if item["kind"] == "judgment" else f"signal `{change['signal']}`"
            baseline = f", baseline {change['baseline']}" if change["baseline"] else ""
            lines.append(f"- {change['date'].isoformat()} {change['id']}: {change['summary']} ({what}{baseline})")
        lines.append("")
    counts: dict[str, int] = {}
    for item in scored:
        counts[item["verdict"]] = counts.get(item["verdict"], 0) + 1
    if counts:
        lines.append("Verdicts: " + ", ".join(f"{name} {number}" for name, number in sorted(counts.items())) + ".")
    return "\n".join(lines).rstrip() + "\n"


def next_id(rows: list[dict]) -> str:
    numbers = [int(match.group(1)) for match in (re.match(r"KC-(\d+)$", row["id"]) for row in rows) if match]
    return f"KC-{(max(numbers) + 1) if numbers else 1:03d}"


def linked_kit_root(root: Path) -> Path | None:
    """The kit checkout a live workspace's scripts/ points into, when it has its own ledger.

    A live workspace that symlinks scripts/ to the kit can hold a ledger beside the kit's local one (state/ is
    gitignored in the kit). Ids come from both so the two never hand out the same one."""
    scripts = root / "scripts"
    if not scripts.is_symlink():
        return None
    kit = scripts.resolve().parent
    return kit if kit != root.resolve() and (kit / LEDGER).is_file() else None


def add_row(root: Path, summary: str, problem: str, signal: str, baseline: str, commit: str,
            today: dt.date | None = None) -> str:
    if signal_kind(signal)[0] == "judgment":
        signal = JUDGMENT
    path = root / LEDGER
    path.parent.mkdir(parents=True, exist_ok=True)
    known = read_ledger(root)
    kit = linked_kit_root(root)
    if kit:
        known += read_ledger(kit)
    row_id = next_id(known)
    new = not path.is_file() or path.stat().st_size == 0
    with open(path, "a", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        if new:
            writer.writerow(COLUMNS)
        writer.writerow([(today or dt.date.today()).isoformat(), row_id, summary, problem, signal, baseline, commit])
    return row_id


def load_chats(root: Path, home: str) -> list[dict]:
    return list(wc.cursor_chats(str(root), home)) + list(wc.claude_chats(str(root), home))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", choices=("report", "add"), default="report")
    parser.add_argument("--root", default=os.environ.get("PM_LIVE_ROOT") or os.getcwd(), help="live workspace (default: the working directory)")
    parser.add_argument("--home", default=os.path.expanduser("~"))
    parser.add_argument("--today", help="YYYY-MM-DD, for tests")
    parser.add_argument("--window-days", type=int, default=WINDOW_DAYS)
    parser.add_argument("--dry-run", action="store_true", help="print the readout, write nothing")
    parser.add_argument("--summary")
    parser.add_argument("--class", dest="problem", help="the class of problem the change targets")
    parser.add_argument("--signal", help="complaints, complaints:<class id>, another named signal, or 'judgment only'")
    parser.add_argument("--baseline", default="", help="the signal's value on the day of the change")
    parser.add_argument("--commit", default="")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    if args.command == "add":
        if not (args.summary and args.problem and args.signal):
            print("add needs --summary, --class and --signal (use --signal 'judgment only' when nothing can be measured).", file=sys.stderr)
            return 2
        row_id = add_row(root, args.summary, args.problem, args.signal, args.baseline, args.commit, today)
        print(f"added {row_id} to {LEDGER.as_posix()}")
        return 0
    ledger = read_ledger(root)
    scored = any(signal_kind(row["signal"])[0] == "complaints" for row in ledger)
    chats = load_chats(root, args.home) if scored else []
    results = [judge(change, ledger, chats, today, args.window_days) for change in ledger]
    text = render(results, today, args.window_days)
    if args.dry_run:
        print(text)
        return 0
    out_rel = Path("outputs") / "monthly" / f"{today.isoformat()}-kit-change-impact.md"
    (root / out_rel).parent.mkdir(parents=True, exist_ok=True)
    (root / out_rel).write_text(text, encoding="utf-8")
    print(f"wrote {out_rel.as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
