#!/usr/bin/env python3
"""Check editor parity inputs, and say which fresh-chat tests have actually run.

Checks, per editor:
- each Claude command router has a Cursor, Codex, and VS Code twin;
- the hook and rule files exist, and the Cursor rule is always-on;
- every `.claude/agents/<name>.md` has a Codex (`.codex/agents/<name>.toml`) and a
  Cursor (`.cursor/agents/<name>.md`) twin;
- each Cursor agent pins the model `routes.json` `cursor_models` maps its Claude
  model to (the same render `scripts/render_cursor_agents.py` writes).

A PASS here means the files are in place. It does not mean an editor behaves:
that takes a fresh chat in that editor. Results go in
`state/ide-parity/fresh-chat-results.json` under the workspace root:

    {"cursor": {"rules-load": {"result": "pass", "date": "YYYY-MM-DD", "evidence": "..."}}}

Every test without a recorded pass prints NOT RUN (or FAIL). --strict exits 3
when any fresh-chat test lacks a recorded pass.

    python3 scripts/check_ide_parity.py [<root>] [--strict]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_hook_bridge  # noqa: E402
import render_cursor_agents  # noqa: E402

ROUTERS = (
    "capture",
    "brief",
    "sync",
    "discover",
    "build",
    "report",
    "quick-close",
    "todo",
)

FRESH_CHAT_TESTS = {
    "claude": ("rules-load", "slash-command-routes", "ledger-block", "write-asks-approval"),
    "cursor": (
        "rules-load",
        "slash-command-routes",
        "ledger-block",
        "write-asks-approval",
        "hook-payload-spike",
        "agent-callable-by-name",
        "agent-pinned-model",
    ),
    "codex": ("rules-load", "slash-command-routes", "ledger-block", "write-asks-approval"),
    "vscode": ("rules-load",),
}
RESULTS_PATH = Path("state") / "ide-parity" / "fresh-chat-results.json"


def missing_files(root: Path) -> list[str]:
    missing = []
    for name in ROUTERS:
        for path in (
            root / ".claude" / "commands" / f"{name}.md",
            root / ".cursor" / "commands" / f"{name}.md",
            root / ".codex" / "prompts" / f"{name}.md",
            root / ".github" / "prompts" / f"{name}.prompt.md",
        ):
            if not path.is_file():
                missing.append(str(path.relative_to(root)))
    for path in (
        root / "scripts" / "claude_hook_bridge.py",
        root / ".cursor" / "hooks" / "claude_bridge.py",
        root / ".cursor" / "hooks" / "stop_gate.py",
        root / ".cursor" / "hooks" / "before_mcp.py",
        root / ".codex" / "hooks" / "claude_bridge.py",
        root / ".codex" / "hooks" / "check_external_artifact.py",
        root / ".opencode" / "plugins" / "claude-hooks-bridge.ts",
        root / ".github" / "copilot-instructions.md",
        root / ".cursor" / "rules" / "workbench.mdc",
    ):
        if not path.is_file():
            missing.append(str(path.relative_to(root)))
    return missing


def rule_problems(root: Path) -> list[str]:
    rule = root / ".cursor" / "rules" / "workbench.mdc"
    if not rule.is_file():
        return []
    fields, body = render_cursor_agents.split_frontmatter(rule.read_text(encoding="utf-8"))
    problems = []
    if fields.get("alwaysApply") != "true":
        problems.append(".cursor/rules/workbench.mdc is not alwaysApply: true")
    if "CLAUDE.md" not in body:
        problems.append(".cursor/rules/workbench.mdc does not point at CLAUDE.md")
    if ".cursor/hooks/dispatch-block.md" not in body:
        problems.append(".cursor/rules/workbench.mdc does not name .cursor/hooks/dispatch-block.md")
    if "state/job-card.md" not in body:
        problems.append(".cursor/rules/workbench.mdc does not name state/job-card.md")
    return problems


def _extract_claude_hook_commands(settings_path: Path) -> dict[str, list[str]]:
    if not settings_path.is_file():
        return {}
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        return {}
    out: dict[str, list[str]] = {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        cmds: list[str] = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            for h in group.get("hooks") or []:
                if isinstance(h, dict) and h.get("command"):
                    cmds.append(str(h["command"]))
        out[event] = cmds
    return out


def hook_parity_problems(root: Path) -> list[str]:
    """Verify every Claude hook is wired and bridged across Cursor, Codex, and OpenCode."""
    problems: list[str] = []
    settings_path = root / ".claude" / "settings.json"
    if not settings_path.is_file():
        return [".claude/settings.json missing"]

    by_event = _extract_claude_hook_commands(settings_path)
    full_path = root / ".claude" / "settings.full.json"
    if full_path.is_file():
        full_by_event = _extract_claude_hook_commands(full_path)
        if full_by_event != by_event:
            problems.append(".claude/settings.full.json hooks differ from .claude/settings.json")

    wired_basenames: set[str] = set()
    for event, cmds in by_event.items():
        for cmd in cmds:
            wired_basenames.add(claude_hook_bridge.script_basename(cmd))
            resolved = claude_hook_bridge.resolve_command(cmd, root)
            tokens = [t.strip("\"'") for t in resolved.split()]
            script_tok = next((t for t in tokens if t.endswith((".py", ".sh"))), None)
            if script_tok and not Path(script_tok).is_file() and not (root / script_tok).is_file():
                problems.append(f".claude/settings.json ({event}) points at missing script: {script_tok}")

    hooks_dir = root / ".claude" / "hooks"
    if hooks_dir.is_dir():
        for py in sorted(hooks_dir.glob("*.py")):
            if py.name.startswith("_"):
                continue
            if py.name not in wired_basenames:
                problems.append(f".claude/hooks/{py.name} is not wired in .claude/settings.json")

    cursor_hooks_path = root / ".cursor" / "hooks.json"
    if not cursor_hooks_path.is_file():
        problems.append(".cursor/hooks.json missing")
    else:
        try:
            c_hooks = (json.loads(cursor_hooks_path.read_text(encoding="utf-8")).get("hooks") or {})
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f".cursor/hooks.json unreadable: {exc}")
            c_hooks = {}
        all_cursor_cmds = {
            str(entry.get("command") or "")
            for entries in c_hooks.values()
            if isinstance(entries, list)
            for entry in entries
            if isinstance(entry, dict)
        }
        for ev in claude_hook_bridge.REQUIRED_CURSOR_BRIDGE_EVENTS:
            ev_cmds = [
                str(e.get("command") or "")
                for e in (c_hooks.get(ev) or [])
                if isinstance(e, dict)
            ]
            if not any("claude_bridge.py" in c for c in ev_cmds):
                problems.append(f".cursor/hooks.json ({ev}) does not wire .cursor/hooks/claude_bridge.py")
        for (_, claude_script), replacement in claude_hook_bridge.SUPERSEDED_IN_CURSOR.items():
            if not any(replacement in c for c in all_cursor_cmds):
                problems.append(
                    f"SUPERSEDED_IN_CURSOR skips {claude_script}, but replacement {replacement} is missing from .cursor/hooks.json"
                )

    codex_candidates = [p for p in (root / ".codex" / "hooks.json", root / ".codex" / "hooks.json.example") if p.is_file()]
    if not codex_candidates:
        problems.append(".codex/hooks.json (or .codex/hooks.json.example) missing")
    for codex_path in codex_candidates:
        rel_name = str(codex_path.relative_to(root))
        try:
            cx_hooks = (json.loads(codex_path.read_text(encoding="utf-8")).get("hooks") or {})
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{rel_name} unreadable: {exc}")
            continue
        for ev in claude_hook_bridge.REQUIRED_CODEX_BRIDGE_EVENTS:
            ev_cmds = [
                str(h.get("command") or "")
                for group in (cx_hooks.get(ev) or [])
                if isinstance(group, dict)
                for h in (group.get("hooks") or [])
                if isinstance(h, dict)
            ]
            if not any("claude_bridge.py" in c for c in ev_cmds):
                problems.append(f"{rel_name} ({ev}) does not wire .codex/hooks/claude_bridge.py")

    opencode_plugin = root / ".opencode" / "plugins" / "claude-hooks-bridge.ts"
    if opencode_plugin.is_file():
        text = opencode_plugin.read_text(encoding="utf-8", errors="replace")
        if "settings.json" not in text:
            problems.append(".opencode/plugins/claude-hooks-bridge.ts does not read .claude/settings.json")

    return problems


def agent_report(root: Path) -> tuple[dict[str, list[str]], list[str]]:
    """Return ({editor: [missing agent names]}, [cursor model problems])."""
    claude = sorted(p.stem for p in (root / ".claude" / "agents").glob("*.md"))
    codex = {p.stem for p in (root / ".codex" / "agents").glob("*.toml")}
    cursor = {p.stem for p in (root / ".cursor" / "agents").glob("*.md")}
    missing = {
        "codex": [n for n in claude if n not in codex],
        "cursor": [n for n in claude if n not in cursor],
    }
    model_problems: list[str] = []
    try:
        models = render_cursor_agents.load_model_map(root)
    except (OSError, SystemExit, json.JSONDecodeError) as exc:
        return missing, [f"routes.json cursor_models unreadable: {exc}"]
    for name in claude:
        src = root / ".claude" / "agents" / f"{name}.md"
        tier = render_cursor_agents.split_frontmatter(src.read_text(encoding="utf-8"))[0].get("model", "inherit")
        want = models.get(tier)
        if want is None:
            model_problems.append(f"{name}: Claude model '{tier}' has no cursor_models entry")
            continue
        dst = root / ".cursor" / "agents" / f"{name}.md"
        if not dst.is_file():
            continue
        got = render_cursor_agents.split_frontmatter(dst.read_text(encoding="utf-8"))[0].get("model", "inherit")
        if got != want:
            model_problems.append(f"{name}: Cursor model '{got}', routes.json maps '{tier}' to '{want}'")
    return missing, model_problems


def codex_models_pinned(root: Path) -> tuple[int, int]:
    files = list((root / ".codex" / "agents").glob("*.toml"))
    pinned = sum(1 for p in files if re.search(r"^model\s*=", p.read_text(encoding="utf-8"), re.M))
    return pinned, len(files)


def load_results(root: Path) -> dict:
    path = root / RESULTS_PATH
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def main(argv: list[str]) -> int:
    strict = "--strict" in argv
    args = [a for a in argv if a != "--strict"]
    root = Path(args[0]).resolve() if args else Path.cwd()

    failures: list[str] = []
    files = missing_files(root)
    failures += [f"missing {f}" for f in files]
    failures += rule_problems(root)
    failures += hook_parity_problems(root)
    missing_agents, model_problems = agent_report(root)
    for editor, names in missing_agents.items():
        failures += [f"{editor} agent missing: {n}" for n in names]
    failures += model_problems

    n_agents = len(list((root / ".claude" / "agents").glob("*.md")))
    pinned, n_codex = codex_models_pinned(root)
    print(f"root: {root}")
    print(f"routers={len(ROUTERS)} claude_agents={n_agents} "
          f"cursor_agents_missing={len(missing_agents['cursor'])} "
          f"codex_agents_missing={len(missing_agents['codex'])} "
          f"cursor_model_mismatches={len(model_problems)}")
    print(f"codex agent models pinned: {pinned} of {n_codex} (Codex inherits the session model when unset)")
    print("vscode: no subagents and no hooks; the instruction file states the gates")
    for f in failures:
        print(f"FAIL {f}")
    print(f"FILES {'PASS' if not failures else 'FAIL'} ({len(failures)} problem(s))")

    results = load_results(root)
    run_pass = 0
    total = 0
    print("Fresh-chat tests (recorded in state/ide-parity/fresh-chat-results.json):")
    for editor, tests in FRESH_CHAT_TESTS.items():
        for test in tests:
            total += 1
            rec = (results.get(editor) or {}).get(test) or {}
            result = str(rec.get("result", "")).lower()
            if result == "pass":
                run_pass += 1
                print(f"  {editor:7} {test:24} PASS {rec.get('date', '?')} {rec.get('evidence', '')}".rstrip())
            elif result == "fail":
                print(f"  {editor:7} {test:24} FAIL {rec.get('date', '?')} {rec.get('evidence', '')}".rstrip())
            else:
                print(f"  {editor:7} {test:24} NOT RUN")
    proven = run_pass == total
    print(f"PARITY {'PROVEN' if proven and not failures else 'NOT PROVEN'}: "
          f"{run_pass} of {total} fresh-chat tests passed. A FILES PASS alone is not parity.")
    if failures:
        return 1
    if strict and not proven:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
