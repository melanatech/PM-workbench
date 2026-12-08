#!/usr/bin/env python3
"""beforeShellExecution: refuse chained heredocs and shell writes into gated deliverable folders.

1. A heredoc joined to another command with && or || raises an Allow card even when every
   program is allowlisted. Deny it with the fix so the agent re-sends a clean call.
2. Gated deliverable folders (`drafts/`, `roadmap/`, and human-facing `outputs/` folders
   from `scripts/job_card.py`) must be edited with `Write` or `StrReplace` so `check_job_card`,
   `check_voice`, `writing_gate`, and `after_file_edit` run on every change. Shell redirects,
   `tee`, `sed -i`, `cp`/`mv`, or inline interpreter writes targeting those folders are denied.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import emit, log_decision, project_root, read_stdin_json, rel_to_root  # noqa: E402

HEREDOC = re.compile(r"<<-?\s*['\"]?\w+")
CHAINED = re.compile(r"(&&|\|\|)[^\n]*<<-?\s*['\"]?\w+|(&&|\|\|)\s*\\?\n[^\n]*<<-?\s*['\"]?\w+")
HEREDOC_BODY = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?:\n|$)", re.S)
CHAIN_SPLIT = re.compile(r"&&|\|\||;|\n")

DEFAULT_GATED_PREFIXES = (
    "outputs/external/",
    "outputs/strategy/",
    "outputs/todo-drafts/",
    "outputs/roadmap-grooming/",
    "outputs/prds/",
    "outputs/launches/",
    "outputs/experiments/",
    "outputs/working/",
    "drafts/",
    "roadmap/",
)
EXEMPT_OUTPUT_PREFIXES = ("outputs/monthly/", "outputs/usage/", "outputs/daily/")

REDIRECT_TARGET = re.compile(r"(?:^|[^0-9&])(?:[12]?>>?|[12]?>\||&>>?)\s*([^\s;|&<>]+)")
INLINE_WRITE_CODE = re.compile(
    r"\b(?:write_text|write_bytes|writeFileSync|writeFile|appendFileSync|shutil\.(?:copy|move))\b"
    r"|open\s*\([^)]*,\s*['\"][wax+]",
)


def _gated_prefixes(root: Path) -> tuple[str, ...]:
    scripts_dir = root / "scripts"
    if (scripts_dir / "job_card.py").is_file():
        if str(scripts_dir) not in sys.path:
            sys.path.insert(0, str(scripts_dir))
        try:
            import job_card  # noqa: E402

            return tuple(job_card.GATED_PREFIXES)
        except Exception:
            pass
    return DEFAULT_GATED_PREFIXES


def _is_gated_path(raw: str, root: Path, cwd: Path, prefixes: tuple[str, ...]) -> str | None:
    cleaned = raw.strip().strip("\"'`(),")
    if not cleaned or cleaned.startswith(("-", "&", "/dev/")):
        return None
    cand = Path(cleaned) if os.path.isabs(cleaned) else (cwd / cleaned)
    try:
        resolved = cand.resolve()
    except OSError:
        resolved = cand
    rel = rel_to_root(resolved, root).replace("\\", "/")
    if rel.startswith("../") or rel == "state/job-card.md" or rel.startswith(EXEMPT_OUTPUT_PREFIXES):
        return None
    if rel.startswith(prefixes) or any(rel == p.rstrip("/") for p in prefixes):
        return rel
    return None


def _safe_split(segment: str) -> list[str]:
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def detect_gated_shell_write(command: str, root: Path, cwd: Path | None = None) -> str | None:
    """Return the relative gated path if `command` writes into a gated folder, else None."""
    if not command or not command.strip():
        return None
    work_cwd = cwd or root
    prefixes = _gated_prefixes(root)

    stripped = HEREDOC_BODY.sub("\n", command)

    # 1. Shell redirections (> / >> / >| / &>) targeting a gated path.
    for match in REDIRECT_TARGET.finditer(stripped):
        hit = _is_gated_path(match.group(1), root, work_cwd, prefixes)
        if hit:
            return hit

    # 2. Command stages: tee, sed -i / perl -i, cp / mv / install / rsync, dd of=...
    for chain in CHAIN_SPLIT.split(stripped):
        for stage in chain.split("|"):
            tokens = _safe_split(stage)
            while tokens and re.match(r"^[A-Za-z_]\w*=", tokens[0]):
                tokens = tokens[1:]
            if not tokens:
                continue
            prog = os.path.basename(tokens[0])
            args = tokens[1:]
            if prog == "cd" and args:
                next_dir = Path(args[0]) if os.path.isabs(args[0]) else (work_cwd / args[0])
                work_cwd = next_dir
                continue
            if prog == "tee":
                for a in args:
                    if not a.startswith("-"):
                        hit = _is_gated_path(a, root, work_cwd, prefixes)
                        if hit:
                            return hit
            elif prog in ("sed", "perl") and any(a == "-i" or a.startswith("-i") for a in args):
                for a in args:
                    if not a.startswith("-"):
                        hit = _is_gated_path(a, root, work_cwd, prefixes)
                        if hit:
                            return hit
            elif prog in ("cp", "mv", "install", "rsync"):
                non_flags = [a for a in args if not a.startswith("-")]
                if len(non_flags) >= 2:
                    hit = _is_gated_path(non_flags[-1], root, work_cwd, prefixes)
                    if hit:
                        return hit
            elif prog == "dd":
                for a in args:
                    if a.startswith("of="):
                        hit = _is_gated_path(a[3:], root, work_cwd, prefixes)
                        if hit:
                            return hit

    # 3. Inline interpreter scripts (python/python3 -c or heredoc to python/node/ruby) that write a gated path.
    if INLINE_WRITE_CODE.search(command):
        if re.search(r"\b(?:python3?|node|ruby)\b(?:\s+-\w+)*\s+(?:-c\b|<<|-)", command):
            for p in prefixes:
                m = re.search(r"([A-Za-z0-9_./-]*" + re.escape(p) + r"[A-Za-z0-9_./-]*)", command)
                if m:
                    hit = _is_gated_path(m.group(1), root, work_cwd, prefixes)
                    if hit:
                        return hit
    return None


def main() -> int:
    payload = read_stdin_json()
    command = payload.get("command") or ""
    root = project_root(payload)
    raw_cwd = payload.get("cwd") or payload.get("working_directory")
    cwd = Path(str(raw_cwd)) if raw_cwd else root

    if CHAINED.search(command):
        log_decision(
            root,
            {"hook": "beforeShellExecution", "decision": "deny", "reason": "heredoc chained with &&/||"},
        )
        emit(
            {
                "permission": "deny",
                "user_message": "Blocked a heredoc chained with && (it raises an Allow card).",
                "agent_message": (
                    "Do not chain a heredoc with && or ||. Put the heredoc in its own shell call "
                    "(no && before it), or write the script with the Write tool and run it in a "
                    "separate call. Re-send the command in that shape."
                ),
            }
        )
        return 0

    gated_hit = detect_gated_shell_write(command, root, cwd=cwd)
    if gated_hit:
        log_decision(
            root,
            {"hook": "beforeShellExecution", "decision": "deny", "reason": "gated_folder_write", "path": gated_hit},
        )
        emit(
            {
                "permission": "deny",
                "user_message": f"Blocked Shell write to gated path `{gated_hit}` (use Write or StrReplace).",
                "agent_message": (
                    f"Do not write or modify `{gated_hit}` via Shell. Use the `Write` or `StrReplace` tool "
                    "so workbench file gates (`check_job_card`, `check_voice`, `writing_gate`, `after_file_edit`) "
                    "run on the change."
                ),
            }
        )
        return 0

    emit({})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
