#!/usr/bin/env python3
"""Check registers against the newest snapshot and restore one that a script damaged. Standard library only.

guard_runs.py snapshots every register before a Bash command that may write one. This compares each register with
that snapshot: a register that lost its header, or more than half its rows, is restored from the snapshot and the
damaged copy is kept beside it as <name>.damaged-<stamp>.csv. Smaller losses are reported, not restored, because
archiving rows (rotate-registers) shrinks a register on purpose.

  python3 scripts/register_guard.py check            # run after a script; PostToolUse calls it for Bash
  python3 scripts/register_guard.py check --dry-run  # report only
  python3 scripts/register_guard.py list             # snapshots on disk

Exit 0 when all registers are fine or were restored, 1 when a loss was reported but not restored.
"""
from __future__ import annotations

import argparse
import datetime
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SNAPS = ROOT / "state" / "register-backups"


def lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def newest_snapshot(root: Path = ROOT) -> Path | None:
    folder = root / "state" / "register-backups"
    snaps = sorted(p for p in folder.iterdir() if p.is_dir()) if folder.is_dir() else []
    return snaps[-1] if snaps else None


def check(root: Path = ROOT, dry_run: bool = False) -> tuple[list[str], int]:
    snap = newest_snapshot(root)
    if not snap:
        return ["no register snapshot yet"], 0
    notes, unresolved = [], 0
    for saved in sorted(snap.glob("*.csv")):
        live = root / "registers" / saved.name
        before, after = lines(saved), lines(live)
        if not before:
            continue
        header_gone = not after or after[0] != before[0]
        rows_before, rows_after = len(before) - 1, max(len(after) - 1, 0)
        if header_gone or (rows_before >= 4 and rows_after < rows_before / 2):
            why = "header changed or missing" if header_gone else f"rows {rows_before} -> {rows_after}"
            if dry_run:
                notes.append(f"WOULD RESTORE {saved.name}: {why}")
                continue
            if live.exists():
                stamp = datetime.datetime.now().strftime("%Y%m%dT%H%M%S")
                shutil.copy2(live, live.with_name(f"{live.stem}.damaged-{stamp}.csv"))
            shutil.copy2(saved, live)
            notes.append(f"RESTORED {saved.name} from {snap.name}: {why}")
        elif rows_after < rows_before:
            notes.append(f"{saved.name}: rows {rows_before} -> {rows_after} (not restored; check it was meant)")
            unresolved += 1
    return notes, unresolved


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("check", "list"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--root", default=str(ROOT))
    args = ap.parse_args(argv)
    root = Path(args.root)
    if args.cmd == "list":
        folder = root / "state" / "register-backups"
        for p in sorted(folder.iterdir()) if folder.is_dir() else []:
            meta = json.loads((p / "manifest.json").read_text()) if (p / "manifest.json").exists() else {}
            print(p.name, (meta.get("reason") or "")[:100])
        return 0
    notes, unresolved = check(root, args.dry_run)
    for n in notes:
        print(n)
    return 1 if unresolved else 0


if __name__ == "__main__":
    sys.exit(main())
