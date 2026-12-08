#!/usr/bin/env python3
"""afterFileEdit: run the gates the file's output kind calls for
(.claude/output-kinds.json) and record status for the stop hook."""
from __future__ import annotations

import sys
from pathlib import Path

# Allow importing _common from this directory
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    add_sourced_keys,
    emit,
    log_decision,
    project_root,
    read_stdin_json,
    rel_to_root,
    run_gates,
    sourced_table_keys,
)


def main() -> int:
    payload = read_stdin_json()
    root = project_root(payload)
    session_id = payload.get("conversation_id") or payload.get("session_id")

    file_path = payload.get("file_path") or ""
    if not file_path:
        log_decision(root, {"hook": "afterFileEdit", "decision": "skip", "reason": "no file_path"})
        emit({})
        return 0

    path = Path(file_path)
    rel = rel_to_root(path, root)
    rec = run_gates(root, path, payload)
    if rec is None:
        log_decision(
            root,
            {
                "hook": "afterFileEdit",
                "decision": "skip",
                "path": rel,
                "reason": "output kind has no gates, or not an output or kit file",
                "conversation_id": payload.get("conversation_id"),
                "payload_keys": sorted(payload.keys()),
            },
        )
        emit({})
        return 0

    if rec.get("claims") != "n/a":
        try:
            add_sourced_keys(root, session_id, sourced_table_keys(path.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            pass

    log_decision(
        root,
        {
            "hook": "afterFileEdit",
            "decision": "pass" if rec.get("ok") else "fail",
            "path": rel,
            "kind": rec.get("kind"),
            **{k: rec.get(k) for k in ("design", "number", "claims", "kit", "voice", "rules", "labels", "result", "web_search")},
            "ok": rec.get("ok"),
            "messages": rec.get("messages"),
            "conversation_id": payload.get("conversation_id"),
            "payload_keys": sorted(payload.keys()),
        },
    )

    # afterFileEdit has no documented agent-facing output fields; status is for stop.
    emit({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
