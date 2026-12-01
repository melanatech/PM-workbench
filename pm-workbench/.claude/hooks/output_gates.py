#!/usr/bin/env python3
"""Output gates for Claude Code: the same checks the Cursor hooks run.

Which checks a file gets comes from its output kind (.claude/output-kinds.json).
The gate code is shared with the Cursor hooks (.cursor/hooks/_common.py), so both
editors judge a file the same way and record into the same state/hooks/gate-status.json.

- PostToolUse Write|Edit|MultiEdit: run the file's gates. A failure is shown to
  Claude (exit 2) with what to fix.
- PostToolUse Task|Agent: a draft-reviewer run (the agent type, or a worker told
  to follow agents/draft-reviewer.md) marks the drafts named in its prompt as reviewed.
- Stop: block while a file edited this session fails a gate or still needs its
  draft review. An unchanged failure is sent back once, then the stop is allowed so
  Claude reports it to the PM.

Fails open: if the shared gate code is missing or errors, the tool call is allowed.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

REPEAT_LIMIT = 1
SENT_KEY = "claude_stop_sent"
REVIEW_COUNT_KEY = "claude_review_count"
MAX_REVIEWS_PER_FILE = 2  # per chat; matches guard_runs.py REVIEW_CAP, so the Stop hook stops asking after the second review


def load_gates(root: Path):
    path = root / ".cursor" / "hooks" / "_common.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_pmw_gates", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["_pmw_gates"] = module
    spec.loader.exec_module(module)
    return module


def on_write(gates, root: Path, data: dict) -> None:
    file_path = (data.get("tool_input") or {}).get("file_path") or ""
    if not file_path:
        return
    path = Path(file_path)
    rec = gates.run_gates(root, path, {"conversation_id": data.get("session_id") or "claude"})
    if rec is None or rec.get("ok"):
        return
    detail = "\n".join(gates.failure_lines([{**rec, "fail_reason": "gate failing"}]))
    sys.stderr.write(
        f"Output gate failed for this file. Do not tell the PM it is ready.\n{detail}\n{gates.GATE_FIX_STEPS}"
    )
    sys.exit(2)


def on_task(gates, root: Path, data: dict) -> None:
    tool_input = data.get("tool_input") or {}
    task = {"subagent_type": tool_input.get("subagent_type") or "",
            "task": str(tool_input.get("prompt") or "")}
    if gates.is_draft_review(task):
        session_id = data.get("session_id") or "claude"
        marked = gates.mark_reviewed(root, session_id, task["task"])
        status = gates.load_status(root)
        counts = status.setdefault(REVIEW_COUNT_KEY, {})
        for rel in marked or []:
            k = f"{session_id}|{rel}"
            counts[k] = counts.get(k, 0) + 1
        gates.save_status(root, status)


def on_stop(gates, root: Path, data: dict) -> None:
    session_id = data.get("session_id") or "claude"
    failures = gates.gate_failures_for_session(root, session_id)
    reviews = gates.reviews_pending(root, session_id)
    status = gates.load_status(root)
    sent = status.setdefault(SENT_KEY, {})

    def key(kind: str, path: str, detail: str) -> str:
        return f"{session_id}|{kind}|{path}|{hashlib.sha1(detail.encode()).hexdigest()[:12]}"

    failures = [f for f in failures
                if sent.get(key("gate", f.get("path", ""), "; ".join(f.get("messages") or [])), 0) < REPEAT_LIMIT]
    counts = status.get(REVIEW_COUNT_KEY) or {}
    reviews = [(p, d) for p, d in reviews
               if sent.get(key("review", p, d), 0) < REPEAT_LIMIT
               and counts.get(f"{session_id}|{p}", 0) < MAX_REVIEWS_PER_FILE]
    if not failures and not reviews:
        return
    parts = []
    if failures:
        parts.append("Output gate failing. Do not tell the PM it is ready.\n"
                     + "\n".join(gates.failure_lines(failures)) + "\n" + gates.GATE_FIX_STEPS)
    if reviews:
        parts.append(gates.review_instructions([p for p, _ in reviews]))
    for f in failures:
        k = key("gate", f.get("path", ""), "; ".join(f.get("messages") or []))
        sent[k] = sent.get(k, 0) + 1
    for p, d in reviews:
        k = key("review", p, d)
        sent[k] = sent.get(k, 0) + 1
    gates.save_status(root, status)
    print(json.dumps({"decision": "block", "reason": "\n".join(parts).strip()}))
    sys.exit(0)


def main() -> None:
    try:
        data = json.load(sys.stdin)
    except Exception:
        data = {}
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    gates = load_gates(root)
    if gates is None:
        sys.exit(0)
    event = data.get("hook_event_name") or ""
    tool = data.get("tool_name") or ""
    if event == "PostToolUse" and tool in {"Write", "Edit", "MultiEdit"}:
        on_write(gates, root, data)
    elif event == "PostToolUse" and tool in {"Task", "Agent"}:
        on_task(gates, root, data)
    elif event == "Stop":
        on_stop(gates, root, data)
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        sys.stderr.write(f"[workbench hook] output_gates skipped: {exc}\n")
        sys.exit(0)
