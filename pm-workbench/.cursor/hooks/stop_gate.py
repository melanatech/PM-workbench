#!/usr/bin/env python3
"""stop: queue what the agent must act on; never speak in the chat.

A stop hook's `followup_message` is submitted as the next user message, so a finding meant for the agent
appeared in the PM's chat as if the PM had typed it. This hook queues the finding instead (a failing or changed
output, a worker's failing file or unsourced claim, a flagged earlier reply, a draft that still needs its review).
`post_tool_notes.py` (postToolUse) hands the queue to the agent as hidden context at its next tool call.

The same checks run as before. What changed is the channel: the PM sees nothing, and a failure no longer makes
the turn loop. Fails open: any error answers {} and exits 0.
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    add_note,
    emit,
    failure_lines,
    gate_failures_for_session,
    review_instructions,
    load_status,
    log_decision,
    log_payload_keys,
    pop_relay_failures,
    project_root,
    read_stdin_json,
    reviews_pending,
    reviewed_in_session,
    save_status,
)
from writing_gate import writing_followup  # noqa: E402

# The same failure on the same file is queued once per chat, across turns, even when
# unrelated lines changed. It comes back only when the failure itself changes.
SENT_KEY = "followups_sent"
REPEAT_LIMIT = 1

RELAY_STEP = (
    "4) Claims in a reply or a worker result, not in a document: for every absence claim (no ticket, no PRD, "
    "empty, stale, needs a PRD) and every named person or assignee, check the source yourself "
    "(Jira fetch/JQL, Confluence page + version, or file:line; for absence, the artifact's own "
    "links and Sources section). If it does not hold, correct or remove the sentence. If it "
    "holds, cite the source in the sentence. Do not add a claim table to a file or a reply. "
    "A worker's word is not a source.\n"
)

GATE_STEPS = (
    "Shared-artifact gate failed. Do NOT tell the PM it is ready. "
    "Run the checks, fix the artifact, then continue:\n"
    "1) HTML design: `python3 scripts/check_design_preserved.py <path> --git HEAD` "
    "when git has the file; otherwise "
    "`--before state/hooks/design-baselines/<same-rel-path>`. "
    "design=skipped is a FAIL. Do not redesign unless the PM asked. "
    "Only if the PM explicitly accepts a redesign: "
    "`python3 scripts/accept_design_baseline.py <path>`.\n"
    "2) Numbers: `python3 scripts/check_number_consistency.py --ledger "
    "<artifact-stem>-number-ledger.md <artifact>` "
    "(ledger sits beside the artifact unless declared in "
    "`scripts/gates/shared-artifacts.json`)\n"
    "3) Voice and readability are judged by the `draft-reviewer` subagent "
    "(see Draft review below when listed). Phrase hits from "
    "`scripts/check_voice.py` are hints for it, never failures.\n"
)

KIT_AND_KIND_STEPS = (
    "5) Kit files (`kit:` below): the public kit must stay generic. Say \"the PM\", use a neutral "
    "example, or move the specific content to `reference/context/workflow-notes.md`, "
    "`.claude/CLAUDE.local.md`, or `.claude-live/`. Check: `python3 scripts/check_kit_generic.py <path>`.\n"
    "6) `rules:` a standing product rule (`reference/context/product-rules.json`) is broken; fix the line. "
    "`labels:` a reader outside the workspace would not know the label; replace it with plain words. "
    "`result:` the saved file is an error, a setup log, or empty; rerun the query, do not cite it. "
    "`claims:` on a sidecar kind, the source can sit in the number ledger or `.sources.md` instead of the sentence. "
    "A file's checks come from its kind: `python3 scripts/output_kinds.py classify <path>`.\n"
)


def _sent_key(session_id: str | None, failure: dict) -> str:
    detail = "|".join(str(failure.get(k)) for k in ("design", "number", "claims", "voice", "rules", "labels", "result"))
    detail += "|" + "; ".join(failure.get("messages") or [])
    digest = hashlib.sha1(detail.encode("utf-8")).hexdigest()[:12]
    return f"{session_id}|{failure.get('path')}|{digest}"


def pending_followup(root: Path, session_id: str | None) -> tuple[str, dict]:
    """What the agent should be told, and a summary for the log. Marks what it returns as sent."""
    failures = gate_failures_for_session(root, session_id)
    sent = load_status(root).get(SENT_KEY) or {}
    repeats = [f for f in failures if sent.get(_sent_key(session_id, f), 0) >= REPEAT_LIMIT]
    failures = [f for f in failures if f not in repeats]
    relays = pop_relay_failures(root, session_id)
    reviews = [
        (path, digest)
        for path, digest in reviews_pending(root, session_id)
        if not reviewed_in_session(root, session_id, path)
        and not any(key.startswith(f"{session_id}|review|{path}|") for key in sent)
    ]
    writing_text, writing_paths = writing_followup(root, session_id)
    info = {
        "writing_gate": writing_paths,
        "failures": [f.get("path") for f in failures],
        "already_sent": [f.get("path") for f in repeats],
        "relay_failures": len(relays),
        "reviews_requested": [p for p, _ in reviews],
    }
    if not (failures or relays or reviews or writing_text):
        return "", info

    lines = failure_lines(failures)
    for r in relays:
        found = r.get("found") or {}
        quoted = "; ".join(
            f'"{s}"' for s in (found.get("absence", []) + found.get("people", []) + found.get("wrong_pm", []))
        )
        who = f"{r['source']} returned" if r.get("source") else "an earlier reply in this chat stated"
        lines.append(f"- {who} ({r.get('ts')}) {quoted} with {r.get('table')}")
    detail = "\n".join(lines)
    review_step = review_instructions([p for p, _ in reviews])

    if not (failures or relays):
        text = review_step.strip()
    else:
        text = (
            GATE_STEPS + RELAY_STEP + KIT_AND_KIND_STEPS + review_step
            + "Re-edit the artifact only after its checks pass. Failing items:\n" + detail
        )

    if writing_text:
        text = (text + "\n" + writing_text).strip()

    if failures or reviews:
        status = load_status(root)
        counts = status.setdefault(SENT_KEY, {})
        for f in failures:
            key = _sent_key(session_id, f)
            counts[key] = counts.get(key, 0) + 1
        for path, digest in reviews:
            key = f"{session_id}|review|{path}|{digest}"
            counts[key] = counts.get(key, 0) + 1
        save_status(root, status)
    return text, info


def main() -> int:
    payload = read_stdin_json()
    root = project_root(payload)
    log_payload_keys(root, "stop", payload)

    status = payload.get("status") or "completed"
    loop_count = int(payload.get("loop_count") or 0)
    session_id = payload.get("conversation_id") or payload.get("session_id") or None
    base = {"hook": "stop", "loop_count": loop_count, "session_id": session_id}

    # Only completed agent turns, and only with a conversation to leave the note in.
    if status != "completed" or not session_id:
        log_decision(root, {**base, "decision": "allow", "reason": f"status={status}" if status != "completed" else "no conversation id"})
        emit({})
        return 0

    text, info = pending_followup(root, session_id)
    if text:
        add_note(root, session_id, text)
        log_decision(root, {**base, **info, "decision": "queued"})
    else:
        log_decision(root, {**base, **info, "decision": "allow",
                            "reason": "unchanged failures already queued" if info["already_sent"] else "no failing shared artifacts"})
    emit({})
    return 0


if __name__ == "__main__":
    try:
        code = main()
    except Exception as exc:  # fail open: a gate that cannot run must not break the chat
        sys.stderr.write(f"[workbench hook] stop_gate skipped: {exc}\n")
        emit({})
        code = 0
    raise SystemExit(code)
