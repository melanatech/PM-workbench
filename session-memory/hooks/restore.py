#!/usr/bin/env python3
"""SessionStart / preCompact hook.

source=compact (Claude Code) or pending Cursor compaction: wait up to 10 s for the keeper's lock, then
print the preface and this session's active entries, so decisions, constraints and corrections survive
the summary. Superseded and dropped entries are never printed.
hook_event_name=preCompact (Cursor): mark compaction pending so the next prompt or tool call restores
the active entries right after summarization.
source=startup (or new Cursor sessionStart): if a weekly review report is waiting (and not yet offered),
offer it in one line.
"""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common as c  # noqa: E402

PREFACE = c.PREFACE


def restore(payload):
    path = c.register_path(payload)
    with c.locked(path, wait=10):
        active = c.active_entries(c.load_entries(path))
    try:
        if os.path.exists(c.restore_pending_path(payload)):
            os.remove(c.restore_pending_path(payload))
    except OSError:
        pass
    if not active:
        if c.is_cursor(payload):
            print("{}")
        return
    c.log_event(payload, "restore", entries=len(active))
    c.emit_context("SessionStart", PREFACE + "\n\n" + c.render(active), payload=payload)


def offer_review(payload):
    reports = sorted(glob.glob(os.path.join(c.data_home(), "reviews", "*.md")))
    if not reports:
        if c.is_cursor(payload):
            print("{}")
        return
    latest = reports[-1]
    marker = latest + ".offered"
    if os.path.exists(marker):
        if c.is_cursor(payload):
            print("{}")
        return
    open(marker, "w").close()
    c.emit_context("SessionStart", "A session-memory weekly review is waiting at "
                   f"{latest}. Offer it to the user in one line before starting; do nothing else with it unless asked.",
                   payload=payload)


def main():
    payload = c.read_payload()
    if payload is None:
        return 0
    event = payload.get("hook_event_name") or ""
    if event == "preCompact":
        # Wait briefly for any running keeper lock, then mark restore pending for after summarization.
        with c.locked(c.register_path(payload), wait=5):
            c.mark_restore_pending(payload)
        print("{}")
        return 0
    source = payload.get("source")
    if source == "compact" or os.path.exists(c.restore_pending_path(payload)):
        restore(payload)
    elif source == "startup" or event == "sessionStart":
        offer_review(payload)
    elif c.is_cursor(payload):
        print("{}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)
