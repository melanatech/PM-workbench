#!/usr/bin/env python3
"""Archive old register rows so the active files stay small. Standard library only.

Moves rows that are both old (default: more than 6 months) and finished to
archive/registers/<name>-<year>-H<1|2>.csv, appending to an existing archive file. Rows are never
deleted. A row that is still live stays in the active file however old it is:

  evidence      any row whose capture_date is past the cutoff
  decisions     past the cutoff and superseded by a later decision (named in its `supersedes`)
  commitments   past the cutoff and status done, dropped or cancelled
  risks         past the cutoff and status resolved or closed
  todos         past the cutoff and status done, dropped or cancelled
  okr-history   past the cutoff and not the newest row for its metric, timeframe and filters

initiatives.csv is never rotated. A row with no readable date stays. One run moves at most 40% of a
register, oldest first, so the register guard (it restores a register that lost more than half its rows)
never reads a rotation as damage; run again for the rest.

  python3 scripts/rotate_registers.py --dry-run         # show what would move
  python3 scripts/rotate_registers.py                   # move everything eligible
  python3 scripts/rotate_registers.py --auto            # only a register past a threshold (the weekly health job)
  python3 scripts/rotate_registers.py --months 12 --root ~/pm-live

--auto rotates a register only when it has 20 or more eligible rows, or is over 1000 rows or 500 KB and has
at least one. Before it writes, it saves a copy of every register in state/register-backups/<stamp>/, the
folder the register guard compares against. When rows move it writes state/rotation/<date>-rotation.md
and prints `wrote <path>`. A second run right after moves nothing.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import os
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

CLOSED_COMMITMENT = {"done", "dropped", "cancelled", "canceled", "closed", "complete", "completed"}
CLOSED_RISK = {"resolved", "closed", "retired"}
CLOSED_TODO = {"done", "dropped", "cancelled", "canceled", "closed", "complete", "completed"}

MAX_SHARE = 0.4
AUTO_MIN_ROWS = 20
AUTO_BIG_ROWS = 1000
AUTO_BIG_BYTES = 500 * 1024

# relative path -> (archive name, date column)
REGISTERS = {
    "registers/evidence.csv": ("evidence", "capture_date"),
    "registers/decisions.csv": ("decisions", "date"),
    "registers/commitments.csv": ("commitments", "last_updated"),
    "registers/risks.csv": ("risks", "date_raised"),
    "registers/todos.csv": ("todos", "last_updated"),
    "state/okr-history.csv": ("okr-history", "as_of_date"),
}


def parse_date(value: str) -> dt.date | None:
    match = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})", value or "")
    if not match:
        return None
    try:
        return dt.date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def months_back(today: dt.date, months: int) -> dt.date:
    index = today.year * 12 + (today.month - 1) - months
    year, month = divmod(index, 12)
    month += 1
    last_day = [31, 29 if year % 4 == 0 and (year % 100 or year % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][month - 1]
    return dt.date(year, month, min(today.day, last_day))


def read_table(path: Path) -> tuple[list[str], list[list[str]], str]:
    raw = path.read_bytes()
    newline = "\r\n" if b"\r\n" in raw[:4096] else "\n"
    text = raw.decode("utf-8", errors="replace")
    # newline="" keeps the original line breaks, so a quoted field that spans lines survives.
    rows = list(csv.reader(io.StringIO(text, newline="")))
    if not rows:
        return [], [], newline
    return rows[0], [row for row in rows[1:] if any(cell.strip() for cell in row)], newline


def write_table(path: Path, header: list[str], rows: list[list[str]], newline: str) -> None:
    tmp = path.with_name(path.name + ".rotate-tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator=newline)
        writer.writerow(header)
        writer.writerows(rows)
    os.replace(tmp, path)


def superseded_ids(header: list[str], rows: list[list[str]]) -> set[str]:
    if "supersedes" not in header:
        return set()
    column = header.index("supersedes")
    found: set[str] = set()
    for row in rows:
        if column < len(row):
            found.update(token for token in re.split(r"[\s,;]+", row[column]) if token)
    return found


def newest_per_metric(header: list[str], rows: list[list[str]], date_col: str) -> set[int]:
    keys = [name for name in ("metric", "timeframe", "filters") if name in header]
    date_at = header.index(date_col)
    best: dict[tuple, tuple[dt.date, int]] = {}
    for index, row in enumerate(rows):
        when = parse_date(row[date_at]) if date_at < len(row) else None
        if when is None:
            continue
        key = tuple(row[header.index(name)] if header.index(name) < len(row) else "" for name in keys)
        if key not in best or when >= best[key][0]:
            best[key] = (when, index)
    return {index for _, index in best.values()}


def cell(header: list[str], row: list[str], name: str) -> str:
    return row[header.index(name)].strip() if name in header and header.index(name) < len(row) else ""


def eligible_rows(rel: str, header: list[str], rows: list[list[str]], cutoff: dt.date) -> list[tuple[dt.date, int]]:
    """(date, row index) of every row that is old enough and finished, oldest first."""
    _, date_col = REGISTERS[rel]
    if date_col not in header:
        return []
    date_at = header.index(date_col)
    old_ids = superseded_ids(header, rows) if rel.endswith("decisions.csv") else set()
    keep_latest = newest_per_metric(header, rows, date_col) if rel.endswith("okr-history.csv") else set()
    found = []
    for index, row in enumerate(rows):
        when = parse_date(row[date_at]) if date_at < len(row) else None
        if when is None or when >= cutoff:
            continue
        if rel.endswith("decisions.csv") and cell(header, row, "id") not in old_ids:
            continue
        if rel.endswith("commitments.csv") and cell(header, row, "status").lower() not in CLOSED_COMMITMENT:
            continue
        if rel.endswith("risks.csv") and cell(header, row, "status").lower() not in CLOSED_RISK:
            continue
        if rel.endswith("todos.csv") and cell(header, row, "status").lower() not in CLOSED_TODO:
            continue
        if rel.endswith("okr-history.csv") and index in keep_latest:
            continue
        found.append((when, index))
    return sorted(found)


def passes_threshold(path: Path, row_count: int, eligible_count: int) -> bool:
    if eligible_count >= AUTO_MIN_ROWS:
        return True
    return eligible_count >= 1 and (row_count >= AUTO_BIG_ROWS or path.stat().st_size >= AUTO_BIG_BYTES)


def snapshot(root: Path, reason: str) -> str:
    files = sorted((root / "registers").glob("*.csv"))
    if not files:
        return ""
    folder = root / "state" / "register-backups" / dt.datetime.now().strftime("%Y%m%dT%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    counts = {}
    for path in files:
        shutil.copy2(path, folder / path.name)
        counts[path.name] = sum(1 for _ in open(path, encoding="utf-8", errors="replace"))
    (folder / "manifest.json").write_text(json.dumps({"reason": reason, "lines": counts}, indent=1), encoding="utf-8")
    return str(folder.relative_to(root))


def half_year(when: dt.date) -> str:
    return f"{when.year}-H{1 if when.month <= 6 else 2}"


def rotate(root: Path, months: int = 6, today: dt.date | None = None, dry_run: bool = False,
           auto: bool = False) -> list[dict]:
    """Move eligible rows. Returns one dict per register that has eligible rows."""
    today = today or dt.date.today()
    cutoff = months_back(today, months)
    results = []
    plans = []
    for rel, (name, _) in REGISTERS.items():
        path = root / rel
        if not path.is_file() or path.is_symlink():
            continue
        header, rows, newline = read_table(path)
        if not header or not rows:
            continue
        found = eligible_rows(rel, header, rows, cutoff)
        if not found:
            continue
        if auto and not passes_threshold(path, len(rows), len(found)):
            results.append({"register": rel, "eligible": len(found), "moved": 0, "files": [],
                            "note": "below the size and age threshold"})
            continue
        limit = int(len(rows) * MAX_SHARE)
        chosen = found[:limit]
        results.append({"register": rel, "eligible": len(found), "moved": len(chosen), "files": [],
                        "note": "" if len(chosen) == len(found) else f"capped at {int(MAX_SHARE * 100)}% of the register; run again for the rest"})
        if chosen:
            plans.append((rel, name, path, header, rows, newline, chosen, results[-1]))
    if dry_run or not plans:
        return results
    snapshot(root, "rotate_registers.py")
    for rel, name, path, header, rows, newline, chosen, summary in plans:
        by_file: dict[str, list[list[str]]] = {}
        for when, index in chosen:
            by_file.setdefault(f"{name}-{half_year(when)}.csv", []).append(rows[index])
        archive_dir = root / "archive" / "registers"
        archive_dir.mkdir(parents=True, exist_ok=True)
        mismatched = [candidate for candidate in by_file if (archive_dir / candidate).exists()
                      and read_table(archive_dir / candidate)[0] != header]
        if mismatched:
            summary["note"] = f"{mismatched[0]} has a different header; this register was not rotated"
            summary["moved"] = 0
            continue
        for file_name, moved in by_file.items():
            target = archive_dir / file_name
            if target.exists():
                _, old_rows, old_newline = read_table(target)
                write_table(target, header, old_rows + moved, old_newline)
            else:
                write_table(target, header, moved, newline)
            summary["files"].append(str((Path("archive") / "registers" / file_name)))
        gone = {index for _, index in chosen}
        write_table(path, header, [row for index, row in enumerate(rows) if index not in gone], newline)
    return results


def write_note(root: Path, results: list[dict], months: int, today: dt.date) -> str:
    moved = [item for item in results if item["moved"]]
    if not moved:
        return ""
    lines = [f"# Register rotation, {today.isoformat()}", "",
             f"Rows older than {months} months and finished moved to archive/registers/. Nothing was deleted.", ""]
    for item in moved:
        files = ", ".join(f"[{name}]({name})" for name in item["files"])
        extra = f" ({item['note']})" if item["note"] else ""
        lines.append(f"- {item['register']}: moved {item['moved']} of {item['eligible']} eligible rows to {files}{extra}")
    lines += ["", "Active registers keep every open or still-referenced row. A register snapshot taken just before the move is in state/register-backups/."]
    out = root / "state" / "rotation" / f"{today.isoformat()}-rotation.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(out.relative_to(root))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=os.environ.get("PM_LIVE_ROOT") or os.getcwd(), help="live workspace (default: the working directory)")
    parser.add_argument("--months", type=int, default=6, help="rows older than this many months are eligible (default 6)")
    parser.add_argument("--today", help="YYYY-MM-DD, for tests")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--auto", action="store_true", help="rotate only a register past the size or age threshold")
    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    results = rotate(root, args.months, today, args.dry_run, args.auto)
    if not results:
        print(f"Nothing to rotate: no finished row is older than {args.months} months.")
        return 0
    verb = "would move" if args.dry_run else "moved"
    for item in results:
        extra = f" ({item['note']})" if item["note"] else ""
        print(f"{item['register']}: {verb} {item['moved']} of {item['eligible']} eligible rows{extra}")
    if not args.dry_run:
        note = write_note(root, results, args.months, today)
        if note:
            print(f"wrote {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
