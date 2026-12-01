#!/usr/bin/env python3
"""brief_digest.py — the bounded gather for /brief daily-brief. Standard library only.

The brief is a digest of counts and deltas. Reading whole registers and logs into the brief's context put the
scheduled run over the model's prompt limit, so this script reads them and prints only what the brief reports:
counts, short themes, and capped lists. The output stays a few kilobytes however large the registers grow.

  python3 scripts/brief_digest.py --root ~/pm-live
  python3 scripts/brief_digest.py --root ~/pm-live --since 2026-11-01 --limit 5

--since defaults to state/last-brief-date.txt (or 7 days ago when that file is missing). Read-only: it does not
update last-brief-date.txt; the workflow does that after the brief is written.
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime
import os
import re
import sys
from pathlib import Path

WIDTH = 140
TERMINAL_STAGES = {"launched", "killed", "dropped", "archived", "done"}
FLAG_HEADING_RE = re.compile(r"^#{1,4}\s.*\b(flag|flags|open|drift|mismatch)", re.I)
DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*]|\d+[.)]|\|)\s*")
THEME_SPLIT_RE = re.compile(r"[;(:.,]")


def clip(text: str, width: int = WIDTH) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", errors="replace", newline="") as handle:
        return list(csv.DictReader(handle))


def capped(items: list[str], limit: int) -> list[str]:
    out = items[:limit]
    if len(items) > limit:
        out.append(f"+{len(items) - limit} more")
    return out


def read_since(root: Path) -> str:
    path = root / "state" / "last-brief-date.txt"
    try:
        found = DATE_RE.search(path.read_text(encoding="utf-8"))
        if found:
            return found.group(1)
    except OSError:
        pass
    return (datetime.date.today() - datetime.timedelta(days=7)).isoformat()


def evidence(root: Path, since: str, limit: int) -> list[str]:
    new = [r for r in rows(root / "registers" / "evidence.csv") if (r.get("capture_date") or "")[:10] > since]
    themes = collections.Counter(
        clip(THEME_SPLIT_RE.split(r.get("related_feature") or r.get("workflow_stage") or "unlabeled")[0].strip()
             or "unlabeled", 50)
        for r in new)
    lines = [f"evidence: {len(new)} new since {since}"]
    lines += [f"  theme: {name} ({n})" for name, n in themes.most_common(limit)]
    return lines


def commitments(root: Path, today: str, limit: int) -> list[str]:
    due, overdue, undated = [], [], 0
    for r in rows(root / "registers" / "commitments.csv"):
        if (r.get("status") or "").strip().lower() not in ("open", "in progress", "in-progress", "blocked"):
            continue
        when = (r.get("due_date") or "").strip()[:10]
        if not DATE_RE.fullmatch(when or "x"):
            undated += 1
            continue
        line = f"  {r.get('id')} due {when} | {r.get('owner') or '?'} | {clip(r.get('description') or '', 90)}"
        if when == today:
            due.append(line)
        elif when < today:
            overdue.append((when, line))
    overdue.sort()
    lines = [f"commitments: due_today={len(due)} overdue={len(overdue)} open_without_date={undated}"]
    lines += capped(due, limit)
    lines += capped([line for _when, line in overdue], limit)
    return lines


def initiatives(root: Path, today: datetime.date, stale_days: int, limit: int) -> list[str]:
    stale = []
    for r in rows(root / "registers" / "initiatives.csv"):
        stage = (r.get("stage") or "").strip().lower()
        found = DATE_RE.search(r.get("last_updated") or "")
        if stage in TERMINAL_STAGES or not found:
            continue
        age = (today - datetime.date.fromisoformat(found.group(1))).days
        if age >= stale_days:
            stale.append((age, f"  {r.get('id')} {clip(r.get('name') or '', 60)} | stage={stage} | "
                               f"last_updated={found.group(1)} ({age}d)"))
    stale.sort(reverse=True)
    lines = [f"initiatives: {len(stale)} not updated in {stale_days}+ days (candidates; judge against stage)"]
    return lines + capped([line for _age, line in stale], limit)


def inbox(root: Path, limit: int) -> list[str]:
    base = root / "inbox"
    counts: collections.Counter = collections.Counter()
    meetings = []
    if base.is_dir():
        for path in base.rglob("*"):
            rel = path.relative_to(base)
            if not path.is_file() or any(part.startswith(".") for part in rel.parts):
                continue
            kind = rel.parts[0] if len(rel.parts) > 1 else "(top level)"
            counts[kind] += 1
            if kind == "meetings":
                meetings.append(f"  meeting: {clip(rel.as_posix(), 100)}")
    by_type = " ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "none"
    return [f"inbox: {sum(counts.values())} unprocessed ({by_type})"] + capped(sorted(meetings), limit)


def jira_reconcile(root: Path, limit: int) -> list[str]:
    found = sorted((root / "outputs" / "weekly").glob("*-jira-reconcile.md"))
    if not found:
        return ["jira-reconcile: none found"]
    latest = found[-1]
    flags, in_flags = [], False
    for line in latest.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("#"):
            in_flags = bool(FLAG_HEADING_RE.match(line))
            continue
        item = LIST_ITEM_RE.match(line)
        if in_flags and item and not set(line.strip()) <= set("|-: "):
            flags.append(f"  flag: {clip(line[item.end():], 120)}")
    rel = latest.relative_to(root).as_posix()
    return [f"jira-reconcile: latest {rel}, {len(flags)} lines under flag headings"] + capped(flags, limit)


def unreviewed(root: Path, since: str, limit: int) -> list[str]:
    lines = []
    for name in ("todo-drafts", "todo-proposals"):
        base = root / "outputs" / name
        files = []
        if base.is_dir():
            for path in base.rglob("*.md"):
                stamp = datetime.date.fromtimestamp(path.stat().st_mtime).isoformat()
                if stamp > since:
                    files.append(path.relative_to(root).as_posix())
        lines.append(f"{name}: {len(files)} changed since {since}")
        lines += [f"  {f}" for f in capped(sorted(files, reverse=True), limit)]
    return lines


def scheduled(root: Path, since: str, limit: int) -> list[str]:
    groups: dict = collections.OrderedDict()
    for r in rows(root / "logs" / "scheduled-runs.csv"):
        if (r.get("date") or "") <= since or r.get("status") not in ("failed", "skipped-paused"):
            continue
        key = (r.get("task") or "?", r.get("status"))
        count, _last = groups.get(key, (0, ""))
        groups[key] = (count + 1, f"{r.get('date')} {r.get('time') or ''}".strip())
    lines = [f"scheduled-runs: {sum(c for c, _ in groups.values())} failed or skipped-paused since {since}"]
    return lines + capped([f"  {task} {status} x{c}, last {last}" for (task, status), (c, last) in groups.items()],
                          limit)


def blocked(root: Path, since: str, limit: int) -> list[str]:
    latest: dict = collections.OrderedDict()
    counts: collections.Counter = collections.Counter()
    for r in rows(root / "logs" / "run-log.csv"):
        stamp = (r.get("timestamp") or r.get("date") or "")[:19]
        note = r.get("note") or ""
        is_blocked = "BLOCKED" in note.upper() or (r.get("success") or "").lower() == "blocked"
        if stamp[:10] <= since or not is_blocked:
            continue
        workflow = r.get("workflow") or "?"
        counts[workflow] += 1
        latest.pop(workflow, None)
        latest[workflow] = (stamp, note)
    lines = [f"blocked: {sum(counts.values())} BLOCKED rows in logs/run-log.csv since {since}"]
    items = [f"  {wf} x{counts[wf]}, latest {stamp}: {clip(note, 110)}"
             for wf, (stamp, note) in reversed(list(latest.items()))]
    return lines + capped(items, limit)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=os.environ.get("PM_LIVE_ROOT") or os.getcwd())
    parser.add_argument("--since", help="YYYY-MM-DD; default state/last-brief-date.txt")
    parser.add_argument("--limit", type=int, default=8, help="max items per list")
    parser.add_argument("--stale-days", type=int, default=30)
    args = parser.parse_args(argv)
    root = Path(os.path.expanduser(args.root)).resolve()
    if not (root / "registers").is_dir():
        print(f"ERROR: no registers/ under {root}", file=sys.stderr)
        return 2
    since = args.since or read_since(root)
    today = datetime.date.today()
    print(f"since={since} today={today.isoformat()}")
    for section in (
        evidence(root, since, args.limit),
        commitments(root, today.isoformat(), args.limit),
        initiatives(root, today, args.stale_days, args.limit),
        inbox(root, args.limit),
        jira_reconcile(root, args.limit),
        unreviewed(root, since, args.limit),
        scheduled(root, since, args.limit),
        blocked(root, since, args.limit),
    ):
        print("\n".join(section))
    return 0


if __name__ == "__main__":
    sys.exit(main())
