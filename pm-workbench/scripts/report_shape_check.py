#!/usr/bin/env python3
"""Flag a report that got thinner than the last one. Standard library only.

A report can pass every check and still be wrong in a quiet way: consistent with itself, and shorter than last
time because a source stopped loading. This compares a markdown report with the previous report of the same kind
and flags any section or count that fell by more than 25%.

  Sections   each heading's words and its list items and table rows. A section that was at least 40 words
             (or 4 items) last time and lost more than 25% is flagged; one that disappeared is flagged.
  Counts     a number written as `Label: 47 ...` (bullet or plain line) or as a two-cell table row
             `| Label | 47 |`. A count that was at least 4 last time and fell by more than 25% is flagged.

A flag is a prompt to look at the source, not a verdict: a quiet week can be the reason. Say which in the report.

  python3 scripts/report_shape_check.py outputs/usage/2026-12-11-review.md --previous outputs/usage/2026-12-04-review.md
  python3 scripts/report_shape_check.py state/usage-review/2026-12-11-pack.md --previous state/usage-review/2026-12-04-pack.md --fail

Without --previous it looks in the report's folder for the newest earlier file with the same name after its date
prefix (2026-12-11-review.md against 2026-12-04-review.md).
Exit 0 unless --fail is given and something was flagged. A report with no previous one is not checked.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

THRESHOLD = 0.25
MIN_WORDS = 40
MIN_ITEMS = 4
MIN_COUNT = 4

HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
ITEM_RE = re.compile(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)\S")
TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$")
TABLE_RULE_RE = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")
LABEL_COUNT_RE = re.compile(r"^\s*(?:[-*+]\s+)?(?P<label>[A-Za-z][^:|\n]{2,70}?):\s+(?P<num>\d[\d,]*)(?![\d,]*[\w.:/-])")
TABLE_COUNT_RE = re.compile(r"^\s*\|\s*(?P<label>[A-Za-z][^|]{2,70}?)\s*\|\s*(?P<num>\d[\d,]*)\s*\|")


def normal(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"\*+|`", "", text).lower()).strip()


def parse(text: str) -> tuple[dict[str, dict], dict[str, int]]:
    sections: dict[str, dict] = {}
    counts: dict[str, int] = {}
    current = "(top of the report)"
    sections[current] = {"words": 0, "items": 0}
    fenced = False
    for line in text.splitlines():
        if line.strip().startswith("```"):
            fenced = not fenced
            continue
        if fenced:
            continue
        heading = HEADING_RE.match(line)
        if heading:
            current = normal(heading.group(2)) or current
            sections.setdefault(current, {"words": 0, "items": 0})
            continue
        entry = sections[current]
        if TABLE_RULE_RE.match(line):
            continue
        entry["words"] += len(re.findall(r"[A-Za-z0-9']+", line))
        if ITEM_RE.match(line) or TABLE_ROW_RE.match(line):
            entry["items"] += 1
        for pattern in (TABLE_COUNT_RE, LABEL_COUNT_RE):
            match = pattern.match(line)
            if match:
                counts.setdefault(normal(match.group("label")), int(match.group("num").replace(",", "")))
                break
    if sections["(top of the report)"] == {"words": 0, "items": 0}:
        del sections["(top of the report)"]
    return sections, counts


def fell(before: int, after: int) -> float:
    return (before - after) / before if before else 0.0


def compare(current_text: str, previous_text: str, threshold: float = THRESHOLD) -> list[str]:
    now_sections, now_counts = parse(current_text)
    old_sections, old_counts = parse(previous_text)
    flags = []
    for name, old in old_sections.items():
        new = now_sections.get(name)
        big_enough = old["words"] >= MIN_WORDS or old["items"] >= MIN_ITEMS
        if new is None:
            if big_enough:
                flags.append(f'section "{name}" is missing (last report: {old["words"]} words, {old["items"]} items)')
            continue
        if old["words"] >= MIN_WORDS and fell(old["words"], new["words"]) > threshold:
            flags.append(f'section "{name}": {old["words"]} words -> {new["words"]} ({-100 * fell(old["words"], new["words"]):.0f}%)')
        elif old["items"] >= MIN_ITEMS and fell(old["items"], new["items"]) > threshold:
            flags.append(f'section "{name}": {old["items"]} items -> {new["items"]} ({-100 * fell(old["items"], new["items"]):.0f}%)')
    for label, old in old_counts.items():
        new = now_counts.get(label)
        if new is None or old < MIN_COUNT:
            continue
        if fell(old, new) > threshold:
            flags.append(f'count "{label}": {old} -> {new} ({-100 * fell(old, new):.0f}%)')
    return flags


def find_previous(report: Path) -> Path | None:
    """The newest earlier file in the same folder with the same name after its YYYY-MM-DD- prefix."""
    match = re.match(r"^(\d{4}-\d{2}-\d{2})-(.+)$", report.name)
    if not match:
        return None
    date, rest = match.groups()
    earlier = [path for path in report.parent.glob(f"????-??-??-{rest}")
               if path.name[:10] < date]
    return max(earlier, key=lambda path: path.name) if earlier else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("report", type=Path)
    parser.add_argument("--previous", type=Path, help="the last report of the same kind")
    parser.add_argument("--threshold", type=float, default=THRESHOLD, help="fraction; default 0.25")
    parser.add_argument("--fail", action="store_true", help="exit 1 when something is flagged")
    args = parser.parse_args(argv)
    if not args.report.is_file():
        print(f"ERROR: report not found: {args.report}", file=sys.stderr)
        return 2
    if not args.previous:
        args.previous = find_previous(args.report)
    if not args.previous or not args.previous.is_file():
        print("No previous report to compare with; shape not checked.")
        return 0
    flags = compare(args.report.read_text(encoding="utf-8"), args.previous.read_text(encoding="utf-8"), args.threshold)
    print(f"Shape check of {args.report.name} against {args.previous.name} (flag: fell more than {args.threshold * 100:.0f}%)")
    for flag in flags:
        print(f"  FELL: {flag}")
    if not flags:
        print("  OK: no section or count fell that far.")
        return 0
    print("  Check the source of each before sending: a source that stopped loading looks like this. "
          "If the week was quiet, say so in the report.")
    return 1 if args.fail else 0


if __name__ == "__main__":
    sys.exit(main())
