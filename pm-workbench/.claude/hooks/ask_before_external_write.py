#!/usr/bin/env python3
"""PreToolUse: ask the PM before any write to Jira, Confluence, or Slack.

The settings profiles allow each MCP server with a wildcard so reads never
prompt. That wildcard also covers creates, edits, comments, transitions, and
sends. A hook's "ask" overrides an allow rule, so writes come back to the PM
whatever the allowlist says. Reads pass untouched. A tool this file cannot
classify on those servers is treated as a write.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _common import payload  # noqa: E402

ATLASSIAN_READS = ("get", "search", "list", "lookup", "fetch", "discover", "executeRead", "atlassianUserInfo")
SLACK_READS = ("search", "get", "list", "fetch", "read", "lookup", "find", "mcp_auth")


def is_write(tool_name: str) -> bool:
    parts = tool_name.split("__")
    if len(parts) < 3 or parts[0] != "mcp":
        return False
    server, tool = parts[1].lower(), parts[-1]
    if "atlassian" in server:
        return not tool.startswith(ATLASSIAN_READS)
    if "slack" in server:
        return not tool.lower().startswith(SLACK_READS)
    return False


def main() -> None:
    data = payload()
    tool = data.get("tool_name") or ""
    if not is_write(tool):
        sys.exit(0)
    reason = (
        f"{tool.split('__')[-1]} writes to a shared system. Nothing is written to Jira, "
        "Confluence, or Slack without the PM's explicit yes for this exact change."
    )
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": reason,
    }}))
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # fail open like the other hooks
        sys.stderr.write(f"[workbench hook] ask_before_external_write: {exc}\n")
        sys.exit(0)
