#!/usr/bin/env python3
"""Shared bridge that runs `.claude/settings.json` hooks inside Cursor and Codex.

Adding a hook to `.claude/settings.json` automatically activates it in Claude Code,
Cursor (`.cursor/hooks/claude_bridge.py`), Codex (`.codex/hooks/claude_bridge.py`),
and OpenCode (`.opencode/plugins/claude-hooks-bridge.ts`).

Modes:
  python3 scripts/claude_hook_bridge.py --mode cursor
  python3 scripts/claude_hook_bridge.py --mode codex

Fails open on internal bridge errors so a broken adapter never bricks the IDE,
while faithfully propagating intentional blocks (`exit 2`, `permissionDecision: deny/ask`,
`decision: block`, `continue: false`) from the underlying hooks.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# Scripts in `.claude/settings.json` that already have a dedicated native Cursor hook
# running on the corresponding Cursor event, so the bridge does not run them twice.
# `scripts/check_ide_parity.py` verifies every replacement script listed here is wired
# in `.cursor/hooks.json`.
SUPERSEDED_IN_CURSOR: dict[tuple[str, str], str] = {
    ("SessionStart", "session_notice.py"): "scripts/session_notice.py",
    ("PreToolUse", "inject_standing_rules.py"): ".cursor/hooks/dispatch_inject.py",
    ("PostToolUse", "output_gates.py"): ".cursor/hooks/after_file_edit.py",
    ("Stop", "output_gates.py"): ".cursor/hooks/stop_gate.py",
}

CURSOR_EVENT_TO_CLAUDE: dict[str, str] = {
    "sessionStart": "SessionStart",
    "beforeSubmitPrompt": "UserPromptSubmit",
    "preToolUse": "PreToolUse",
    "beforeMCPExecution": "PreToolUse",
    "postToolUse": "PostToolUse",
    "stop": "Stop",
}

REQUIRED_CURSOR_BRIDGE_EVENTS: tuple[str, ...] = (
    "sessionStart",
    "beforeSubmitPrompt",
    "preToolUse",
    "beforeMCPExecution",
    "postToolUse",
    "stop",
)

REQUIRED_CODEX_BRIDGE_EVENTS: tuple[str, ...] = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
)

MCP_SEEN_TTL_SECONDS = 5.0


def find_project_root(payload: dict[str, Any], script_file: str | None = None) -> Path:
    env_dir = os.environ.get("CLAUDE_PROJECT_DIR") or os.environ.get("CURSOR_PROJECT_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir).resolve()
    roots = payload.get("workspace_roots")
    if isinstance(roots, list) and roots:
        cand = Path(str(roots[0]))
        if cand.is_dir():
            return cand.resolve()
    cwd = payload.get("cwd")
    if isinstance(cwd, str) and cwd and Path(cwd).is_dir():
        cur = Path(cwd).resolve()
        for parent in (cur, *cur.parents):
            if (parent / ".claude" / "settings.json").exists() or (parent / ".cursor" / "hooks.json").exists():
                return parent
        return cur
    if script_file:
        here = Path(script_file).resolve()
        for parent in here.parents:
            if (parent / ".claude" / "settings.json").exists() or (parent / ".cursor" / "hooks.json").exists():
                return parent
    return Path.cwd().resolve()


def script_basename(command: str) -> str:
    for token in command.replace('"', " ").replace("'", " ").split():
        base = os.path.basename(token)
        if base.endswith((".py", ".sh", ".js", ".ts")):
            return base
    parts = command.strip().split()
    return os.path.basename(parts[0]) if parts else ""


def resolve_command(command: str, root: Path) -> str:
    root_str = str(root)
    resolved = command.replace('"$CLAUDE_PROJECT_DIR"', f'"{root_str}"')
    resolved = resolved.replace("$CLAUDE_PROJECT_DIR", root_str)
    return resolved


def load_claude_hooks(root: Path) -> dict[str, list[dict[str, Any]]]:
    settings_path = root / ".claude" / "settings.json"
    if not settings_path.is_file():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    hooks = data.get("hooks")
    return hooks if isinstance(hooks, dict) else {}


def _load_cursor_common(root: Path):
    common_path = root / ".cursor" / "hooks" / "_common.py"
    if not common_path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("_cursor_hooks_common", common_path)
    if spec is None or spec.loader is None:
        return None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def queue_cursor_note(root: Path, session_id: str, note: str) -> None:
    if not note.strip():
        return
    mod = _load_cursor_common(root)
    if mod is not None and hasattr(mod, "add_note"):
        mod.add_note(root, session_id or "default", note.strip())
        return
    state_dir = root / "state" / "hooks"
    state_dir.mkdir(parents=True, exist_ok=True)
    status_file = state_dir / "gate-status.json"
    try:
        status = json.loads(status_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        status = {}
    pending = status.setdefault("pending_notes", {}).setdefault(session_id or "default", [])
    if note.strip() not in pending:
        pending.append(note.strip())
    status_file.write_text(json.dumps(status, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _mcp_dedup_hit(root: Path, session_id: str, tool_name: str, tool_input: dict[str, Any], record: bool) -> bool:
    """Prevent double-running stateful PreToolUse hooks when Cursor fires both preToolUse and beforeMCPExecution."""
    state_dir = root / "state" / "hooks"
    seen_path = state_dir / "bridge-mcp-seen.json"
    now = time.time()
    try:
        raw = json.dumps(tool_input, sort_keys=True, ensure_ascii=False)
    except TypeError:
        raw = str(tool_input)
    digest = hashlib.sha1(f"{session_id}|{tool_name}|{raw}".encode("utf-8")).hexdigest()[:20]
    try:
        seen = json.loads(seen_path.read_text(encoding="utf-8"))
        if not isinstance(seen, dict):
            seen = {}
    except (OSError, json.JSONDecodeError):
        seen = {}
    seen = {k: float(v) for k, v in seen.items() if isinstance(v, (int, float)) and now - float(v) < MCP_SEEN_TTL_SECONDS}
    already = digest in seen
    if record:
        seen[digest] = now
        try:
            state_dir.mkdir(parents=True, exist_ok=True)
            seen_path.write_text(json.dumps(seen) + "\n", encoding="utf-8")
        except OSError:
            pass
    return already


def map_cursor_tool(
    root: Path,
    event: str,
    payload: dict[str, Any],
    session_id: str,
) -> tuple[str, dict[str, Any], dict[str, str]] | None:
    """Return (claude_tool_name, claude_tool_input, reverse_key_map) or None to skip."""
    if event == "beforeMCPExecution":
        server = re.sub(r"[^A-Za-z0-9_-]", "_", str(payload.get("mcp_server_name") or payload.get("server") or "mcp"))
        tname = str(payload.get("tool_name") or "")
        if not tname:
            return None
        ti = payload.get("tool_input")
        ti_dict = dict(ti) if isinstance(ti, dict) else {}
        mapped = f"mcp__{server}__{tname}"
        if _mcp_dedup_hit(root, session_id, mapped, ti_dict, record=False):
            return None
        return mapped, ti_dict, {}

    raw_tool = str(payload.get("tool_name") or "")
    low = raw_tool.lower()
    raw_ti = payload.get("tool_input")
    ti = dict(raw_ti) if isinstance(raw_ti, dict) else {}
    rev: dict[str, str] = {}

    if low == "write":
        if "file_path" not in ti and "path" in ti:
            ti["file_path"] = ti["path"]
            rev["file_path"] = "path"
        if "content" not in ti and "contents" in ti:
            ti["content"] = ti["contents"]
            rev["content"] = "contents"
        return "Write", ti, rev

    if low in ("strreplace", "str_replace", "edit"):
        if "file_path" not in ti and "path" in ti:
            ti["file_path"] = ti["path"]
            rev["file_path"] = "path"
        return "Edit", ti, rev

    if low == "multiedit":
        if "file_path" not in ti and "path" in ti:
            ti["file_path"] = ti["path"]
            rev["file_path"] = "path"
        return "MultiEdit", ti, rev

    if low in ("editnotebook", "edit_notebook", "notebookedit"):
        if "notebook_path" not in ti:
            for k in ("target_notebook", "path", "file_path"):
                if k in ti:
                    ti["notebook_path"] = ti[k]
                    rev["notebook_path"] = k
                    break
        return "NotebookEdit", ti, rev

    if low in ("read", "read_file", "readfile"):
        if "file_path" not in ti and "path" in ti:
            ti["file_path"] = ti["path"]
            rev["file_path"] = "path"
        return "Read", ti, rev

    if low == "grep":
        return "Grep", ti, rev

    if low in ("glob", "glob_file_search"):
        if "path" not in ti and "target_directory" in ti:
            ti["path"] = ti["target_directory"]
            rev["path"] = "target_directory"
        if "pattern" not in ti and "glob_pattern" in ti:
            ti["pattern"] = ti["glob_pattern"]
            rev["pattern"] = "glob_pattern"
        return "Glob", ti, rev

    if low in ("shell", "bash", "run_terminal_cmd"):
        return "Bash", ti, rev

    if low in ("task", "subagent", "agent"):
        return "Task", ti, rev

    if low in ("webfetch", "web_fetch"):
        return "WebFetch", ti, rev

    if low in ("websearch", "web_search"):
        return "WebSearch", ti, rev

    if raw_tool.startswith("MCP:"):
        parts = raw_tool.split(":", 2)
        if len(parts) == 3:
            server = re.sub(r"[^A-Za-z0-9_-]", "_", parts[1])
            mapped = f"mcp__{server}__{parts[2]}"
            if event == "preToolUse":
                _mcp_dedup_hit(root, session_id, mapped, ti, record=True)
            return mapped, ti, rev

    if raw_tool.startswith("mcp__"):
        if event == "preToolUse":
            _mcp_dedup_hit(root, session_id, raw_tool, ti, record=True)
        return raw_tool, ti, rev

    if raw_tool == "CallDynamicTool":
        ns = str(ti.get("namespace") or "")
        tn = str(ti.get("toolName") or "")
        args = ti.get("arguments")
        args_dict = dict(args) if isinstance(args, dict) else {}
        if ns == "cursor":
            # Cursor fires a separate inner preToolUse/postToolUse with tool_name="Task"
            # inside CallDynamicTool(cursor, Task); skip the outer wrapper to avoid double counts.
            if tn in ("Task", "Subagent", "Agent"):
                return None
            if tn in ("WebFetch", "WebSearch"):
                return tn, args_dict, {"__nested_arguments__": "arguments"}
            return tn or raw_tool, args_dict, {"__nested_arguments__": "arguments"}
        if ns and tn:
            clean_ns = re.sub(r"[^A-Za-z0-9_-]", "_", ns)
            mapped = f"mcp__{clean_ns}__{tn}"
            if event == "preToolUse":
                _mcp_dedup_hit(root, session_id, mapped, args_dict, record=True)
            return mapped, args_dict, {"__nested_arguments__": "arguments"}
        return None

    return (raw_tool, ti, rev) if raw_tool else None


def apply_reverse_input(
    original_tool_input: dict[str, Any],
    updated_claude_input: dict[str, Any],
    rev: dict[str, str],
) -> dict[str, Any]:
    if rev.get("__nested_arguments__") == "arguments":
        merged_outer = dict(original_tool_input)
        merged_outer["arguments"] = updated_claude_input
        return merged_outer
    out = dict(original_tool_input)
    for k, v in updated_claude_input.items():
        if k in rev:
            orig_k = rev[k]
            out[orig_k] = v
            if k in original_tool_input:
                out[k] = v
        else:
            out[k] = v
    return out


def parse_apply_patch_calls(patch_text: str, root: Path) -> list[tuple[str, dict[str, Any]]]:
    """Extract virtual Write/Edit calls from a Codex `apply_patch` body so file gates run in Codex too."""
    calls: list[tuple[str, dict[str, Any]]] = []
    current_kind: str | None = None
    current_path: str | None = None
    added_lines: list[str] = []

    def flush() -> None:
        nonlocal current_kind, current_path, added_lines
        if current_kind and current_path:
            full = str((root / current_path).resolve()) if not os.path.isabs(current_path) else current_path
            body = "\n".join(added_lines)
            if current_kind == "Write":
                calls.append(("Write", {"file_path": full, "content": body}))
            else:
                calls.append(("Edit", {"file_path": full, "old_string": "", "new_string": body}))
        current_kind = None
        current_path = None
        added_lines = []

    for line in patch_text.splitlines():
        if line.startswith("*** Add File: "):
            flush()
            current_kind = "Write"
            current_path = line[len("*** Add File: "):].strip()
        elif line.startswith("*** Update File: "):
            flush()
            current_kind = "Edit"
            current_path = line[len("*** Update File: "):].strip()
        elif line.startswith("*** Delete File: ") or line.startswith("*** End Patch"):
            flush()
        elif current_kind and line.startswith("+") and not line.startswith("+++"):
            added_lines.append(line[1:])
    flush()
    return calls


def matching_commands(
    hooks_by_event: dict[str, list[dict[str, Any]]],
    claude_event: str,
    tool_name: str,
    skip_superseded_cursor: bool = False,
) -> list[tuple[str, int]]:
    entries = hooks_by_event.get(claude_event)
    if not isinstance(entries, list):
        return []
    selected: list[tuple[str, int]] = []
    for group in entries:
        if not isinstance(group, dict):
            continue
        matcher = group.get("matcher")
        if claude_event in ("PreToolUse", "PostToolUse") and matcher:
            try:
                if not re.search(f"^(?:{matcher})$", tool_name):
                    continue
            except re.error:
                if matcher not in tool_name:
                    continue
        for hook in group.get("hooks") or []:
            if not isinstance(hook, dict) or hook.get("type") != "command":
                continue
            cmd = str(hook.get("command") or "").strip()
            if not cmd:
                continue
            if skip_superseded_cursor and (claude_event, script_basename(cmd)) in SUPERSEDED_IN_CURSOR:
                continue
            timeout = int(hook.get("timeout") or 30)
            selected.append((cmd, timeout))
    return selected


def invoke_claude_hook(command: str, timeout: int, root: Path, claude_payload: dict[str, Any]) -> dict[str, Any]:
    resolved = resolve_command(command, root)
    env = dict(os.environ)
    env["CLAUDE_PROJECT_DIR"] = str(root)
    stdin_text = json.dumps(claude_payload, ensure_ascii=False)
    try:
        proc = subprocess.run(
            ["/bin/sh", "-c", resolved],
            input=stdin_text,
            text=True,
            capture_output=True,
            cwd=str(root),
            env=env,
            timeout=max(1, min(timeout, 175)),
        )
    except subprocess.TimeoutExpired:
        return {"rc": 0, "parsed": None, "stdout": "", "stderr": "", "timed_out": True}
    except OSError:
        return {"rc": 0, "parsed": None, "stdout": "", "stderr": "", "timed_out": False}

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    parsed: dict[str, Any] | None = None
    if stdout.startswith("{"):
        for line in reversed(stdout.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    cand = json.loads(line)
                    if isinstance(cand, dict):
                        parsed = cand
                        break
                except json.JSONDecodeError:
                    continue
        if parsed is None:
            try:
                cand = json.loads(stdout)
                if isinstance(cand, dict):
                    parsed = cand
            except json.JSONDecodeError:
                parsed = None
    return {"rc": proc.returncode, "parsed": parsed, "stdout": stdout, "stderr": stderr, "timed_out": False}


def interpret_outcome(res: dict[str, Any]) -> dict[str, Any]:
    """Normalize a single Claude hook subprocess result."""
    rc = res["rc"]
    parsed = res["parsed"]
    stderr = res["stderr"]
    stdout = res["stdout"]

    decision = "allow"
    reason = ""
    additional_context = ""
    updated_input: dict[str, Any] | None = None
    system_message = ""

    if isinstance(parsed, dict):
        hso = parsed.get("hookSpecificOutput")
        if isinstance(hso, dict):
            pd = hso.get("permissionDecision")
            if pd in ("deny", "ask", "allow"):
                decision = pd
            reason = str(hso.get("permissionDecisionReason") or "")
            if isinstance(hso.get("updatedInput"), dict):
                updated_input = hso["updatedInput"]
            if isinstance(hso.get("additionalContext"), str):
                additional_context = hso["additionalContext"]
        if parsed.get("decision") == "block":
            decision = "deny"
            reason = str(parsed.get("reason") or reason)
        if parsed.get("continue") is False:
            decision = "deny"
            reason = str(parsed.get("stopReason") or parsed.get("reason") or reason)
        if isinstance(parsed.get("additional_context"), str) and not additional_context:
            additional_context = parsed["additional_context"]
        if isinstance(parsed.get("systemMessage"), str):
            system_message = parsed["systemMessage"]

    if rc == 2:
        decision = "deny"
        if not reason:
            reason = stderr or stdout or "Blocked by workbench hook."

    return {
        "decision": decision,
        "reason": reason.strip(),
        "additional_context": additional_context.strip(),
        "updated_input": updated_input,
        "system_message": system_message.strip(),
    }


def build_base_claude_payload(root: Path, payload: dict[str, Any], claude_event: str) -> dict[str, Any]:
    session_id = str(payload.get("conversation_id") or payload.get("session_id") or "chat")
    out: dict[str, Any] = dict(payload)
    out["hook_event_name"] = claude_event
    out["cwd"] = str(root)
    out["session_id"] = session_id
    if "conversation_id" not in out and payload.get("conversation_id"):
        out["conversation_id"] = payload["conversation_id"]
    if "transcript_path" not in out:
        out["transcript_path"] = ""
    return out


def run_cursor_mode(payload: dict[str, Any], script_file: str | None = None) -> int:
    event = str(payload.get("hook_event_name") or "")
    claude_event = CURSOR_EVENT_TO_CLAUDE.get(event)
    if not claude_event:
        print("{}")
        return 0

    root = find_project_root(payload, script_file)
    hooks_by_event = load_claude_hooks(root)
    if not hooks_by_event:
        print("{}")
        return 0

    session_id = str(payload.get("conversation_id") or payload.get("session_id") or "default")
    base_payload = build_base_claude_payload(root, payload, claude_event)

    if event == "sessionStart":
        contexts: list[str] = []
        for cmd, timeout in matching_commands(hooks_by_event, "SessionStart", "", skip_superseded_cursor=True):
            out = interpret_outcome(invoke_claude_hook(cmd, timeout, root, base_payload))
            if out["additional_context"]:
                contexts.append(out["additional_context"])
        print(json.dumps({"additional_context": "\n\n".join(contexts)} if contexts else {}, ensure_ascii=False))
        return 0

    if event == "beforeSubmitPrompt":
        contexts = []
        for cmd, timeout in matching_commands(hooks_by_event, "UserPromptSubmit", "", skip_superseded_cursor=True):
            out = interpret_outcome(invoke_claude_hook(cmd, timeout, root, base_payload))
            if out["decision"] == "deny":
                msg = out["reason"] or "Prompt blocked by workbench hook."
                print(json.dumps({"continue": False, "user_message": msg}, ensure_ascii=False))
                sys.stderr.write(msg + "\n")
                return 2
            if out["additional_context"]:
                contexts.append(out["additional_context"])
        if contexts:
            joined = "\n\n".join(contexts)
            queue_cursor_note(root, session_id, joined)
            print(json.dumps({"additional_context": joined}, ensure_ascii=False))
            return 0
        print("{}")
        return 0

    if event in ("preToolUse", "beforeMCPExecution"):
        mapped = map_cursor_tool(root, event, payload, session_id)
        if mapped is None:
            print("{}")
            return 0
        tool_name, claude_ti, rev = mapped
        orig_ti = dict(payload.get("tool_input") or {}) if isinstance(payload.get("tool_input"), dict) else {}
        working_ti = dict(claude_ti)
        mutated = False
        ask_reason = ""
        contexts = []

        for cmd, timeout in matching_commands(hooks_by_event, "PreToolUse", tool_name, skip_superseded_cursor=True):
            call_payload = dict(base_payload)
            call_payload["tool_name"] = tool_name
            call_payload["tool_input"] = working_ti
            out = interpret_outcome(invoke_claude_hook(cmd, timeout, root, call_payload))
            if out["updated_input"] is not None:
                working_ti = dict(out["updated_input"])
                mutated = True
            if out["additional_context"]:
                contexts.append(out["additional_context"])
            if out["decision"] == "deny":
                reason = out["reason"] or f"{script_basename(cmd)} blocked {tool_name}."
                short = reason.splitlines()[0][:200]
                print(
                    json.dumps(
                        {"permission": "deny", "user_message": short, "agent_message": reason},
                        ensure_ascii=False,
                    )
                )
                return 0
            if out["decision"] == "ask" and not ask_reason:
                ask_reason = out["reason"] or f"Confirm {tool_name}."

        if contexts:
            queue_cursor_note(root, session_id, "\n\n".join(contexts))
        if ask_reason:
            short = ask_reason.splitlines()[0][:200]
            print(
                json.dumps(
                    {"permission": "ask", "user_message": short, "agent_message": ask_reason},
                    ensure_ascii=False,
                )
            )
            return 0
        if mutated and event == "preToolUse":
            cursor_ti = apply_reverse_input(orig_ti, working_ti, rev)
            print(json.dumps({"permission": "allow", "updated_input": cursor_ti}, ensure_ascii=False))
            return 0
        if event == "beforeMCPExecution":
            print(json.dumps({"permission": "allow"}, ensure_ascii=False))
            return 0
        print("{}")
        return 0

    if event == "postToolUse":
        mapped = map_cursor_tool(root, event, payload, session_id)
        if mapped is None:
            print("{}")
            return 0
        tool_name, claude_ti, _ = mapped
        call_payload = dict(base_payload)
        call_payload["tool_name"] = tool_name
        call_payload["tool_input"] = claude_ti
        if "tool_output" in payload and "tool_response" not in call_payload:
            call_payload["tool_response"] = payload["tool_output"]

        messages: list[str] = []
        for cmd, timeout in matching_commands(hooks_by_event, "PostToolUse", tool_name, skip_superseded_cursor=True):
            out = interpret_outcome(invoke_claude_hook(cmd, timeout, root, call_payload))
            if out["decision"] == "deny" and out["reason"]:
                messages.append(out["reason"])
            if out["additional_context"]:
                messages.append(out["additional_context"])
        print(json.dumps({"additional_context": "\n\n".join(messages)} if messages else {}, ensure_ascii=False))
        return 0

    if event == "stop":
        for cmd, timeout in matching_commands(hooks_by_event, "Stop", "", skip_superseded_cursor=True):
            out = interpret_outcome(invoke_claude_hook(cmd, timeout, root, base_payload))
            if out["decision"] == "deny" and out["reason"]:
                queue_cursor_note(root, session_id, out["reason"])
        print("{}")
        return 0

    print("{}")
    return 0


def _codex_virtual_calls(root: Path, payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    tool = str(payload.get("tool_name") or "")
    raw_ti = payload.get("tool_input")
    ti = dict(raw_ti) if isinstance(raw_ti, dict) else {}
    if tool == "apply_patch":
        patch_text = str(ti.get("patch") or ti.get("input") or ti.get("cmd") or payload.get("tool_input") or "")
        extracted = parse_apply_patch_calls(patch_text, root)
        return extracted or [("Edit", ti)]
    if tool == "Bash":
        cmd_str = str(ti.get("command") or "")
        if "apply_patch" in cmd_str and ("*** Add File:" in cmd_str or "*** Update File:" in cmd_str):
            return [("Bash", ti), *parse_apply_patch_calls(cmd_str, root)]
    return [(tool, ti)]


def run_codex_mode(payload: dict[str, Any], script_file: str | None = None) -> int:
    event = str(payload.get("hook_event_name") or "")
    if event not in REQUIRED_CODEX_BRIDGE_EVENTS:
        return 0
    root = find_project_root(payload, script_file)
    hooks_by_event = load_claude_hooks(root)
    if not hooks_by_event:
        return 0
    base_payload = build_base_claude_payload(root, payload, event)

    if event in ("PreToolUse", "PostToolUse"):
        calls = _codex_virtual_calls(root, payload)
        contexts: list[str] = []
        updated_input: dict[str, Any] | None = None
        for tool_name, ti in calls:
            working_ti = dict(ti)
            for cmd, timeout in matching_commands(hooks_by_event, event, tool_name, skip_superseded_cursor=False):
                call_payload = dict(base_payload)
                call_payload["tool_name"] = tool_name
                call_payload["tool_input"] = working_ti
                out = interpret_outcome(invoke_claude_hook(cmd, timeout, root, call_payload))
                if out["updated_input"] is not None and len(calls) == 1:
                    working_ti = dict(out["updated_input"])
                    updated_input = working_ti
                if out["additional_context"]:
                    contexts.append(out["additional_context"])
                if out["decision"] == "deny":
                    reason = out["reason"] or f"{script_basename(cmd)} blocked {tool_name}."
                    sys.stderr.write(reason + "\n")
                    return 2
                if out["decision"] == "ask" and event == "PreToolUse":
                    print(
                        json.dumps(
                            {
                                "hookSpecificOutput": {
                                    "hookEventName": "PreToolUse",
                                    "permissionDecision": "ask",
                                    "permissionDecisionReason": out["reason"],
                                }
                            },
                            ensure_ascii=False,
                        )
                    )
                    return 0
        if updated_input is not None and event == "PreToolUse":
            hso: dict[str, Any] = {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "updatedInput": updated_input,
            }
            if contexts:
                hso["additionalContext"] = "\n\n".join(contexts)
            print(json.dumps({"hookSpecificOutput": hso}, ensure_ascii=False))
            return 0
        if contexts:
            print(
                json.dumps(
                    {"hookSpecificOutput": {"hookEventName": event, "additionalContext": "\n\n".join(contexts)}},
                    ensure_ascii=False,
                )
            )
        return 0

    contexts = []
    sys_msgs = []
    for cmd, timeout in matching_commands(hooks_by_event, event, "", skip_superseded_cursor=False):
        out = interpret_outcome(invoke_claude_hook(cmd, timeout, root, base_payload))
        if out["decision"] == "deny":
            if event == "Stop":
                print(json.dumps({"decision": "block", "reason": out["reason"]}, ensure_ascii=False))
                return 0
            sys.stderr.write((out["reason"] or "Blocked by workbench hook.") + "\n")
            return 2
        if out["additional_context"]:
            contexts.append(out["additional_context"])
        if out["system_message"]:
            sys_msgs.append(out["system_message"])

    resp: dict[str, Any] = {}
    if contexts:
        resp["hookSpecificOutput"] = {"hookEventName": event, "additionalContext": "\n\n".join(contexts)}
    if sys_msgs:
        resp["systemMessage"] = " | ".join(sys_msgs)
    if resp:
        print(json.dumps(resp, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None, script_file: str | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    mode = "cursor"
    for i, a in enumerate(args):
        if a == "--mode" and i + 1 < len(args):
            mode = args[i + 1]
        elif a.startswith("--mode="):
            mode = a.split("=", 1)[1]
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
    except json.JSONDecodeError:
        payload = {}

    try:
        if mode == "codex":
            return run_codex_mode(payload, script_file=script_file)
        return run_cursor_mode(payload, script_file=script_file)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 0
    except Exception as exc:  # fail open on bridge bugs
        sys.stderr.write(f"[workbench hook bridge] skipped: {exc}\n")
        if mode == "cursor":
            print("{}")
        return 0


if __name__ == "__main__":
    sys.exit(main(script_file=__file__))
