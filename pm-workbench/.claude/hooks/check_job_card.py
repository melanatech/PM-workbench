#!/usr/bin/env python3
"""Job card gate (restored 2026-12-01). Two events:

- PreToolUse Agent|Task: a dispatch that is the second (or later) subagent in this chat needs a complete, approved
  job card (any one of the cards in state/job-cards/ or the legacy state/job-card.md). Workflow runners and the
  review agents are exempt; single lookups are too.
- PreToolUse Write|Edit: a write to a gated folder (drafts, PRDs, grooming, launches, external, strategy...) needs a
  complete, approved card, and its path must match one of that card's streams. Cards of other jobs, pending or not,
  neither cover nor block it.

A complete card is the job's scope stated before the work: what it will read, what it will change, the values to
keep, assumptions, and the PM's OK. Write it from reference/templates/job-card.md. Fails open.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, rel, root, warn  # noqa: E402

EXEMPT_AGENTS = {"workflow-runner", "draft-reviewer", "final-reviewer", "external-readiness-reviewer", "session-reader",
                 "Explore", "explore", "claude-code-guide", "cursor-guide", "statusline-setup", "todo-worker",
                 "fullstory:session-context", "session-context", "ci-investigator"}
HOW = ("Write your job's card to state/job-cards/<job>.md (other jobs keep their own cards, so do not overwrite "
       "state/job-card.md or another job's card) from reference/templates/job-card.md. Pick its size first (work, plan or small; the template "
       "lists the lines each needs): the job, the audience, the stop rule, the streams you will write, what you read (the PM's uploads first), the values to keep, your assumptions. Show it to the PM "
       "in one short message and put their OK on the approved: line. Then continue.")


def load(workspace: str):
    sys.path.insert(0, os.path.join(workspace, "scripts"))
    import job_card  # noqa: E402
    return job_card, job_card.load_cards(job_card.Path(workspace))


def dispatch_count(workspace: str, session: str) -> int:
    path = Path(workspace) / "state" / "hooks" / "job-card-dispatches.json"
    try:
        counts = json.loads(path.read_text())
    except (OSError, ValueError):
        counts = {}
    counts[session] = counts.get(session, 0) + 1
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(list(counts.items())[-100:])))
    return counts[session]


def main() -> None:
    try:
        incoming = payload()
        tool = incoming.get("tool_name") or ""
        ti = incoming.get("tool_input", {}) or {}
        workspace = root()
        if os.environ.get("PM_SCHEDULED_TASK"):
            sys.exit(0)  # unattended runs cannot get an OK; their workflow bounds them
        job_card, cards = load(workspace)
        if tool in ("Agent", "Task", "Subagent"):
            if (ti.get("subagent_type") or "") in EXEMPT_AGENTS:
                sys.exit(0)
            session = incoming.get("conversation_id") or incoming.get("session_id") or "chat"
            if dispatch_count(workspace, session) < 2:
                sys.exit(0)
            problems = job_card.check_cards(cards)
            if problems:
                block("JOB CARD NEEDED before more subagents.\n" + "\n".join(f"  - {p}" for p in problems) + "\n" + HOW)
            sys.exit(0)
        path = ti.get("file_path") or ti.get("path") or ""
        if not path:
            sys.exit(0)
        relative = rel(path)
        if not job_card.gated(relative):
            sys.exit(0)
        problems = job_card.write_block(relative, cards)
        if problems:
            block(f"JOB CARD BLOCKED in {relative}\n" + "\n".join(f"  - {p}" for p in problems) + "\n" + HOW)
    except SystemExit:
        raise
    except Exception as exc:
        warn(f"check_job_card skipped: {exc}")


if __name__ == "__main__":
    main()
