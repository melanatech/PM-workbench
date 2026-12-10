#!/usr/bin/env python3
"""PostToolUse: an edit to a kit file must not name a person, company, project, or internal system.

Resolves symlinks, so an edit made through a live workspace that links `.claude/`,
`scripts/`, or `tests/` into the kit is checked too. Files outside the kit repo,
and gitignored local files, are skipped. Terms: `scripts/check_kit_generic.py`.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _common import payload, block, root, warn

KIT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(KIT / "scripts"))

PARITY_WATCH_SUFFIXES = (
    ".claude/settings.json",
    ".claude/settings.full.json",
    ".claude/settings.core.json",
    ".cursor/hooks.json",
    ".codex/hooks.json",
    ".codex/hooks.json.example",
    ".opencode/plugins/claude-hooks-bridge.ts",
    ".cursor/rules/workbench.mdc",
)

try:
    import check_ide_parity as cip
    import check_kit_generic as ckg

    p = payload()
    ti = p.get("tool_input", {}) or {}
    path = ti.get("file_path") or ti.get("path") or ""
    if not path:
        sys.exit(0)
    raw_path = Path(path)
    full = raw_path.resolve()
    posix_raw = raw_path.as_posix()
    posix_full = full.as_posix()
    if (
        any(posix_raw.endswith(s) or posix_full.endswith(s) for s in PARITY_WATCH_SUFFIXES)
        or "/.claude/hooks/" in posix_full
        or "/.cursor/hooks/" in posix_full
        or "/.codex/hooks/" in posix_full
    ):
        ws = Path(root()).resolve()
        parity_issues = cip.hook_parity_problems(ws) + cip.rule_problems(ws)
        if ws != KIT and (KIT / ".claude" / "settings.json").is_file():
            parity_issues += [f"kit: {m}" for m in (cip.hook_parity_problems(KIT) + cip.rule_problems(KIT)) if f"kit: {m}" not in parity_issues]
        if parity_issues:
            block(
                "IDE hook parity check failed (every Claude hook must stay bridged to the other editors that are installed):\n"
                + "\n".join("  - " + m for m in parity_issues[:20])
            )
    if not ckg.in_kit(full) or not full.is_file():
        sys.exit(0)
    import subprocess
    ignored = subprocess.run(["git", "check-ignore", "-q", str(full)], cwd=ckg.REPO).returncode == 0
    if ignored:
        sys.exit(0)
    hits = ckg.scan([full])
    if hits:
        block(
            "This edit puts specific context into the public kit:\n"
            + "\n".join("  " + h for h in hits[:20])
            + "\n" + ckg.FIX
        )
except SystemExit:
    raise
except Exception as e:  # fail open
    warn(f"check_kit_generic: {e}")
