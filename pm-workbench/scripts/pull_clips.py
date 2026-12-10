#!/usr/bin/env python3
"""Move clips saved by the Workbench Clipper (Downloads/pm-workbench-inbox/<category>/*)
into <live-root>/inbox/<category>/. Cross-platform (macOS, Windows, Linux). Idempotent.

Chrome extensions cannot write outside the browser Downloads folder. This script is the
bridge into the live workspace.

Preferred path (no Full Disk Access): run from Claude Code via `/capture process-inbox`
(step 0) or ask Claude / Terminal to run `python3 scripts/pull_clips.py`. That uses your
interactive session's access to Downloads.

WSL2: Chrome or Edge on Windows saves clips to C:\\Users\\<you>\\Downloads, which WSL2 mounts at
/mnt/c/Users/<you>/Downloads. This script also looks there (read-only listing) when it runs under WSL2.

Optional: scripts/install_clip_watcher.sh (LaunchAgent). On macOS the background job often
needs Full Disk Access for /usr/bin/python3 — only install that if you want auto-move
without opening Claude.

Live root resolution (first match):
  1. --root / path argument
  2. PM_LIVE_ROOT environment variable
  3. ~/.pm-workbench/live-root (one-line path written by create_live_workspace.py)
  4. directory containing this script's parent (the workspace this script lives in)
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys

CATEGORIES = (
    "discovery",
    "competitive",
    "meetings",
    "slack",
    "metrics",
    "documents",
    "captures",
    "walkthroughs",
)

# Meetings are transcript text only — do not pull leftover viewport PNGs into inbox.
SKIP_PNG_CATEGORIES = frozenset({"meetings"})

# Never move browser/OS junk. Everything else under a category folder is a clip —
# board CSVs, PDFs, docs — not only .md (that filter left documents stuck in Downloads).
SKIP_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
SKIP_SUFFIXES = (".crdownload", ".tmp", ".partial", ".download")


def _should_skip_name(name: str) -> bool:
    if name in SKIP_NAMES or name.startswith("."):
        return True
    lower = name.lower()
    return any(lower.endswith(suf) for suf in SKIP_SUFFIXES)


WSL_USERS_ROOT = "/mnt/c/Users"
# Windows profile folders that are not a person's account.
WSL_SKIP_USERS = frozenset({"public", "default", "default user", "all users"})


def is_wsl(environ=None, proc_version_path="/proc/version"):
    """True under WSL2: WSL_DISTRO_NAME is set, or /proc/version names Microsoft."""
    env = os.environ if environ is None else environ
    if env.get("WSL_DISTRO_NAME"):
        return True
    try:
        with open(proc_version_path, encoding="utf-8", errors="ignore") as handle:
            return "microsoft" in handle.read().lower()
    except OSError:
        return False


def wsl_windows_download_sources(users_root=WSL_USERS_ROOT):
    """Read-only discovery of <users_root>/<winuser>/Downloads/pm-workbench-inbox.

    Chrome and Edge on Windows save clips under the Windows user's Downloads folder,
    which WSL2 mounts under /mnt/c/Users. Only lists directory names; never writes.
    """
    try:
        names = sorted(os.listdir(users_root))
    except OSError:
        return []
    sources = []
    for name in names:
        if name.lower() in WSL_SKIP_USERS:
            continue
        downloads = os.path.join(users_root, name, "Downloads")
        if os.path.isdir(downloads):
            sources.append(os.path.join(downloads, "pm-workbench-inbox"))
    return sources


def clip_sources(environ=None, proc_version_path="/proc/version", users_root=WSL_USERS_ROOT):
    home = os.path.expanduser("~")
    sources = [
        os.path.join(home, "Downloads", "pm-workbench-inbox"),
        os.path.join(home, "OneDrive", "Downloads", "pm-workbench-inbox"),
    ]
    if is_wsl(environ, proc_version_path):
        sources.extend(wsl_windows_download_sources(users_root))
    return sources


def _is_ephemeral_path(path: str) -> bool:
    """True for fixture/temp dirs that must never win as the live-root marker target."""
    real = os.path.realpath(path)
    lower = real.lower().replace("\\", "/")
    base = os.path.basename(real.rstrip("/"))
    if "pm-workbench-lumenly" in lower:
        return True
    # load_fixture --isolate and similar leave …/tmp…/once
    if base in {"once", "isolate"} or base.startswith("tmpjs"):
        return True
    if "/tmp/" in lower or "/private/tmp/" in lower:
        # intentional names under /tmp are OK (e.g. /tmp/pm-live)
        if base in {"pm-live", "live"} or base.startswith("pm-live"):
            return False
        return True
    return False


def resolve_live_root(explicit=None):
    """Resolve the live workspace. Rejects missing and ephemeral (temp/fixture) paths."""
    candidates = []
    if explicit:
        candidates.append(os.path.abspath(os.path.expanduser(explicit)))
    env = os.environ.get("PM_LIVE_ROOT")
    if env:
        candidates.append(os.path.abspath(os.path.expanduser(env)))
    # Prefer cwd when it looks like a live workspace (Claude Code first folder)
    cwd = os.path.abspath(os.getcwd())
    if os.path.isdir(os.path.join(cwd, "inbox")) and (
        os.path.isdir(os.path.join(cwd, "registers")) or os.path.isdir(os.path.join(cwd, "archive"))
    ):
        candidates.append(cwd)
    marker = os.path.join(os.path.expanduser("~"), ".pm-workbench", "live-root")
    if os.path.isfile(marker):
        with open(marker, encoding="utf-8") as handle:
            lines = [ln.strip() for ln in handle if ln.strip() and not ln.strip().startswith("#")]
        if lines:
            candidates.append(os.path.abspath(os.path.expanduser(lines[0])))
    script_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates.append(script_parent)

    seen = set()
    errors = []
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        if _is_ephemeral_path(path):
            errors.append(f"skip ephemeral: {path}")
            continue
        if not os.path.isdir(path):
            errors.append(f"skip missing: {path}")
            continue
        if not os.path.isdir(os.path.join(path, "inbox")):
            # kit checkout without live data — keep looking
            errors.append(f"skip no inbox/: {path}")
            continue
        return path
    msg = (
        "Could not resolve a usable live workspace root. "
        "Pass --root ~/pm-live, or set PM_LIVE_ROOT, or fix ~/.pm-workbench/live-root "
        f"(must be a real folder with inbox/, not a /tmp fixture). Details: {'; '.join(errors)}"
    )
    raise ValueError(msg)

def _notify_macos(message: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        import subprocess
        subprocess.run(
            [
                "osascript", "-e",
                f'display notification {message!r} with title "PM Workbench clip watcher"',
            ],
            check=False,
            capture_output=True,
            timeout=5,
        )
    except Exception:
        pass


def pull_clips(live_root, *, dry_run=False):
    src = next((c for c in clip_sources() if os.path.isdir(c)), None)
    if not src:
        return 0, "no clips folder found (expected ~/Downloads/pm-workbench-inbox/, or /mnt/c/Users/<you>/Downloads/pm-workbench-inbox/ under WSL2)"

    try:
        categories = sorted(os.listdir(src))
    except PermissionError:
        msg = (
            f"macOS blocked reading {src} (PermissionError). "
            "From Claude Code or Terminal run: python3 scripts/pull_clips.py "
            "(approve the Bash prompt). Full Disk Access is only needed for the "
            "optional LaunchAgent watcher, not for this interactive pull."
        )
        _notify_macos("Blocked from Downloads — run pull_clips from Claude Code or Terminal")
        return 0, msg

    moved = []
    skipped_png = 0
    leftover = []  # files we saw but did not move (should stay empty except junk)
    for cat in categories:
        d = os.path.join(src, cat)
        if not os.path.isdir(d):
            continue
        dest_cat = cat if cat in CATEGORIES else "captures"
        dest = os.path.join(live_root, "inbox", dest_cat)
        if not dry_run:
            os.makedirs(dest, exist_ok=True)
        try:
            names = sorted(os.listdir(d))
        except PermissionError:
            msg = (
                f"macOS blocked reading {d} (PermissionError). "
                "Run python3 scripts/pull_clips.py from Claude Code or Terminal."
            )
            _notify_macos("Blocked from Downloads — run pull_clips from Claude Code or Terminal")
            return len(moved), (moved if moved else msg)

        for name in names:
            if _should_skip_name(name):
                continue
            if name.endswith(".png") and dest_cat in SKIP_PNG_CATEGORIES:
                # Drop meeting screenshots (clipper 0.3.1+ no longer writes them).
                if not dry_run:
                    try:
                        os.remove(os.path.join(d, name))
                    except OSError:
                        pass
                skipped_png += 1
                continue
            from_path = os.path.join(d, name)
            if not os.path.isfile(from_path):
                continue
            to_path = os.path.join(dest, name)
            if dry_run:
                moved.append(os.path.relpath(to_path, live_root))
                continue
            if os.path.exists(to_path):
                base, ext = os.path.splitext(name)
                n = 1
                while os.path.exists(to_path):
                    to_path = os.path.join(dest, f"{base}-{n}{ext}")
                    n += 1
            try:
                shutil.move(from_path, to_path)
                moved.append(os.path.relpath(to_path, live_root))
            except OSError as err:
                leftover.append(f"{cat}/{name} ({err})")
    if leftover and not moved:
        return 0, "could not move: " + "; ".join(leftover)
    if skipped_png and not moved:
        return 0, f"removed {skipped_png} meeting screenshot(s); no clips to move"
    return len(moved), moved


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", help="live workspace root (default: PM_LIVE_ROOT / marker / cwd / script parent)")
    parser.add_argument("--dry-run", action="store_true", help="list moves without writing")
    args = parser.parse_args(argv)

    try:
        root = resolve_live_root(args.root)
    except ValueError as err:
        print(str(err), file=sys.stderr)
        return 2
    count, detail = pull_clips(root, dry_run=args.dry_run)
    if isinstance(detail, str):
        print(detail, file=sys.stderr if "PermissionError" in detail or "blocked" in detail.lower() else sys.stdout)
        return 2 if "PermissionError" in detail or "blocked" in detail.lower() else 0
    for rel in detail:
        print("  +", rel)
    prefix = "would move" if args.dry_run else "moved"
    print(f"{prefix} {count} clip(s) into {root}/inbox/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
