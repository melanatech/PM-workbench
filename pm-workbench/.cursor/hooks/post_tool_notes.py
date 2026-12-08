#!/usr/bin/env python3
"""postToolUse: hand the agent what `stop_gate.py` queued, as hidden context, never as a chat message.

The stop hook finds a failing output, a draft that still needs its review, a flagged earlier reply or a worker's
failing file. It cannot say so in the chat: its `followup_message` is submitted as the next user message, so the PM
saw text meant for the agent. It queues the text instead. This hook gives it to the agent once, on the agent's next
tool call, as `additional_context`, which Cursor adds to the model's context and does not display as a message.

Cheap on purpose: it runs on every tool call and does nothing unless a note is waiting. Fails open.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import emit, log_decision, project_root, read_stdin_json, take_notes  # noqa: E402


def main() -> int:
    payload = read_stdin_json()
    root = project_root(payload)
    session_id = payload.get("conversation_id") or payload.get("session_id") or None
    notes = take_notes(root, session_id)
    if not notes:
        emit({})
        return 0
    log_decision(root, {"hook": "postToolUse", "decision": "delivered", "session_id": session_id, "notes": len(notes)})
    emit({"additional_context": "\n\n".join(notes)})
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # fail open
        sys.stderr.write(f"[workbench hook] post_tool_notes skipped: {exc}\n")
        emit({})
        code = 0
    raise SystemExit(code)
