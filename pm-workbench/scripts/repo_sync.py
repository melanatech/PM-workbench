#!/usr/bin/env python3
"""Fast-forward the clones in repos/ so code reads start from current code.

Nothing refreshed these copies, so a chat read November code in December. This fetches each real clone and
fast-forwards it when that cannot lose work. It never touches a symlink (those point at someone's own working
copy), a clone with tracked changes, a clone with commits ahead of its upstream, a detached HEAD, or a branch
with no upstream. Nothing is pushed. Fails open: offline or a failed fetch is reported, never raised.

    python3 scripts/repo_sync.py --root <live> [--only NAME] [--quiet]

Writes state/repo-sync.json. With --quiet it prints only what changed or failed, so a session start stays quiet.
After a clone moves it regenerates reference/repo-map.md through scripts/repo_profile.py when that script exists.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

FETCH_TIMEOUT = 40


def git(repo, *args, timeout=FETCH_TIMEOUT):
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    env.setdefault("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -o ConnectTimeout=8")
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=timeout, env=env)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 124, "", str(exc)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def head(repo):
    _, sha, _ = git(repo, "rev-parse", "--short", "HEAD")
    _, day, _ = git(repo, "log", "-1", "--format=%cd", "--date=short")
    return sha, day


def sync_one(path):
    path = Path(path)
    r = {"repo": path.name, "status": "", "behind": 0, "before": "", "after": "", "date": ""}
    if path.is_symlink():
        r["status"] = "skipped-symlink"
        return r
    if not (path / ".git").exists():
        r["status"] = "skipped-not-git"
        return r
    r["before"], r["date"] = head(path)
    r["after"] = r["before"]
    if git(path, "symbolic-ref", "--short", "HEAD")[0] != 0:
        r["status"] = "skipped-detached"
        return r
    if git(path, "rev-parse", "--abbrev-ref", "@{u}")[0] != 0:
        r["status"] = "skipped-no-upstream"
        return r
    _, dirty, _ = git(path, "status", "--porcelain", "--untracked-files=no")
    if dirty:
        r["status"] = "skipped-local-changes"
        return r
    _, ahead, _ = git(path, "rev-list", "--count", "@{u}..HEAD")
    if ahead not in ("", "0"):
        r["status"] = "skipped-ahead"
        return r
    rc, _, _ = git(path, "fetch", "--quiet", "origin")
    if rc != 0:
        r["status"] = "fetch-failed"
        return r
    _, behind, _ = git(path, "rev-list", "--count", "HEAD..@{u}")
    r["behind"] = int(behind or 0)
    if r["behind"] == 0:
        r["status"] = "up-to-date"
        return r
    rc, _, _ = git(path, "merge", "--ff-only", "--quiet", "@{u}")
    if rc != 0:
        r["status"] = "ff-failed"
        return r
    r["after"], r["date"] = head(path)
    r["status"] = "updated"
    return r


def line(r):
    if r["status"] == "updated":
        return "%s: %d commits pulled (%s to %s, now %s)" % (r["repo"], r["behind"], r["before"], r["after"], r["date"])
    if r["status"] == "up-to-date":
        return "%s: up to date (%s, %s)" % (r["repo"], r["after"], r["date"])
    return "%s: not updated (%s; still %s, %s)" % (r["repo"], r["status"], r["before"], r["date"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    ap.add_argument("--only", default="")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    root = Path(args.root)
    repos = root / "repos"
    if not repos.is_dir():
        return 0
    paths = [p for p in sorted(repos.iterdir()) if p.is_dir() or p.is_symlink()]
    if args.only:
        paths = [p for p in paths if p.name == args.only]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(sync_one, paths))
    state = root / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "repo-sync.json").write_text(json.dumps(
        {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "repos": results}, indent=2) + "\n", encoding="utf-8")
    for r in results:
        loud = r["status"] in ("updated", "fetch-failed", "ff-failed", "skipped-local-changes", "skipped-ahead")
        if loud or (not args.quiet and r["status"] != "skipped-symlink"):
            print(line(r))
    profile = Path(__file__).resolve().parent / "repo_profile.py"
    if profile.is_file() and any(r["status"] == "updated" for r in results):
        try:
            subprocess.run([sys.executable, str(profile), "--root", str(root)], capture_output=True, timeout=120)
        except (subprocess.TimeoutExpired, OSError):
            pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # fail open
        sys.stderr.write("[workbench] repo_sync skipped: %s\n" % exc)
        sys.exit(0)
