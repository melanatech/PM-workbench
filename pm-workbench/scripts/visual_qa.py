#!/usr/bin/env python3
"""Shared rules for visual QA of anything rendered (package B).

Used by `.claude/hooks/check_visual_qa.py` (the hook every editor runs through the bridge) and by
`scripts/prototype_checkpoint.py` (the plain-terminal gate). One place decides:

- which edited files are rendered output (a prototype folder, an HTML page, board, deck or gallery);
- where QA records live: `state/qa/<name>-<timestamp>.json`, written by
  `.claude/skills/prototype-build/qa/qa-prototype.mjs`;
- when a job card says layout cannot change (`skip-visual: <reason>`).

Text and markdown edits are never rendered output, so they never trigger it.

    python3 scripts/visual_qa.py classify <path>...
    python3 scripts/visual_qa.py latest <path>
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

WIDTHS = (1400, 900, 390)
QA_DIR = "state/qa"
STATE_FILE = "state/hooks/visual-qa.json"

# Folders whose HTML is rendered output. Prototype folders also count their code.
HTML_ROOTS = ("outputs/", "drafts/", "roadmap/", "prototypes/")
HTML_SUFFIXES = {".html", ".htm"}
PROTOTYPE_CODE_SUFFIXES = HTML_SUFFIXES | {".css", ".scss", ".js", ".jsx", ".mjs", ".ts", ".tsx", ".vue", ".svelte", ".svg"}
SKIP_PARTS = {"node_modules", ".git", "qa-screenshots", "qa", "dist", "build", ".next", ".expo", "coverage"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}

_SKIP_LINE = re.compile(r"^\s*-{0,2}skip[-_]visual\s*:\s*(.+?)\s*$", re.I | re.M)
_NO_REASON = {"", "none", "no", "n/a", "pending", "false", "off"}


def relative(root: Path, path: str | Path) -> str | None:
    """Workspace-relative path with forward slashes, or None when the path is outside the workspace."""
    try:
        resolved = Path(path)
        if not resolved.is_absolute():
            resolved = Path(root) / resolved
        resolved = Path(os.path.realpath(resolved))
        return resolved.relative_to(Path(os.path.realpath(root))).as_posix()
    except (ValueError, OSError):
        return None


def target_for(rel: str) -> str | None:
    """The thing QA is run on for an edited file: its prototype folder, the HTML file itself, or None
    when the file is not rendered output."""
    rel = rel.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel[2:]
    parts = rel.split("/")
    if not rel.startswith(HTML_ROOTS) or SKIP_PARTS.intersection(parts[:-1]):
        return None
    suffix = Path(rel).suffix.lower()
    if rel.startswith("prototypes/"):
        if len(parts) < 3 or parts[1].startswith("_"):
            return None  # a file loose in prototypes/, or a shared library folder that cannot be rendered alone
        return "/".join(parts[:2]) if suffix in PROTOTYPE_CODE_SUFFIXES else None
    return rel if suffix in HTML_SUFFIXES else None


def covers(record_target: str, target: str) -> bool:
    """A QA record for a folder covers every file in it; a record for a file covers that file."""
    record_target = record_target.rstrip("/")
    return target == record_target or target.startswith(record_target + "/")


def skip_reason(root: Path) -> str:
    """The reason in a job card's `skip-visual:` line, or ''. A bare or 'none' value does not count."""
    cards = [Path(root) / "state" / "job-card.md"]
    folder = Path(root) / "state" / "job-cards"
    if folder.is_dir():
        cards += sorted(folder.glob("*.md"))
    for card in cards:
        try:
            text = card.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _SKIP_LINE.finditer(text):
            reason = match.group(1).strip()
            if reason.lower() not in _NO_REASON:
                return reason
    return ""


def load_records(root: Path) -> list[dict]:
    """Every QA record, newest first. Unreadable files are skipped."""
    folder = Path(root) / QA_DIR
    records: list[dict] = []
    if not folder.is_dir():
        return records
    for path in folder.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("target") and isinstance(data.get("finished_at"), (int, float)):
            data["_file"] = path.relative_to(root).as_posix()
            records.append(data)
    return sorted(records, key=lambda rec: rec["finished_at"], reverse=True)


def records_for(root: Path, target: str) -> list[dict]:
    return [rec for rec in load_records(root) if covers(str(rec["target"]), target)]


def layout_screenshots(record: dict) -> list[str]:
    """Workspace-relative paths of the one screenshot per width the record lists."""
    return [str(item.get("path")) for item in record.get("viewports") or [] if item.get("path")]


def newest_source_mtime(folder: Path) -> float:
    """Latest modification time of a prototype's own files, ignoring QA output and build folders."""
    newest = 0.0
    for current, dirs, files in os.walk(folder):
        dirs[:] = [name for name in dirs if name not in SKIP_PARTS]
        for name in files:
            if name in {"qa-report.md", ".DS_Store"}:
                continue
            try:
                newest = max(newest, os.path.getmtime(os.path.join(current, name)))
            except OSError:
                continue
    return newest


def newest_screenshot_mtime(root: Path, folder: Path) -> float:
    """Latest time a screenshot of this prototype was taken: its qa-screenshots/ folder or any QA record."""
    newest = 0.0
    shots = folder / "qa-screenshots"
    if shots.is_dir():
        for path in shots.iterdir():
            if path.suffix.lower() in IMAGE_SUFFIXES:
                newest = max(newest, path.stat().st_mtime)
    rel = relative(root, folder)
    if rel:
        for rec in records_for(root, rel):
            for shot in layout_screenshots(rec):
                path = Path(root) / shot
                if path.is_file():
                    newest = max(newest, path.stat().st_mtime)
    return newest


def workspace_root(start: Path) -> Path:
    """Nearest folder at or above `start` that holds .claude/settings.json; else the working folder."""
    current = Path(os.path.realpath(start))
    for parent in (current, *current.parents):
        if (parent / ".claude" / "settings.json").is_file():
            return parent
    return Path(os.getcwd())


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] not in {"classify", "latest"}:
        print(__doc__)
        return 2
    root = workspace_root(Path(argv[2]).resolve().parent if Path(argv[2]).exists() else Path.cwd())
    for item in argv[2:]:
        rel = relative(root, item) or item
        if argv[1] == "classify":
            print(f"{rel}\t{target_for(rel) or '-'}")
        else:
            found = records_for(root, target_for(rel) or rel)
            print(f"{rel}\t{found[0]['_file'] if found else '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
