#!/usr/bin/env python3
"""Warn when a repo named in reference/context/code-access.json is missing or sits outside the workspace.

  python3 scripts/check_workspace.py [--root <workspace>]

The code gate, the code index and the code-dive and prototype-build workflows read a repo only when it is a real
folder inside the workspace. A symlink to a checkout elsewhere is outside it, so Claude Code's workspace-scoped
tools and hooks cannot read it. For each repo under `repos` in the policy file this looks at `repos/<key>` and at
every entry in `paths` (a path relative to the workspace, or absolute). The repo is fine when any of them exists and
resolves, symlinks followed, to a place inside the workspace. Otherwise it prints one warning:

  missing   none of those paths exists
  outside   a path exists but resolves outside the workspace (a symlink, or an absolute path elsewhere)

Placeholder entries (a key with `<`) are skipped. No policy file means nothing to check. This only warns: it
exits 0 either way and changes nothing. get-started runs it after it writes the policy file.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

POLICY = Path("reference") / "context" / "code-access.json"


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root)
    except ValueError:
        return False
    return True


def repo_warnings(root: Path) -> tuple[list[str], int]:
    """(warnings, repos checked) for the policy file under ``root``."""
    root = root.resolve()
    policy_path = root / POLICY
    if not policy_path.is_file():
        return [], 0
    try:
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"WARN {POLICY.as_posix()} is not valid JSON, so no repo was checked."], 0
    repos = policy.get("repos") if isinstance(policy, dict) else None
    if not isinstance(repos, dict):
        return [], 0
    warnings: list[str] = []
    checked = 0
    for key, cfg in repos.items():
        if "<" in str(key):
            continue
        checked += 1
        raw = [Path("repos") / str(key)]
        paths = cfg.get("paths") if isinstance(cfg, dict) else None
        raw += [Path(str(item)).expanduser() for item in (paths if isinstance(paths, list) else [])
                if item and "<" not in str(item)]
        found = [(item, (item if item.is_absolute() else root / item)) for item in raw]
        existing = [(item, full) for item, full in found if os.path.lexists(full) and full.exists()]
        if any(_inside(full, root) for _, full in existing):
            continue
        if existing:
            where = ", ".join(str(item) for item, _ in existing)
            warnings.append(
                f"WARN {key}: {where} resolves outside the workspace. Make it a real folder inside the "
                f"workspace (for example develop/{key}), not a symlink to a checkout elsewhere."
            )
        else:
            where = ", ".join(str(item) for item, _ in found)
            warnings.append(
                f"WARN {key}: no folder found at {where}. Clone it there, or correct `paths` for it in "
                f"{POLICY.as_posix()}."
            )
    return warnings, checked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    args = parser.parse_args(argv)
    warnings, checked = repo_warnings(args.root.expanduser())
    if not (args.root.expanduser() / POLICY).is_file():
        print(f"{POLICY.as_posix()} not found: no repos to check.")
        return 0
    for line in warnings:
        print(line)
    if not warnings:
        print(f"ok: {checked} repo(s) in {POLICY.as_posix()} are folders inside the workspace.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
