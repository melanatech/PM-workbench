#!/usr/bin/env python3
"""Visual QA for anything rendered. One hook, run by every editor through the bridge.

Models often call a generated page or prototype done without ever looking at it. Text in a rule does not stop
that, so this hook does:

- PostToolUse Write|Edit|MultiEdit: a rendered file changed (a prototype folder, or an HTML page, board, deck or
  gallery under outputs/, drafts/, roadmap/, prototypes/). Record the time of the edit.
- PostToolUse Read: an image was opened. Record the time, so a screenshot read before the last edit never counts.
- Stop: if rendered output changed this turn, block unless (1) a QA record in state/qa/ is newer than the last edit
  (`qa-prototype.mjs` writes it, with one screenshot per width: 1400, 900 and 390), and (2) every screenshot that
  record lists was opened as an image after the record was written.

Text and markdown edits never trigger it. A job card line `skip-visual: <reason>` lets an edit that cannot change
layout through. After two blocks in a row the stop is allowed, so a QA run that cannot start (no browser) does not
trap the turn; the hook says so and the reply must say the output was not looked at.

State: state/hooks/visual-qa.json. Fails open: any error allows the call.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

MAX_BLOCKS = 2
KEEP_SECONDS = 2 * 24 * 3600
EDIT_TOOLS = {"Write", "Edit", "MultiEdit"}
READ_TOOLS = {"Read", "view_image"}  # view_image is Codex's image reader

MESSAGE = (
    "Rendered output changed. Run `node .claude/skills/prototype-build/qa/qa-prototype.mjs {paths}`, "
    "look at the screenshots at 1400, 900 and 390 pixels, fix overlap, clipping and horizontal scroll, "
    "then say what you saw."
)


def load_module(root: Path):
    path = root / "scripts" / "visual_qa.py"
    if not path.is_file():
        return None
    import importlib.util

    spec = importlib.util.spec_from_file_location("_pmw_visual_qa", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["_pmw_visual_qa"] = module
    spec.loader.exec_module(module)
    return module


def load_state(root: Path, qa) -> dict:
    try:
        data = json.loads((root / qa.STATE_FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(root: Path, qa, state: dict) -> None:
    now = time.time()
    sessions = state.get("sessions") or {}
    state["sessions"] = {key: val for key, val in sessions.items() if now - float(val.get("touched", now)) < KEEP_SECONDS}
    path = root / qa.STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def session_entry(state: dict, session_id: str) -> dict:
    entry = state.setdefault("sessions", {}).setdefault(session_id, {"edits": {}, "reads": {}, "blocks": 0})
    entry["touched"] = time.time()
    return entry


def tool_path(tool_input: dict) -> str:
    for key in ("file_path", "path", "filePath", "image_path"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def on_edit(root: Path, qa, data: dict) -> None:
    rel = qa.relative(root, tool_path(data.get("tool_input") or {}))
    target = qa.target_for(rel) if rel else None
    if not target:
        return
    state = load_state(root, qa)
    entry = session_entry(state, data.get("session_id") or "claude")
    entry["edits"][rel] = time.time()
    save_state(root, qa, state)


def on_read(root: Path, qa, data: dict) -> None:
    raw = tool_path(data.get("tool_input") or {})
    rel = qa.relative(root, raw) if raw else None
    if not rel or Path(rel).suffix.lower() not in qa.IMAGE_SUFFIXES:
        return
    state = load_state(root, qa)
    entry = session_entry(state, data.get("session_id") or "claude")
    entry["reads"][rel] = time.time()
    save_state(root, qa, state)


def problems_for(root: Path, qa, entry: dict) -> list[tuple[str, str]]:
    """(target, what is missing) for each edited target that is not verified."""
    last_edit: dict[str, float] = {}
    for rel, stamp in (entry.get("edits") or {}).items():
        target = qa.target_for(rel)
        if target:
            last_edit[target] = max(last_edit.get(target, 0.0), float(stamp))
    found: list[tuple[str, str]] = []
    reads = entry.get("reads") or {}
    for target, edited_at in sorted(last_edit.items()):
        fresh = [rec for rec in qa.records_for(root, target) if float(rec["finished_at"]) >= edited_at]
        if not fresh:
            found.append((target, "no QA run since the last edit"))
            continue
        record = fresh[0]
        if str(record.get("verdict", "")).upper().startswith("FAIL"):
            found.append((target, f"the latest QA run failed ({record.get('_file')}); fix what it lists, then run it again"))
            continue
        shots = qa.layout_screenshots(record)
        if not shots:
            found.append((target, f"the QA record {record.get('_file')} lists no screenshots"))
            continue
        unread = [shot for shot in shots if float(reads.get(shot, 0.0)) < float(record["finished_at"])]
        if unread:
            found.append((target, "screenshots not opened since the QA run: " + ", ".join(unread)))
    return found


def on_stop(root: Path, qa, data: dict) -> None:
    session_id = data.get("session_id") or "claude"
    state = load_state(root, qa)
    entry = (state.get("sessions") or {}).get(session_id)
    if not entry or not entry.get("edits"):
        return
    if qa.skip_reason(root):
        entry["edits"], entry["blocks"] = {}, 0
        save_state(root, qa, state)
        return
    problems = problems_for(root, qa, entry)
    if not problems:
        entry["edits"], entry["reads"], entry["blocks"] = {}, {}, 0
        save_state(root, qa, state)
        return
    if int(entry.get("blocks", 0)) >= MAX_BLOCKS:
        entry["edits"], entry["blocks"] = {}, 0
        save_state(root, qa, state)
        sys.stderr.write(
            "[workbench hook] visual QA was asked for twice and still missing; allowing the stop. "
            "Say in the reply that this output was not looked at.\n"
        )
        return
    entry["blocks"] = int(entry.get("blocks", 0)) + 1
    save_state(root, qa, state)
    paths = " ".join(target for target, _ in problems)
    detail = "\n".join(f"- {target}: {why}" for target, why in problems)
    print(json.dumps({"decision": "block", "reason": MESSAGE.format(paths=paths) + "\n" + detail}))


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    qa = load_module(root)
    if qa is None:
        return
    event = data.get("hook_event_name") or ""
    tool = data.get("tool_name") or ""
    if event == "PostToolUse" and tool in EDIT_TOOLS:
        on_edit(root, qa, data)
    elif event == "PostToolUse" and tool in READ_TOOLS:
        on_read(root, qa, data)
    elif event == "Stop":
        on_stop(root, qa, data)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        sys.stderr.write(f"[workbench hook] check_visual_qa skipped: {exc}\n")
    sys.exit(0)
