#!/usr/bin/env python3
"""Fail when a default rule has no row in the "Make it yours" index, or a row points nowhere.

`reference/context/rules-index.csv` (columns: rule, file, section, how_to_change) lists
every default rule a new user can change, and where. GETTING-STARTED builds its
"Make it yours" table from it. This check keeps the two in step:

  1. every rule in DEFAULT_RULES has a row,
  2. each row's file exists (or its `.example` twin, for local files such as
     `workflow-notes.md`) and, when a section is named, has that heading,
  3. each default rule's text is still in the file that carries it, so a rule
     cannot be deleted while its row stays.

Usage:
  python3 scripts/check_rules_index.py            # from the kit or a live workspace
  python3 scripts/check_rules_index.py --root DIR
Exit 0 when clean, 1 on any problem.
"""
from __future__ import annotations

import argparse
import csv
import re
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
INDEX = Path("reference/context/rules-index.csv")
COLUMNS = ["rule", "file", "section", "how_to_change"]

# rule name -> (file that carries the default, text that must still be in it)
DEFAULT_RULES: dict[str, tuple[str, list[str]]] = {
    "Jira link rules": (".claude/workflows/jira-reconcile.md", ['Never use "blocks"', "neutral link type"]),
    "Code questions": (".claude/workflows/code-dive.md", ["Code index first", "may lag"]),
    "Write gate": (".claude/workflows/_operator-rules.md", ["Write gate is the edit constraint", "allowed edits"]),
    "Protected-file handling": (".claude/workflows/process-inbox.md", ["open_protected_office.py", "exit **4**", "exit **3**"]),
    "Usage-review suggestions": (".claude/workflows/workbench-health.md", ["length limit per kind of output", "shorter chats"]),
    "Search keywords": (".claude/workflows/source-scout.md", ["reference/context/search-keywords.md"]),
    "Roadmap grouping fields": (".claude/workflows/roadmap-update.md", ["Grouping fields", "theme and team"]),
    "Status-update format": (".claude/workflows/weekly-update.md", ["reference/templates/status-update-template.md"]),
    "Doing what is asked": (
        "AGENTS.md",
        ["Do what was asked in its entirety", "Never skip a hook", "job card", "A PRD follows", "A stale draft is not a source"],
    ),
}


def _resolve(root: Path, rel: str) -> Path | None:
    path = root / rel
    if path.is_file():
        return path
    for base in (root, KIT):
        twin = base / re.sub(r"(\.[^./]+)$", r".example\1", rel)
        if twin.is_file():
            return twin
        if (base / rel).is_file():
            return base / rel
    return None


def _has_heading(path: Path, section: str) -> bool:
    wanted = section.strip().lower()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = re.match(r"^#{1,6}\s+(.*?)\s*$", line)
        if match and match.group(1).strip().lower().startswith(wanted):
            return True
    return False


def check(root: Path) -> list[str]:
    problems: list[str] = []
    index = root / INDEX
    if not index.is_file():
        index = KIT / INDEX
    if not index.is_file():
        return [f"{INDEX} is missing"]
    with index.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if list(reader.fieldnames or []) != COLUMNS:
            return [f"{INDEX} columns must be {','.join(COLUMNS)}"]
        rows = list(reader)
    names = {row["rule"].strip() for row in rows}
    for rule in DEFAULT_RULES:
        if rule not in names:
            problems.append(f"default rule has no row in {INDEX}: {rule}")
    for row in rows:
        rule, rel, section = row["rule"].strip(), row["file"].strip(), row["section"].strip()
        if not row["how_to_change"].strip():
            problems.append(f"{rule}: how_to_change is empty")
        target = _resolve(root, rel)
        if target is None:
            problems.append(f"{rule}: file not found: {rel}")
        elif section and not _has_heading(target, section):
            problems.append(f"{rule}: no heading '{section}' in {rel}")
    for rule, (rel, snippets) in DEFAULT_RULES.items():
        carrier = _resolve(root, rel)
        if carrier is None:
            problems.append(f"{rule}: default rule file not found: {rel}")
            continue
        text = carrier.read_text(encoding="utf-8", errors="replace")
        for snippet in snippets:
            if snippet not in text:
                problems.append(f"{rule}: {rel} no longer says {snippet!r}")
    return problems


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=KIT)
    args = parser.parse_args(argv)
    problems = check(args.root.resolve())
    if problems:
        print("The rules index is out of step:")
        for problem in problems:
            print("  " + problem)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
