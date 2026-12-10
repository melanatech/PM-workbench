#!/usr/bin/env python3
"""PostToolUse (Write|Edit|MultiEdit): an edit to a kit file needs a row in the change ledger.

Kit files: `.claude/hooks/`, `.claude/workflows/`, `scripts/`, `CLAUDE.md`, `AGENTS.md`. The ledger is
`state/kit-changes.csv` (date, id, summary, class, signal, baseline_value, commit). It records the class of
problem each change targets and the signal that would show it moved, so the monthly readout
(`scripts/kit_change_impact.py`) can line changes up against the complaint rate.

The first kit edit of a session starts a reminder. It repeats on every fifth later edit and stops when the
ledger is written; edits in the 30 minutes after a ledger write count as part of that row. A write to the
ledger itself clears the reminder the same way.
Fails open: any error in this hook lets the edit through.
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, root, warn

KIT = Path(__file__).resolve().parents[2]
KIT_PREFIXES = (".claude/hooks/", ".claude/workflows/", "scripts/")
KIT_FILES = ("CLAUDE.md", "AGENTS.md")
LEDGER = "state/kit-changes.csv"
PENDING = "state/hooks/kit-change-pending.json"
REPEAT_EVERY = 5
COVER_SECONDS = 30 * 60  # edits within this long of a ledger write belong to the row just written

MESSAGE = (
    "Kit file edited: {files}. Add a row to state/kit-changes.csv in this same turn. Run\n"
    "  python3 scripts/kit_change_impact.py add --summary \"<what changed>\" --class \"<the class of problem it targets>\" "
    "--signal <complaints | complaints:<class id> | another named signal | \"judgment only\"> --baseline \"<the signal's value today>\" "
    "--commit <sha or blank>\n"
    "Name the problem class, not the one example. Pick a signal you could read next month (complaint class, re-ask rate, "
    "tokens per turn, hook-block rate, scheduled-job failure rate), or say judgment only. A change that claims nothing "
    "measurable is still recorded."
)


def relative(path: Path, base: Path):
    for candidate in (path, path.resolve()):
        try:
            return candidate.relative_to(base.resolve()).as_posix()
        except ValueError:
            continue
    return None


def kit_relative(path: Path, workspace: Path):
    """Workspace-relative path when the file is a kit file, else None. A symlinked kit folder resolves into the kit repo."""
    for base in (workspace, KIT):
        rel = relative(path, base)
        if rel and (rel in KIT_FILES or rel.startswith(KIT_PREFIXES)) and "__pycache__" not in rel:
            return rel
    return None


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main() -> None:
    data = payload()
    tool_input = data.get("tool_input") or {}
    file_path = tool_input.get("file_path") or tool_input.get("path") or ""
    if not file_path:
        return
    workspace = Path(root())
    edited = Path(file_path)
    session = str(data.get("session_id") or "session")
    pending_path = workspace / PENDING
    pending = load(pending_path)
    ledger = workspace / LEDGER

    def save() -> None:
        pending_path.parent.mkdir(parents=True, exist_ok=True)
        pending_path.write_text(json.dumps(pending), encoding="utf-8")

    if relative(edited, workspace) == LEDGER:
        pending[session] = {"covered_until": time.time() + COVER_SECONDS}
        save()
        return

    rel = kit_relative(edited, workspace)
    if not rel:
        return

    entry = pending.get(session) or {}
    ledger_time = ledger.stat().st_mtime if ledger.is_file() else 0
    if entry.get("since") and ledger_time >= entry["since"]:
        entry = {"covered_until": ledger_time + COVER_SECONDS}  # a row was written for the edits so far
    if time.time() < entry.get("covered_until", 0):
        pending[session] = entry
        save()
        return
    if not entry.get("since"):
        entry = {"since": time.time(), "edits": 0, "files": []}
    entry["edits"] += 1
    if rel not in entry["files"]:
        entry["files"].append(rel)
    pending[session] = entry
    save()
    if entry["edits"] == 1 or entry["edits"] % REPEAT_EVERY == 0:
        shown = ", ".join(entry["files"][-4:])
        block(MESSAGE.format(files=shown))


try:
    main()
except SystemExit:
    raise
except Exception as exc:  # fail open
    warn(f"remind_kit_change: {exc}")
