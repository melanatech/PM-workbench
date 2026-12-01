#!/usr/bin/env python3
"""stop: block claiming done when an output fails a gate its kind calls for
(.claude/output-kinds.json), a draft still needs its review, or an earlier reply
relayed unsourced claims."""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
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
    save_status,
)

# Must match hooks.json loop_limit
LOOP_LIMIT = 3
# The same failure on the same file is sent back once per chat, across turns, even
# when unrelated lines changed. It fires again only when the failure itself changes.
SENT_KEY = "followups_sent"
REPEAT_LIMIT = 1


def _sent_key(session_id: str | None, failure: dict) -> str:
    detail = "|".join(str(failure.get(k)) for k in ("design", "number", "claims", "voice", "rules", "labels", "result"))
    detail += "|" + "; ".join(failure.get("messages") or [])
    digest = hashlib.sha1(detail.encode("utf-8")).hexdigest()[:12]
    return f"{session_id}|{failure.get('path')}|{digest}"


def main() -> int:
    payload = read_stdin_json()
    root = project_root(payload)
    log_payload_keys(root, "stop", payload)

    status = payload.get("status") or "completed"
    loop_count = int(payload.get("loop_count") or 0)
    session_id = (
        payload.get("conversation_id")
        or payload.get("session_id")
        or None
    )

    # Only enforce on completed agent turns (not aborted/error)
    if status != "completed":
        log_decision(
            root,
            {
                "hook": "stop",
                "decision": "allow",
                "reason": f"status={status}",
                "loop_count": loop_count,
                "session_id": session_id,
            },
        )
        emit({})
        return 0

    failures = gate_failures_for_session(root, session_id)
    sent = load_status(root).get(SENT_KEY) or {}
    repeats = [f for f in failures if sent.get(_sent_key(session_id, f), 0) >= REPEAT_LIMIT]
    failures = [f for f in failures if f not in repeats]
    relays = pop_relay_failures(root, session_id)
    reviews = [
        (path, digest)
        for path, digest in reviews_pending(root, session_id)
        if sent.get(f"{session_id}|review|{path}|{digest}", 0) < REPEAT_LIMIT
    ]
    if not failures and not relays and not reviews:
        log_decision(
            root,
            {
                "hook": "stop",
                "decision": "allow",
                "reason": "unchanged failures already sent back" if repeats else "no failing shared artifacts",
                "already_sent": [f.get("path") for f in repeats],
                "loop_count": loop_count,
                "session_id": session_id,
            },
        )
        emit({})
        return 0

    lines = failure_lines(failures)
    for r in relays:
        found = r.get("found") or {}
        quoted = "; ".join(
            f'"{s}"' for s in (found.get("absence", []) + found.get("people", []) + found.get("wrong_pm", []))
        )
        who = (
            f"{r['source']} returned" if r.get("source") else "an earlier reply in this chat stated"
        )
        lines.append(f"- {who} ({r.get('ts')}) {quoted} with {r.get('table')}")
    detail = "\n".join(lines)
    relay_step = (
        "4) Claims in a reply or a worker result, not in a document: for every absence claim (no ticket, no PRD, "
        "empty, stale, needs a PRD) and every named person or assignee, check the source yourself "
        "(Jira fetch/JQL, Confluence page + version, or file:line; for absence, the artifact's own "
        "links and Sources section). If it does not hold, correct or remove the sentence. If it "
        "holds, cite the source in the sentence. Do not add a claim table to a file or a reply. "
        "A worker's word is not a source.\n"
    )

    # loop_count = how many follow-ups already fired. With loop_limit=3,
    # Cursor accepts follow-ups while loop_count is 0,1,2. On the last allowed
    # follow-up (loop_count == LOOP_LIMIT - 1) tell the agent to report plainly.
    if loop_count >= LOOP_LIMIT:
        log_decision(
            root,
            {
                "hook": "stop",
                "decision": "allow",
                "reason": "loop_limit reached; no further followup",
                "loop_count": loop_count,
                "session_id": session_id,
                "failures": [f.get("path") for f in failures],
            },
        )
        emit({})
        return 0

    last_loop = loop_count >= (LOOP_LIMIT - 1)

    review_step = review_instructions([p for p, _ in reviews])

    if not (failures or relays):
        followup = review_step.strip()
    elif last_loop:
        followup = (
            "GATE STILL FAILING after repeated fix attempts. "
            "Do NOT tell the PM the artifact is ready. "
            "Report the failing check(s) to the PM plainly, with paths and messages:\n"
            f"{detail}"
        )
    else:
        followup = (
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
            "`.cursor/hooks/shared-artifacts.json`)\n"
            "3) Voice and readability are judged by the `draft-reviewer` subagent "
            "(see Draft review below when listed). Phrase hits from "
            "`scripts/check_voice.py` are hints for it, never failures.\n"
            f"{relay_step}"
            "5) Kit files (`kit:` below): the public kit must stay generic. Say \"the PM\", use a neutral "
            "example, or move the specific content to `reference/context/workflow-notes.md`, "
            "`.claude/CLAUDE.local.md`, or `.claude-live/`. Check: `python3 scripts/check_kit_generic.py <path>`.\n"
            "6) `rules:` a standing product rule (`reference/context/product-rules.json`) is broken; fix the line. "
            "`labels:` a reader outside the workspace would not know the label; replace it with plain words. "
            "`result:` the saved file is an error, a setup log, or empty; rerun the query, do not cite it. "
            "`claims:` on a sidecar kind, the source can sit in the number ledger or `.sources.md` instead of the sentence. "
            "A file's checks come from its kind: `python3 scripts/output_kinds.py classify <path>`.\n"
            f"{review_step}"
            "Re-edit the artifact only after its checks pass. Failing items:\n"
            f"{detail}"
        )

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
    log_decision(
        root,
        {
            "hook": "stop",
            "decision": "followup",
            "loop_count": loop_count,
            "last_loop": last_loop,
            "session_id": session_id,
            "failures": [f.get("path") for f in failures],
            "already_sent": [f.get("path") for f in repeats],
            "relay_failures": len(relays),
            "reviews_requested": [p for p, _ in reviews],
        },
    )
    emit({"followup_message": followup})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
