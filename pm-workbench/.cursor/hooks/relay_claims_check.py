#!/usr/bin/env python3
"""afterAgentResponse: record replies that name a person without a source or the wrong PM.

Absence claims ("no PRD") are not checked in replies; subagentStop checks them in
worker results.

afterAgentResponse is observe-only (Cursor returns an empty response), and the
stop hook does not fire on turns started by a subagent-completion notice. So a
flagged reply is recorded under its conversation; the next stop that fires in
that conversation sends the agent back to correct it.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    add_note,
    add_relay_failure,
    add_sourced_keys,
    claims_verdict,
    emit,
    get_sourced_keys,
    log_decision,
    project_root,
    read_stdin_json,
    sourced_table_keys,
)


_LINK_RE = re.compile(r"\[[^\]]*\]\([^)]*\)")
_FENCE_RE = re.compile(r"```.*?```", re.S)
_PATH_RE = re.compile(r"(?<![\w/.])((?:outputs|drafts|learning|reference|state)/[\w./-]+\.(?:md|html|csv|json|pdf))")


def unlinked_outputs(text: str, root: Path) -> list[str]:
    """Existing workspace files a reply names without a markdown link (CLAUDE.md hard line)."""
    body = _LINK_RE.sub(" ", _FENCE_RE.sub(" ", text))
    found: list[str] = []
    for m in _PATH_RE.finditer(body):
        rel = m.group(1)
        if rel not in found and (root / rel).is_file():
            found.append(rel)
    return found


def main() -> int:
    payload = read_stdin_json()
    root = project_root(payload)
    text = payload.get("text") or ""
    session_id = payload.get("conversation_id") or payload.get("session_id") or ""
    bare = unlinked_outputs(text, root)
    if bare and session_id:
        add_note(
            root,
            session_id,
            "Your last reply named output files without a link: " + ", ".join(f"`{b}`" for b in bare[:8])
            + ". Every output file named in a reply is a working markdown link with a path relative to the "
            "workspace root, for example `[name](outputs/folder/file.md)`. Link them in your next reply.",
        )
    verdict = claims_verdict(text, root, mode="reply", sourced_keys=get_sourced_keys(root, session_id))
    add_sourced_keys(root, session_id, sourced_table_keys(text))
    row = {
        "hook": "afterAgentResponse",
        "conversation_id": session_id,
        "generation_id": payload.get("generation_id"),
        "text_chars": len(text),
        "claims_ok": verdict["ok"],
        "payload_keys": sorted(payload.keys()),
    }
    if verdict["ok"]:
        log_decision(root, {**row, "decision": "pass" if verdict["flagged"] else "skip"})
    else:
        add_relay_failure(
            root,
            session_id,
            {
                "generation_id": payload.get("generation_id"),
                "found": verdict["found"],
                "table": verdict["table"],
                "excerpt": text[:400],
            },
        )
        log_decision(
            root,
            {**row, "decision": "record", "claims_found": verdict["found"], "claim_table": verdict["table"]},
        )
    emit({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
