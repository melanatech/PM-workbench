#!/usr/bin/env python3
"""preToolUse + postToolUse: the writing gate.

Two written rules were skipped because nothing checked them: read the PM's saved rules before writing for a
person, and run the voice check on the draft. This hook checks both from evidence.

  preToolUse   A Write or edit of a human-facing draft is denied until this conversation has read
               reference/context/pm-brain.md and reference/context/settled-facts.md. After DENY_LIMIT denials for one
               file the write is allowed and the gap is queued instead, so a broken read signal cannot trap a chat.
  postToolUse  Records those two reads. After a draft is written without a current voice check, hands the agent
               one reminder (hidden context) naming the command.

`writing_failures` is what stop_gate.py and subagent_claims_gate.py use to queue the same finding at the end of
a turn or a worker. A voice check counts only when scripts/voice_check.py recorded a pass for the file's current
bytes in state/hooks/voice-checks.json; any later edit invalidates it. Fails open on any error.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    emit,
    ensure_state_dir,
    file_hash,
    load_status,
    log_decision,
    needs_draft_review,
    project_root,
    read_stdin_json,
    rel_to_root,
    utc_now,
)

PM_BRAIN = "reference/context/pm-brain.md"
SETTLED_FACTS = "reference/context/settled-facts.md"
STANDING = (PM_BRAIN, SETTLED_FACTS)
VOICE_COMMAND = "python3 scripts/voice_check.py"
DENY_LIMIT = 3

WRITE_TOOLS = {"write", "strreplace", "str_replace", "edit", "multiedit", "editnotebook", "edit_notebook"}
READ_TOOLS = {"read", "readfile", "read_file"}
PATH_KEYS = ("path", "file_path", "target_file", "target_notebook")


def _state_path(root: Path) -> Path:
    return root / "state" / "hooks" / "writing-gate.json"


def _load(root: Path) -> dict[str, Any]:
    try:
        return json.loads(_state_path(root).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save(root: Path, data: dict[str, Any]) -> None:
    ensure_state_dir(root)
    _state_path(root).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def tool_paths(tool_input: Any) -> list[str]:
    if not isinstance(tool_input, dict):
        return []
    return [str(tool_input[k]) for k in PATH_KEYS if tool_input.get(k)]


def _rel(root: Path, raw: str) -> str:
    p = Path(raw)
    return rel_to_root(p if p.is_absolute() else root / p, root)


def record_standing_reads(root: Path, session_id: str, payload: dict[str, Any]) -> list[str]:
    """Note a Read of either standing file (or a shell command that prints one) under the conversation."""
    tool = str(payload.get("tool_name") or "").lower()
    tool_input = payload.get("tool_input")
    seen: list[str] = []
    if tool in READ_TOOLS:
        seen = [r for r in (_rel(root, p) for p in tool_paths(tool_input)) if r in STANDING]
    elif tool in {"shell", "run_terminal_cmd", "bash"} and isinstance(tool_input, dict):
        cmd = str(tool_input.get("command") or "")
        if any(w in cmd.split() for w in ("cat", "head", "tail", "less", "more", "bat")):
            seen = [s for s in STANDING if s in cmd]
    if not seen:
        return []
    data = _load(root)
    reads = data.setdefault("reads", {}).setdefault(session_id, {})
    for rel in seen:
        reads[rel] = utc_now()
    _save(root, data)
    return seen


def standing_missing(root: Path, session_id: str) -> list[str]:
    reads = (_load(root).get("reads") or {}).get(session_id) or {}
    return [s for s in STANDING if s not in reads]


def voice_mark_ok(root: Path, rel: str) -> bool:
    """A recorded pass for the file's current bytes."""
    try:
        marks = json.loads((root / "state" / "hooks" / "voice-checks.json").read_text(encoding="utf-8"))
        mark = marks.get(rel) or {}
        return mark.get("status") == "pass" and mark.get("hash") == file_hash(root / rel)
    except (OSError, json.JSONDecodeError):
        return False


def _human_facing(root: Path, rel: str) -> bool:
    return bool(rel) and not rel.startswith(("state/", ".cursor/", ".claude")) and needs_draft_review(rel, root)


def writing_failures(root: Path, session_id: str | None) -> list[dict[str, Any]]:
    """Human-facing drafts this conversation changed that lack the standing-rules read or a current voice check."""
    if not session_id:
        return []
    arts = ((load_status(root).get("sessions") or {}).get(session_id) or {}).get("artifacts") or {}
    no_read = standing_missing(root, session_id)
    out = []
    for rel in arts:
        if not (root / rel).is_file() or not _human_facing(root, rel):
            continue
        missing = []
        if no_read:
            missing.append("standing")
        if not voice_mark_ok(root, rel):
            missing.append("voice")
        if missing:
            out.append({"path": rel, "missing": missing, "unread": no_read, "hash": file_hash(root / rel)})
    return out


def failure_text(failures: list[dict[str, Any]]) -> str:
    if not failures:
        return ""
    lines = ["Writing gate: a human-facing draft is not done. Do not tell the PM it is ready until each line below is fixed."]
    for f in failures:
        steps = []
        if "standing" in f["missing"]:
            steps.append(
                "read " + " and ".join(f"`{p}`" for p in f["unread"])
                + " in full with the Read tool, then revise the draft against them"
            )
        if "voice" in f["missing"]:
            steps.append(
                f"run `{VOICE_COMMAND} {f['path']}` and fix every finding until it exits 0 "
                "(an edit after the check invalidates it, so run it last)"
            )
        lines.append(f"- `{f['path']}`: " + "; then ".join(steps))
    return "\n".join(lines)


def writing_followup(root: Path, session_id: str | None) -> tuple[str, list[str]]:
    """Text to queue for stop, once per (file, bytes, gap); and the paths it names."""
    failures = writing_failures(root, session_id)
    data = _load(root)
    sent = data.setdefault("sent", {})
    fresh = []
    for f in failures:
        key = f"{session_id}|{f['path']}|{f['hash']}|{','.join(f['missing'])}"
        if key not in sent:
            sent[key] = utc_now()
            fresh.append(f)
    if fresh:
        _save(root, data)
    return failure_text(fresh), [f["path"] for f in fresh]


def _pre(root: Path, payload: dict[str, Any], session_id: str | None) -> dict[str, Any]:
    tool = str(payload.get("tool_name") or "").lower()
    if tool not in WRITE_TOOLS or not session_id:
        return {}
    targets = [r for r in (_rel(root, p) for p in tool_paths(payload.get("tool_input"))) if _human_facing(root, r)]
    if not targets:
        return {}
    missing = standing_missing(root, session_id)
    if not missing:
        return {}
    data = _load(root)
    denied = data.setdefault("denied", {})
    key = f"{session_id}|{targets[0]}"
    denied[key] = int(denied.get(key, 0)) + 1
    base = {"hook": "preToolUse", "gate": "writing", "path": targets[0], "conversation_id": session_id, "missing": missing}
    if denied[key] > DENY_LIMIT:
        _save(root, data)
        log_decision(root, {**base, "decision": "allow", "reason": f"deny limit {DENY_LIMIT} reached"})
        return {}
    _save(root, data)
    log_decision(root, {**base, "decision": "deny", "count": denied[key]})
    names = " and ".join(f"`{m}`" for m in missing)
    return {
        "permission": "deny",
        "user_message": "Blocked a draft write: the saved writing rules were not read first.",
        "agent_message": (
            f"Writing gate: `{targets[0]}` is for a person to read. Before writing it, read {names} in full "
            "with the Read tool, apply their writing guidance, then retry this write. When the draft is written, "
            f"run `{VOICE_COMMAND} {targets[0]}` and fix every finding until it exits 0."
        ),
    }


def _post(root: Path, payload: dict[str, Any], session_id: str | None) -> dict[str, Any]:
    if not session_id:
        return {}
    record_standing_reads(root, session_id, payload)
    tool = str(payload.get("tool_name") or "").lower()
    if tool not in WRITE_TOOLS:
        return {}
    data = _load(root)
    nudged = data.setdefault("nudged", {})
    lines = []
    for p in tool_paths(payload.get("tool_input")):
        rel = _rel(root, p)
        key = f"{session_id}|{rel}"
        if (root / rel).is_file() and _human_facing(root, rel) and key not in nudged and not voice_mark_ok(root, rel):
            nudged[key] = utc_now()
            lines.append(f"`{VOICE_COMMAND} {rel}`")
    if not lines:
        return {}
    _save(root, data)
    return {"additional_context": "Writing gate: this draft needs the voice check before it is done. Run "
            + "; ".join(lines) + " after your last edit and fix every finding until it exits 0."}


def main() -> int:
    payload = read_stdin_json()
    root = project_root(payload)
    session_id = payload.get("conversation_id") or payload.get("session_id") or None
    event = str(payload.get("hook_event_name") or "")
    if event == "postToolUse":
        emit(_post(root, payload, session_id))
    elif event == "preToolUse":
        emit(_pre(root, payload, session_id))
    else:
        emit({})
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # fail open: a gate that cannot run must not break the chat
        sys.stderr.write(f"[workbench hook] writing_gate skipped: {exc}\n")
        emit({})
        code = 0
    raise SystemExit(code)
