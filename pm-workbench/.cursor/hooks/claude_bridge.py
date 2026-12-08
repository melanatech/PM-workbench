#!/usr/bin/env python3
"""Cursor hook entrypoint that runs `.claude/settings.json` hooks via `scripts/claude_hook_bridge.py`."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import claude_hook_bridge  # noqa: E402

if __name__ == "__main__":
    sys.exit(claude_hook_bridge.main(["--mode", "cursor"], script_file=__file__))
