#!/usr/bin/env python3
"""PreToolUse (Task|Agent): model routing is a requirement, not a recommendation.

Every subagent a chat starts must run on a routed model. A call is blocked when:
  * it names no model and its agent file pins none (it would inherit the chat's model, often Opus);
  * it names fable or mythos (never);
  * it is `fork` (a fork always runs on the parent's model and cannot be routed);
  * it is `workflow-runner` for a workflow that routes.json puts on another model;
  * it asks for opus without a reason on file: only an agent file that pins opus, a workflow routed to
    opus (or a Deep run, which the router approved with a usage estimate), or a PM-granted exception in
    state/model-exceptions.json ({"opus_until": "<ISO time>", "fork_until": "<ISO time>", "reason": "..."}).
Pick haiku for reading, extracting, formatting and bulk writing; sonnet for judgment and drafting.
Why a named model and not a gateway `auto` or `auto-*` router: reference/model-routing-evidence.md (230-run side-by-side,
December 2026; `python3 scripts/alt_model.py why-not-auto` prints the summary). Auto runs report the router's name, not the
model that answered, so a wrong call cannot be traced, and they skipped workflow gates more often than the named models.
Task classes (2026-12-11): a call whose model the kit does not decide (no agent file that pins a model, not a routed
workflow-runner) carries `Task class: <class>` in its prompt. routes.json `task_classes` maps each class to a tier.
Missing or unknown class: blocked. A model above the class tier: blocked. Below it: allowed and logged. An opus-class
call also carries `Opus reason: <one sentence why sonnet would not do>`, unless a PM `opus_until` exception is active.
Why a named model and not a gateway `auto` or `auto-*` router: reference/model-routing-evidence.md (230-run side-by-side,
December 2026; `python3 scripts/alt_model.py why-not-auto` prints the summary). Auto runs report the router's name, not the
model that answered, so a wrong call cannot be traced, and they skipped workflow gates more often than the named models.
Every decision is appended to state/hooks/model-routing-log.jsonl. An internal error fails open (exit 0).
"""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, root  # noqa: E402

TIERS = ("haiku", "sonnet", "opus")
# Cursor/gateway model slug -> the Claude tier it must be treated as. A slug maps by what it costs per agent call,
# not by its marketing name: state/side-by-side/2026-12-10/results.csv measured one agent call (find, lookup,
# datapull, discovery) at about Haiku $0.01, Sonnet $0.27, Opus $0.57, gemini-4-hydrogen $0.45,
# gemini-4-neon $1.14, gemini-4-argon $1.18, gemini-4-carbon $1.33. Anything past Opus is the top tier.
# Keep in step with scripts/alt_model.py CLAUDE_TIER_OF_FAMILY (tests/test_model_routing_hook.py checks it).
CURSOR_TIER_MAP = (
    (r"luna", "haiku"),
    (r"astra", "opus"),
    (r"terra", "sonnet"),
    (r"sol", "sonnet"),
    (r"hydrogen", "sonnet"),
    (r"neon", "opus"),
    (r"argon", "opus"),
    (r"carbon", "opus"),
    (r"(?:^|[-_.])(?:flash|lite)(?:$|[-_.])", "haiku"),
    (r"(?:^|[-_.])pro(?:$|[-_.])", "opus"),
    (r"codex", "sonnet"),
    (r"wonder", "sonnet"),
)
BUILTIN_CHEAP_AGENTS = {
    "explore", "claude-code-guide", "cursor-guide", "statusline-setup",
    "session-context", "fullstory:session-context", "ci-investigator",
}
HOW = ("Set `model:` on the Agent/Task call: `haiku` (or `luna`) for reading, extracting, formatting, bulk writing; "
       "`sonnet` (or `terra`/`sol`) for judgment and drafting. Opus is only for prd-package, strategy-refresh, "
       "experiment-package, a Deep run the PM approved, or a PM-granted exception in state/model-exceptions.json. "
       "Why a named model and not `auto`: reference/model-routing-evidence.md.")
OPUS_ESTIMATE = ("To use Opus here: tell the PM what the agent will do and this estimate, then wait for a yes. "
                 "Estimate: at list price Opus costs about 2x Sonnet and about 40x Haiku per token, and a long agent "
                 "that rereads large files multiplies that; N parallel agents cost about N times one. "
                 "On a yes, write {\"opus_until\": \"<ISO time, a few hours out>\", \"reason\": \"...\"} to "
                 "state/model-exceptions.json and call again.")


CLASS_LINE = re.compile(r"^[ \t>*_`-]*Task class\s*:\s*\**\s*([A-Za-z][A-Za-z-]*)", re.I | re.M)
OPUS_REASON = re.compile(r"^[ \t>*_`-]*Opus reason\s*:\s*\**\s*(\S.{9,})", re.I | re.M)
DEFAULT_CLASSES = {
    "read": "haiku", "extract": "haiku", "format": "haiku", "bulk-edit": "haiku", "lookup": "haiku",
    "code-edit": "sonnet", "test-fix": "sonnet", "draft": "sonnet", "review": "sonnet", "judgment": "sonnet",
    "research": "sonnet", "architecture": "opus", "novel-design": "opus", "deep-synthesis": "opus", "final-review": "opus",
}


def tier(model):
    m = (model or "").lower()
    if "fable" in m or "mythos" in m:
        return "fable"
    for t in TIERS:
        if t in m:
            return t
    for token, mapped in CURSOR_TIER_MAP:
        if re.search(token, m):
            return mapped
    return ""


def agent_model(base, name):
    """Model pinned in the agent's file: project agents first, then the user's own ~/.claude/agents."""
    if (name or "").lower() in BUILTIN_CHEAP_AGENTS:
        return "haiku"
    slug = (name or "").split(":")[-1]
    home = Path(os.environ.get("HOME") or os.path.expanduser("~"))
    for folder in (base / ".claude" / "agents", base / ".cursor" / "agents", home / ".claude" / "agents", home / ".cursor" / "agents"):
        try:
            head = (folder / f"{slug}.md").read_text(encoding="utf-8").split("---")[1]
        except (OSError, IndexError):
            continue
        found = re.search(r"^model:\s*(\S+)", head, re.M)
        return tier(found.group(1)) if found else ""
    return ""


def route_for(base, prompt):
    """(workflow, routed tier) for the workflow file the prompt names, else ("", "")."""
    try:
        clusters = json.loads((base / ".claude" / "workflows" / "routes.json").read_text(encoding="utf-8"))["clusters"]
    except (OSError, ValueError, KeyError):
        return "", ""
    named = {}
    for items in clusters.values():
        for name, spec in items.items():
            named[name] = tier(spec.get("model"))
    hits = [(prompt.find(f"workflows/{n}.md"), n) for n in named if f"workflows/{n}.md" in prompt]
    if not hits:
        return "", ""
    name = min(hits)[1]
    return name, named[name]


def task_classes(base):
    try:
        found = json.loads((base / ".claude" / "workflows" / "routes.json").read_text(encoding="utf-8"))["task_classes"]
        if isinstance(found, dict) and found:
            return {str(k).lower(): str(v).lower() for k, v in found.items()}
    except (OSError, ValueError, KeyError):
        pass
    return dict(DEFAULT_CLASSES)


def class_listing(classes):
    return "; ".join(f"{t}: " + ", ".join(k for k, v in classes.items() if v == t) for t in TIERS)


def exception_active(base, key):
    try:
        data = json.loads((base / "state" / "model-exceptions.json").read_text(encoding="utf-8"))
        until = datetime.fromisoformat(str(data.get(key)).replace("Z", "+00:00"))
        if until.tzinfo is None:
            until = until.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) < until
    except (OSError, ValueError, TypeError):
        return False


def log(base, entry):
    try:
        folder = base / "state" / "hooks"
        folder.mkdir(parents=True, exist_ok=True)
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry}
        with (folder / "model-routing-log.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass


def decide(base, tool_input):
    """(allowed, reason, effective_tier)"""
    kind = tool_input.get("subagent_type") or "general-purpose"
    asked = tool_input.get("model")
    prompt = str(tool_input.get("prompt") or "")
    if kind == "fork":
        if exception_active(base, "fork_until"):
            return True, "fork allowed by a PM exception", ""
        return False, "`fork` always runs on the parent chat's model and cannot be routed. Start a named agent or `general-purpose` with an explicit model instead. " + HOW, ""
    if asked and not tier(asked):
        return False, f"model `{asked}` is not a routed model (use haiku, sonnet or opus). " + HOW, ""
    pinned_tier = agent_model(base, kind)
    effective = tier(asked) if asked else pinned_tier
    if pinned_tier == "haiku" and effective in ("sonnet", "opus") and not exception_active(base, effective + "_until"):
        return False, (f"`{kind}` pins haiku in its agent file; an explicit model `{asked}` would raise it to {effective}. "
                       f"Drop `model:` or use haiku, or get a PM exception ({effective}_until in state/model-exceptions.json). " + HOW), effective
    if effective == "fable":
        return False, "fable/mythos models are never used. Opus is the ceiling.", effective
    if not effective:
        return False, f"`{kind}` names no model and its agent file pins none, so it would inherit this chat's model. " + HOW, effective
    if kind == "workflow-runner":
        workflow, routed = route_for(base, prompt)
        deep = re.search(r"execution mode:\s*\**deep", prompt, re.I) is not None
        if routed and effective != routed and not (deep and effective == "opus"):
            return False, f"workflow `{workflow}` is routed to {routed} in routes.json; this call asks for {effective}. Dispatch the runner with model: {routed}.", effective
    class_opus = False
    if pinned_tier == "" and kind != "workflow-runner":
        classes = task_classes(base)
        found = CLASS_LINE.search(prompt)
        name = found.group(1).lower() if found else ""
        if name not in classes:
            seen = f"`Task class: {name}` is not a known class. " if name else "The prompt has no `Task class:` line. "
            return False, (seen + "This call's model is not decided by the kit, so the prompt must carry `Task class: <class>`. "
                           "Classes by tier, " + class_listing(classes) + ". Pick the class that fits the task and a model at or below its tier."), effective
        allowed_tier = classes[name]
        if TIERS.index(effective) > TIERS.index(allowed_tier):
            return False, (f"class `{name}` is {allowed_tier}-tier; this call asks for {effective}. Use {allowed_tier} (or lower), "
                           f"or pick the class that matches the work. Classes by tier, " + class_listing(classes) + "."), effective
        if allowed_tier == "opus" and effective == "opus" and not OPUS_REASON.search(prompt) and not exception_active(base, "opus_until"):
            return False, (f"class `{name}` is opus-class; add `Opus reason: <one sentence why sonnet would not do>` to the prompt. " + OPUS_ESTIMATE), effective
        class_opus = allowed_tier == "opus" and effective == "opus"
        if TIERS.index(effective) < TIERS.index(allowed_tier):
            effective_note = f"below class tier ({name}: {allowed_tier})"
            return True, effective_note, effective
    if effective == "opus" and not class_opus:
        pinned = agent_model(base, kind) == "opus" and kind != "workflow-runner"
        _, routed = route_for(base, prompt) if kind == "workflow-runner" else ("", "")
        deep = re.search(r"execution mode:\s*\**deep", prompt, re.I) is not None
        if not (pinned or routed == "opus" or (kind == "workflow-runner" and deep) or exception_active(base, "opus_until")):
            return False, "opus is not routed for this work. " + HOW + " " + OPUS_ESTIMATE, effective
    return True, "ok", effective


def main():
    try:
        data = payload()
        tool_input = data.get("tool_input") or {}
        if isinstance(tool_input, dict) and tool_input.get("toolName") == "Task":  # Cursor: CallDynamicTool(Task)
            tool_input = tool_input.get("arguments") or {}
        if not isinstance(tool_input, dict) or "prompt" not in tool_input:
            sys.exit(0)
        base = Path(root())
        allowed, reason, effective = decide(base, tool_input)
        log(base, {"allowed": allowed, "subagent_type": tool_input.get("subagent_type") or "general-purpose",
                   "model_param": tool_input.get("model") or "", "effective": effective,
                   "description": str(tool_input.get("description") or "")[:80], "reason": reason[:160]})
        if not allowed:
            block("MODEL ROUTING (required): " + reason)
    except SystemExit:
        raise
    except Exception as exc:  # fail open: a broken hook must not stop the work
        sys.stderr.write(f"[workbench hook] enforce_model_routing skipped: {exc}\n")
        sys.exit(0)


if __name__ == "__main__":
    main()
