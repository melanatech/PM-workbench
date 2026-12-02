#!/usr/bin/env python3
"""PreToolUse guards for the failures the 2026-12-01 usage review found. One script, four checks:

1. Bash that may write a register gets a snapshot first. Any Bash command that names `registers/` and is not a
   plain read is preceded by a copy of every register into state/register-backups/<stamp>/. After the command,
   `scripts/register_guard.py check` (PostToolUse) compares row counts and restores a register that lost more
   than half its rows or its header. The Write|Edit hook (validate_register_write.py) never saw script writes.
2. Draft reviews are capped per file per chat. The Stop hook already stopped asking after three; this stops the
   chat itself from dispatching a fourth. The cap is the PM's: two review passes on one draft, then report the
   remaining notes instead of reviewing again. A new file, or a PM-granted `review_cap` in
   state/model-exceptions.json, resets it.
3. A Haiku subagent given a very large prompt is blocked with a message to use Sonnet or a digest. A Haiku runner
   failed with "Prompt is too long" on the daily brief.
4. Writes to Jira or Confluence that change many items at once must name a dry-run file. A batch edit of more than
   one issue, or a page update, needs `dry_run: <path>` naming a saved preview of the change; the
   ask_before_external_write hook still asks the PM for every write.

Every block says what to do instead. Fails open on its own errors.
"""
import datetime
import glob
import json
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, root  # noqa: E402

REVIEW_CAP = 2
HAIKU_PROMPT_CHARS = 120_000  # about 30k tokens of prompt before the runner reads anything
READ_ONLY = re.compile(r"^\s*(cat|head|tail|wc|grep|rg|ls|less|sort|uniq|cut|diff|stat|file)\b")
WRITE_HINT = re.compile(r"(>|\btee\b|\bmv\b|\bcp\b|\brm\b|\bsed\s+-i|\btruncate\b|\bpython|\.py\b|\bnode\b|\bperl\b|\bawk\b)")


def stamp():
    return datetime.datetime.now().strftime("%Y%m%dT%H%M%S")


def snapshot_registers(base: Path, reason: str) -> str:
    regs = sorted(glob.glob(str(base / "registers" / "*.csv")))
    if not regs:
        return ""
    folder = base / "state" / "register-backups" / stamp()
    folder.mkdir(parents=True, exist_ok=True)
    counts = {}
    for path in regs:
        shutil.copy2(path, folder / os.path.basename(path))
        with open(path, encoding="utf-8", errors="replace") as fh:
            counts[os.path.basename(path)] = sum(1 for _ in fh)
    (folder / "manifest.json").write_text(json.dumps({"reason": reason[:300], "lines": counts}, indent=1))
    keep = sorted((base / "state" / "register-backups").iterdir())[:-30]  # keep the 30 newest snapshots
    for old in keep:
        shutil.rmtree(old, ignore_errors=True)
    return str(folder.relative_to(base))


def bash_guard(base: Path, command: str) -> None:
    if "registers/" not in command:
        return
    if READ_ONLY.match(command) and not WRITE_HINT.search(command):
        return
    snapshot_registers(base, command)


def review_counts(base: Path) -> dict:
    try:
        return json.loads((base / "state" / "hooks" / "review-dispatch.json").read_text())
    except (OSError, ValueError):
        return {}


def exception(base: Path, key: str):
    try:
        data = json.loads((base / "state" / "model-exceptions.json").read_text())
        until = data.get(key)
        if until and datetime.datetime.fromisoformat(str(until).replace("Z", "+00:00")).timestamp() > datetime.datetime.now().timestamp():
            return data
    except (OSError, ValueError, TypeError):
        pass
    return None


def agent_guard(base: Path, data: dict) -> None:
    tool_input = data.get("tool_input") or {}
    prompt = str(tool_input.get("prompt") or "")
    kind = tool_input.get("subagent_type") or ""
    model = str(tool_input.get("model") or "").lower()
    if "haiku" in model and len(prompt) > HAIKU_PROMPT_CHARS:
        block(f"This prompt is {len(prompt):,} characters for a Haiku subagent; Haiku runners have failed with "
              "'Prompt is too long' on prompts this size. Send the agent a digest (scripts/file_digest.py) and the "
              "line ranges it needs, or dispatch it on sonnet.")
    if kind != "draft-reviewer" and "agents/draft-reviewer.md" not in prompt:
        return
    session = data.get("session_id") or "chat"
    # Only the draft under review counts: the first path in the prompt ("Review this draft: <path>"). Files the
    # prompt names as sources to check against are not being reviewed.
    named = re.findall(r"(?:drafts|outputs)/[\w./ -]+?\.(?:md|html)", prompt)
    named = [d for d in named if "-number-ledger" not in d and ".sources." not in d]
    drafts = named[:1]
    if not drafts:
        return
    counts = review_counts(base)
    over = [d for d in drafts if counts.get(f"{session}|{d}", 0) >= REVIEW_CAP]
    if over and not exception(base, "review_cap_until"):
        block(f"Review cap reached: {', '.join(over)} has had {REVIEW_CAP} draft reviews in this chat. Do not review it "
              "again. Fix only the blocking findings you already have, then tell the PM which notes remain. The PM can "
              "lift the cap for a while with review_cap_until in state/model-exceptions.json.")
    for d in drafts:
        counts[f"{session}|{d}"] = counts.get(f"{session}|{d}", 0) + 1
    path = base / "state" / "hooks" / "review-dispatch.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(counts))


def atlassian_guard(data: dict) -> None:
    tool = data.get("tool_name") or ""
    if "atlassian" not in tool:
        return
    name = tool.split("__")[-1]
    tool_input = data.get("tool_input") or {}
    inputs = tool_input.get("inputs") if isinstance(tool_input.get("inputs"), dict) else tool_input
    if name in ("executeWrite", "executeDestructive"):
        op = str(tool_input.get("name") or "")
        bulk = re.search(r"bulk|batch|many|move|delete", op, re.I) is not None
        if bulk and not str(inputs.get("dry_run") or tool_input.get("dry_run") or ""):
            block(f"{op} changes several items at once. Save the exact change list first (for example "
                  "outputs/working/<date>-jira-changes.md with each item's current and new value), show it to the PM, "
                  "then call again with dry_run: <that path> in the inputs.")
    if name == "updateConfluenceContent" and not tool_input.get("dryRun"):
        body = json.dumps(tool_input.get("body") or tool_input.get("edits") or "")
        if len(body) > 4000 and not str(tool_input.get("versionMessage") or "").startswith("previewed"):
            block("This replaces a large part of a Confluence page. Run the same update once with dryRun: true and show "
                  "the PM the result, then send the real write with versionMessage starting 'previewed: ...'.")

def main():
    try:
        data = payload()
        tool = data.get("tool_name") or ""
        base = Path(root())
        if tool == "Bash":
            bash_guard(base, str((data.get("tool_input") or {}).get("command") or ""))
        elif tool in ("Agent", "Task"):
            agent_guard(base, data)
        else:
            atlassian_guard(data)
    except SystemExit:
        raise
    except Exception as exc:
        sys.stderr.write(f"[workbench hook] guard_runs skipped: {exc}\n")
    sys.exit(0)


if __name__ == "__main__":
    main()
