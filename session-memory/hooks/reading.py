#!/usr/bin/env python3
"""PostToolUse / postToolUse hook: reading budget notice and pending Cursor context/compaction delivery.

Tallies what lands in the main conversation since the last user prompt (about 4 characters per token).
Past 25,000 tokens or 4 distinct sources in one turn it adds one line of context suggesting the rest go to a
reader subagent. In Cursor, it also flushes any pending prompt reminder or post-compaction register restore
on the first tool call. It never blocks.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as c  # noqa: E402

READ_TOOLS = {"Read", "read_file", "Grep", "grep", "Glob", "glob_file_search", "WebFetch", "WebSearch"}
SUBAGENT_KEYS = ("agent_id", "agent_type", "subagent_type", "parent_tool_use_id", "parent_tool_call_id")


def is_partner(payload):
    name, ti = payload.get("tool_name"), payload.get("tool_input") or {}
    if name == "Skill":
        return "partner" in json.dumps(ti).lower()
    raw_path = str(ti.get("file_path") or ti.get("path") or "").replace("\\", "/")
    return name in ("Read", "read_file") and raw_path.endswith("skills/partner/SKILL.md")


def source_of(payload):
    ti = payload.get("tool_input") or {}
    return str(
        ti.get("file_path")
        or ti.get("url")
        or ti.get("query")
        or ti.get("pattern")
        or ti.get("glob_pattern")
        or ti.get("path")
        or ti.get("target_directory")
        or ""
    )


def main():
    payload = c.read_payload()
    if payload is None or any(payload.get(k) for k in SUBAGENT_KEYS):
        if payload and c.is_cursor(payload):
            print("{}")
        return 0

    messages = []
    if c.is_cursor(payload):
        rows = c.transcript_entries(payload.get("transcript_path")) if os.path.exists(c.restore_pending_path(payload)) else None
        restored = c.consume_restore_text(payload, rows=rows)
        if restored:
            messages.append(restored)
        messages.extend(c.pop_pending_context(payload))

    path = os.path.join(c.project_dir(payload), f"{payload['session_id']}.reading.json")
    try:
        state = json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        state = {"tokens": 0, "sources": [], "noticed": False}
    tid = payload.get("tool_use_id") or payload.get("call_id")
    if tid and state.get("last_tid") == tid and not messages:
        if c.is_cursor(payload):
            print("{}")
        return 0
    if tid:
        state["last_tid"] = tid
    if is_partner(payload):
        state["partner"] = True
    tool_name = payload.get("tool_name")
    if tool_name in READ_TOOLS:
        resp_body = payload.get("tool_response") if "tool_response" in payload else payload.get("tool_output")
        state["tokens"] = state.get("tokens", 0) + len(json.dumps(resp_body or "")) // 4
        src = source_of(payload)
        if src and src not in state.setdefault("sources", []):
            state["sources"].append(src)
    over = state.get("tokens", 0) > c.env_int("SESSION_MEMORY_READ_TOKENS", 25000) or \
        len(state.get("sources", [])) > c.env_int("SESSION_MEMORY_READ_SOURCES", 4)
    notify = over and not state.get("noticed") and not state.get("partner")
    if notify:
        state["noticed"] = True
    if over and not state.get("logged"):
        state["logged"] = True
        c.log_event(payload, "reading-over", tokens=state["tokens"], sources=len(state["sources"]),
                    partner=bool(state.get("partner")), noticed=notify)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(state, handle)
    if notify:
        messages.append(
            f"Reading this turn: about {state['tokens'] // 1000}k tokens from {len(state['sources'])} sources. "
            "If this is fact-finding, send the rest to the session-reader subagent (or the project's heavy-read agent) "
            "and work from its cited answer. If it is judgment work that must read in full here, carry on."
        )
    if messages:
        c.emit_context("PostToolUse", "\n\n".join(messages), payload=payload)
    elif c.is_cursor(payload):
        print("{}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
