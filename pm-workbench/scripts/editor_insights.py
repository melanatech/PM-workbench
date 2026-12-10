#!/usr/bin/env python3
"""Refresh each editor's own insights report, monthly, so the usage review always has fresh session judgments.

- Claude Code: runs `claude -p /insights` (headless works; it writes ~/.claude/usage-data/report-*.html and per-session
  judgments in ~/.claude/usage-data/facets/). Costs about $1.50 on a month of sessions at list price.
- Codex: runs the community tool `codex-session-insights` (github.com, `npx codex-session-insights`), which reads
  local Codex session rollouts and writes an HTML and JSON report much like Claude Code's /insights. If a Codex
  automation already wrote this month's report, it is used as is.
- Cursor: no insights report exists; the usage review reads Cursor agent transcripts directly.

Each report is copied into the workspace (outputs/usage/<date>-claude-insights.html, -codex-insights.html and
state/usage-review/<date>-codex-insights.json) so the review can link it.

  python3 scripts/editor_insights.py                 # both editors, skip one that already ran this month
  python3 scripts/editor_insights.py --only claude   # or --only codex
  python3 scripts/editor_insights.py --force          # run even if this month's report exists
  python3 scripts/editor_insights.py --dry-run        # print the commands
Exit 1 when every editor that was attempted failed.

Extra monthly jobs: reference/context/monthly-jobs.json (copy reference/context/monthly-jobs.example.json) is a list
of {"name": ..., "command": ...}. Each command runs from the workspace after the Claude and Codex steps, unless
--only is given. A job that fails prints one line and does not change the exit code. This is how a company layer
adds a monthly step without editing the kit's job list.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

# The live workspace, not the kit: scripts/ is a symlink into the kit, so __file__ resolves there. Use the working
# directory (run_scheduled.py runs jobs from the live workspace) or --root.
ROOT = Path(os.environ.get("PM_LIVE_ROOT") or os.getcwd())
HOME = Path(os.path.expanduser("~"))


def month_key(now: dt.datetime) -> str:
    return now.strftime("%Y-%m")


def newest(paths):
    paths = [p for p in paths if p.exists()]
    return max(paths, key=lambda p: p.stat().st_mtime) if paths else None


def copy_in(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)


def claude(now: dt.datetime, force: bool, dry: bool) -> tuple[bool, str]:
    data = HOME / ".claude" / "usage-data"
    latest = newest(list(data.glob("report-*.html")))
    if latest and not force and dt.datetime.fromtimestamp(latest.stat().st_mtime).strftime("%Y-%m") == month_key(now):
        copy_in(latest, ROOT / "outputs" / "usage" / f"{now:%Y-%m-%d}-claude-insights.html")
        return True, f"claude: this month's report already exists ({latest.name})"
    binary = shutil.which("claude") or os.environ.get("CLAUDE_BIN") or "claude"
    cmd = [binary, "-p", "/insights", "--output-format", "text", "--max-turns", "3"]
    if dry:
        return True, "claude: " + " ".join(cmd)
    try:
        run = subprocess.run(cmd, cwd=str(HOME), capture_output=True, text=True, timeout=1800, stdin=subprocess.DEVNULL,
                             env={**os.environ, "SESSION_MEMORY_INTERNAL": "1"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"claude: /insights did not finish ({exc})"
    fresh = newest(list(data.glob("report-*.html")))
    if not fresh or (latest and fresh.stat().st_mtime <= latest.stat().st_mtime):
        return False, f"claude: /insights wrote no new report (exit {run.returncode}). {(run.stdout or run.stderr)[-200:]}"
    copy_in(fresh, ROOT / "outputs" / "usage" / f"{now:%Y-%m-%d}-claude-insights.html")
    return True, f"claude: wrote {fresh.name}"


def codex(now: dt.datetime, force: bool, dry: bool) -> tuple[bool, str]:
    reports = HOME / ".codex" / "usage-data" / "session-insights"
    target = reports / month_key(now)
    if not force and (target / "report.json").exists():
        ok = True
        note = f"codex: this month's report already exists ({target})"
    else:
        runner = HOME / ".codex" / "session-insights" / "run-monthly.sh"
        if runner.exists():
            cmd = ["/bin/sh", str(runner)]
        else:
            npx = shutil.which("npx") or "npx"
            cmd = [npx, "-y", "codex-session-insights", "--days", "30", "--yes", "--no-open", "--out-dir", str(target)]
        if dry:
            return True, "codex: " + " ".join(cmd)
        if not (HOME / ".codex").exists():
            return False, "codex: no ~/.codex folder; Codex is not installed here"
        try:
            run = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"codex: insights did not finish ({exc})"
        ok = (target / "report.json").exists()
        note = f"codex: {'wrote' if ok else 'failed to write'} {target} (exit {run.returncode})"
        if not ok:
            return False, note + f". {(run.stderr or run.stdout)[-200:]}"
    for name, sub, suffix in (("report.html", "outputs/usage", ".html"), ("report.json", "state/usage-review", ".json")):
        if (target / name).exists():
            copy_in(target / name, ROOT / sub / f"{now:%Y-%m-%d}-codex-insights{suffix}")
    return ok, note


MONTHLY_JOBS = Path("reference") / "context" / "monthly-jobs.json"


def load_monthly_jobs() -> tuple[list[dict], str]:
    """The extra monthly jobs the workspace names: a JSON list of {"name": ..., "command": ...}. No file is no jobs."""
    path = ROOT / MONTHLY_JOBS
    if not path.is_file():
        return [], ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return [], f"monthly jobs: {MONTHLY_JOBS.as_posix()} is not valid JSON ({exc}); none run"
    if isinstance(data, dict):
        data = data.get("jobs", [])
    jobs = [job for job in data if isinstance(job, dict) and job.get("name") and job.get("command")] if isinstance(data, list) else []
    return jobs, ""


def monthly_jobs(dry: bool) -> list[str]:
    """Run each configured job after the editor steps. A failing job prints its line and never fails the run."""
    jobs, problem = load_monthly_jobs()
    notes = [problem] if problem else []
    for job in jobs:
        name, command = str(job["name"]), str(job["command"])
        try:
            argv = shlex.split(command)
        except ValueError as exc:
            notes.append(f"monthly job {name}: failed, the command does not parse ({exc})")
            continue
        if dry:
            notes.append(f"monthly job {name}: {command}")
            continue
        try:
            run = subprocess.run(argv, cwd=str(ROOT), capture_output=True, text=True, timeout=1800, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired) as exc:
            notes.append(f"monthly job {name}: failed ({exc})")
            continue
        detail = (run.stdout or run.stderr).strip().splitlines()
        tail = f" {detail[-1][:200]}" if detail else ""
        notes.append(f"monthly job {name}: {'ok' if run.returncode == 0 else f'failed (exit {run.returncode})'}.{tail}")
    return notes


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", choices=("claude", "codex"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--root", help="live workspace (default: the working directory)")
    args = ap.parse_args(argv)
    global ROOT
    if args.root:
        ROOT = Path(args.root).expanduser()
    now = dt.datetime.now()
    results = []
    for name, fn in (("claude", claude), ("codex", codex)):
        if args.only and args.only != name:
            continue
        ok, note = fn(now, args.force, args.dry_run)
        results.append(ok)
        print(note)
    if not args.only:
        for note in monthly_jobs(args.dry_run):
            print(note)
    return 0 if any(results) else 1


if __name__ == "__main__":
    sys.exit(main())
