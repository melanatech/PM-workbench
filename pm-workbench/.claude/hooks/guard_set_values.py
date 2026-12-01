#!/usr/bin/env python3
"""PreToolUse on Atlassian writes: flag a change to a value the PM set.

The usage review's largest friction theme was the assistant changing what the PM had decided: moving an item to
another quarter, reopening a Done item, changing an owner. The PM's decided values live in
reference/context/set-values.json in the live workspace:

    {"values": [{"key": "PROJ-123", "field": "quarter", "value": "Q4", "note": "planning call"},
                {"key": "PROJ-17", "field": "status", "value": "Done"}]}

`field` is matched against the write's field names and text (quarter, status, owner/assignee, target date, due
date, roadmap stage). A write that names the item and touches that field with a different value is blocked with
the value the PM set. The PM approves a change by updating the file, or by putting `change_approved: "<key>
<field>"` in the write's inputs after saying yes in chat.

Fails open. With no file, or an item not in the file, nothing is checked.
"""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, root  # noqa: E402

FIELD_WORDS = {
    "quarter": r"quarter|target quarter|\bq[1-4]\b",
    "status": r"status|transition|done|reopen|to do|in progress",
    "owner": r"owner|assignee|assigned",
    "target date": r"target|due|end date|launch date|project target",
    "roadmap stage": r"roadmap stage|stage",
}


def load_values(base: Path):
    try:
        return json.loads((base / "reference" / "context" / "set-values.json").read_text()).get("values") or []
    except (OSError, ValueError):
        return []


def main():
    data = payload()
    tool = data.get("tool_name") or ""
    if "atlassian" not in tool:
        return
    name = tool.split("__")[-1]
    if not re.search(r"edit|update|transition|write|create|move|destructive", name, re.I):
        return
    values = load_values(Path(root()))
    if not values:
        return
    blob = json.dumps(data.get("tool_input") or {})
    approved = str((data.get("tool_input") or {}).get("change_approved") or
                   ((data.get("tool_input") or {}).get("inputs") or {}).get("change_approved") or "")
    for v in values:
        key, field, value = str(v.get("key", "")), str(v.get("field", "")).lower(), str(v.get("value", ""))
        if not key or key not in blob or f"{key} {field}" in approved:
            continue
        words = FIELD_WORDS.get(field, re.escape(field))
        if not re.search(words, blob, re.I):
            continue
        if value and re.search(rf"\b{re.escape(value)}\b", blob, re.I) and field != "status":
            continue  # the write keeps the value
        block(f"{key}: you set {field} = {value}" + (f" ({v['note']})" if v.get("note") else "") +
              ". This write would change it. Ask the PM first; on a yes, add change_approved: \"" + f"{key} {field}" +
              "\" to the inputs, or update reference/context/set-values.json.")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:
        sys.stderr.write(f"[workbench hook] guard_set_values skipped: {exc}\n")
    sys.exit(0)
