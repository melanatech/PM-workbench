#!/usr/bin/env python3
"""Shim: the gate library now lives in scripts/gates/common.py; the hooks here keep `from _common import ...`."""
import importlib.util as _u
import sys as _s
from pathlib import Path as _P

_here = _P(__file__).resolve().parent
_lib = _u.spec_from_file_location("_pmw_gates_common", _here.parents[1] / "scripts" / "gates" / "common.py")
_mod = _u.module_from_spec(_lib)
_s.modules["_pmw_gates_common"] = _mod
_lib.loader.exec_module(_mod)
_mod.DEFAULT_ROOT = _here.parents[1]  # the workspace this hook folder sits in, as before the move
_mod.STATE_DIR = _mod.DEFAULT_ROOT / "state" / "hooks"
_mod.STATUS_PATH, _mod.LOG_PATH = _mod.STATE_DIR / "gate-status.json", _mod.STATE_DIR / "hook-log.jsonl"
globals().update({_k: _v for _k, _v in vars(_mod).items() if not _k.startswith("__")})
