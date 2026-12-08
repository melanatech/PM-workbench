#!/usr/bin/env python3
"""Install session memory at user level for Claude Code and Cursor (Plan E Part 2). Standard library only.

  python3 session-memory/install.py --dry-run     # print every change; write nothing
  python3 session-memory/install.py               # back up settings, then install for Claude Code and Cursor
  python3 session-memory/install.py --uninstall   # remove exactly what install added

Adds four hooks to ~/.claude/settings.json (Stop, SessionStart, UserPromptSubmit, PostToolUse on reads),
five hooks to ~/.cursor/hooks.json (stop, sessionStart, preCompact, beforeSubmitPrompt, postToolUse),
the session-reader agent, the /pickup command, and a marked block in ~/.claude/CLAUDE.md. Re-running is
idempotent. Weekly review and the autocompact threshold are not scheduled or set here.
"""
import argparse
import datetime
import json
import os
import shutil
import sys

MODULE = os.path.dirname(os.path.abspath(__file__))
HOOKS = os.path.join(MODULE, "hooks")
MARK = "/session-memory/hooks/"
BEGIN, END = "<!-- BEGIN SESSION MEMORY -->", "<!-- END SESSION MEMORY -->"
CLAUDE_BLOCK = f"""{BEGIN}
## Session memory

Session registers live in `~/.claude/session-memory/<project>/<session>.jsonl` (per-session working context: goal, where it stands, decisions, constraints, corrections, don't-retry, open questions). Check them when asked what was decided in a session. Follow its Constraints, Corrections and Don't retry entries, and flag in one line any conflict between an entry and what the user just said; the newer statement wins. A project's own durable memory (for example `reference/context/pm-brain.md` with its CLAUDE.md rule) stays the record for durable facts: when a session entry states one, save it the way that project's rule says. Session memory never edits project files.
{END}
"""


def hook_entries():
    py = sys.executable or "/usr/bin/python3"

    def cmd(name):
        return {"type": "command", "command": f"'{py}' '{os.path.join(HOOKS, name)}'", "timeout": 30}
    return {
        "Stop": [{"matcher": "", "hooks": [cmd("keeper.py")]}],
        "SessionStart": [{"matcher": "", "hooks": [cmd("restore.py")]}],
        "UserPromptSubmit": [{"matcher": "", "hooks": [cmd("prompt.py")]}],
        "PostToolUse": [{"matcher": "Read|Grep|Glob|WebFetch|WebSearch|Skill", "hooks": [cmd("reading.py")]}],
    }


def cursor_hook_entries():
    py = sys.executable or "/usr/bin/python3"

    def cmd(name):
        return {"command": f"'{py}' '{os.path.join(HOOKS, name)}'", "timeout": 30}
    return {
        "stop": [cmd("keeper.py")],
        "sessionStart": [cmd("restore.py")],
        "preCompact": [cmd("restore.py")],
        "beforeSubmitPrompt": [cmd("prompt.py")],
        "postToolUse": [cmd("reading.py")],
    }


def strip_ours(settings):
    hooks = settings.get("hooks") or {}
    for event in list(hooks):
        kept = []
        for group in hooks[event]:
            inner = [h for h in group.get("hooks", []) if MARK not in str(h.get("command", ""))]
            if inner:
                kept.append({**group, "hooks": inner})
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if hooks:
        settings["hooks"] = hooks
    else:
        settings.pop("hooks", None)
    return settings


def add_ours(settings):
    settings = strip_ours(settings)
    hooks = settings.setdefault("hooks", {})
    for event, groups in hook_entries().items():
        hooks.setdefault(event, []).extend(groups)
    return settings


def strip_cursor_ours(cursor_cfg):
    hooks = cursor_cfg.get("hooks") or {}
    for event in list(hooks):
        entries = hooks.get(event) or []
        kept = [e for e in entries if isinstance(e, dict) and MARK not in str(e.get("command", ""))]
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if hooks:
        cursor_cfg["hooks"] = hooks
    else:
        cursor_cfg.pop("hooks", None)
    return cursor_cfg


def add_cursor_ours(cursor_cfg):
    cursor_cfg = strip_cursor_ours(cursor_cfg)
    cursor_cfg.setdefault("version", 1)
    hooks = cursor_cfg.setdefault("hooks", {})
    for event, entries in cursor_hook_entries().items():
        hooks.setdefault(event, []).extend(entries)
    return cursor_cfg


def claude_md(text, install):
    if BEGIN in text:
        text = text[:text.index(BEGIN)].rstrip("\n") + "\n" + text[text.index(END) + len(END):].lstrip("\n")
        text = text if text.strip() else ""
    if install:
        text = (text.rstrip("\n") + "\n\n" if text.strip() else "") + CLAUDE_BLOCK
    return text


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--home", default=os.path.expanduser("~"), help="for tests")
    args = parser.parse_args(argv)
    claude = os.path.join(args.home, ".claude")
    settings_path = os.path.join(claude, "settings.json")
    try:
        settings = json.load(open(settings_path, encoding="utf-8"))
    except FileNotFoundError:
        settings = {}
    new_settings = strip_ours(json.loads(json.dumps(settings))) if args.uninstall else add_ours(json.loads(json.dumps(settings)))

    cursor_dir = os.path.join(args.home, ".cursor")
    cursor_hooks_path = os.path.join(cursor_dir, "hooks.json")
    cursor_existed = os.path.exists(cursor_hooks_path)
    try:
        cursor_cfg = json.load(open(cursor_hooks_path, encoding="utf-8"))
    except FileNotFoundError:
        cursor_cfg = {}
    new_cursor_cfg = (
        strip_cursor_ours(json.loads(json.dumps(cursor_cfg)))
        if args.uninstall
        else add_cursor_ours(json.loads(json.dumps(cursor_cfg)))
    )

    md_path = os.path.join(claude, "CLAUDE.md")
    md_old = open(md_path, encoding="utf-8").read() if os.path.exists(md_path) else ""
    md_new = claude_md(md_old, not args.uninstall)
    agent_dest = os.path.join(claude, "agents", "session-reader.md")
    cursor_agent_dest = os.path.join(cursor_dir, "agents", "session-reader.md")
    command_dest = os.path.join(claude, "commands", "pickup.md")
    cursor_command_dest = os.path.join(cursor_dir, "commands", "pickup.md")
    command_text = open(os.path.join(MODULE, "commands", "pickup.md"), encoding="utf-8").read().replace(
        "SESSION_MEMORY_DIR", MODULE)

    if args.dry_run:
        print(f"# {settings_path} (hooks after {'uninstall' if args.uninstall else 'install'})")
        print(json.dumps(new_settings.get("hooks", {}), indent=2))
        print(f"# {cursor_hooks_path} (hooks after {'uninstall' if args.uninstall else 'install'})")
        print(json.dumps(new_cursor_cfg.get("hooks", {}), indent=2))
        print(f"# {md_path}: {'remove' if args.uninstall else 'add'} the session-memory block")
        print(f"# {agent_dest} & {cursor_agent_dest}: {'remove' if args.uninstall else 'write'}")
        print(f"# {command_dest} & {cursor_command_dest}: {'remove' if args.uninstall else 'write'}")
        return 0

    os.makedirs(claude, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    if os.path.exists(settings_path):
        backup = f"{settings_path}.session-memory-backup-{stamp}"
        shutil.copy2(settings_path, backup)
        print(f"backup: {backup}")
    with open(settings_path, "w", encoding="utf-8") as handle:
        json.dump(new_settings, handle, indent=2)
        handle.write("\n")

    if cursor_existed:
        c_backup = f"{cursor_hooks_path}.session-memory-backup-{stamp}"
        shutil.copy2(cursor_hooks_path, c_backup)
        print(f"backup: {c_backup}")
    if args.uninstall:
        if cursor_existed:
            if new_cursor_cfg.get("hooks"):
                with open(cursor_hooks_path, "w", encoding="utf-8") as handle:
                    json.dump(new_cursor_cfg, handle, indent=2)
                    handle.write("\n")
            else:
                os.remove(cursor_hooks_path)
    else:
        os.makedirs(cursor_dir, exist_ok=True)
        with open(cursor_hooks_path, "w", encoding="utf-8") as handle:
            json.dump(new_cursor_cfg, handle, indent=2)
            handle.write("\n")

    if md_new != md_old:
        with open(md_path, "w", encoding="utf-8") as handle:
            handle.write(md_new)
    if args.uninstall:
        for path in (agent_dest, cursor_agent_dest, command_dest, cursor_command_dest):
            if os.path.exists(path):
                os.remove(path)
        print("session memory uninstalled (registers under ~/.claude/session-memory/ are kept)")
        return 0
    for dest in (agent_dest, cursor_agent_dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copy2(os.path.join(MODULE, "agents", "session-reader.md"), dest)
    for dest in (command_dest, cursor_command_dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "w", encoding="utf-8") as handle:
            handle.write(command_text)
    print("session memory installed: Claude Code + Cursor hooks, session-reader agent, /pickup, CLAUDE.md block")
    return 0


if __name__ == "__main__":
    sys.exit(main())
