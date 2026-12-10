#!/usr/bin/env python3
"""Gate a page before it goes to an internal site, and record its link afterwards. It never publishes.

  python3 scripts/publish_internal.py check <page.html> [--root <live>] [--ledger <ledger.md>]
                                       [--previous <old.html> | --git <ref>]
  python3 scripts/publish_internal.py record <url> <source file> [--root <live>] [--name <name>] [--section <name>]

A team's publish skill (for example the Builders Hub skill) does the publishing: it sends one local HTML file to
the site and prints the page URL. This script is the part around it. It does not clone anything, send anything or
call the site.

check runs four gates on the page and prints PASS, FAIL or SKIP for each. Exit 0 when none failed.
  1. Number consistency (scripts/check_number_consistency.py) when the page's visible text has figures. The ledger
     is --ledger, or <page stem>-number-ledger.md next to the page. Figures with no ledger fail.
  2. Voice (scripts/voice_check.py), which skips a file that is not a human-facing output by its own rule.
  3. External readiness: workspace-only labels (register ids, workspace paths, internal tags, aliases that cannot
     leave the workspace). This is the mechanical half; the external-readiness-reviewer subagent is the judged half
     and is dispatched by the workflow, not here.
  4. Design preserved (scripts/check_design_preserved.py) against --previous or --git <ref>. A first publish has no
     earlier copy, so this gate skips.

record writes the URL into reference/links.csv (link_id,name,category,url,source_system,what_it_is,last_verified,
notes) and a line in <source stem>.hub-link.txt next to the source file. The same URL again updates its row.

Neither command runs from a scheduled run (PM_SCHEDULED_TASK is set by scripts/run_scheduled.py): both exit 1.
Exit 2 is a usage error.
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import subprocess
import sys
from datetime import date
from pathlib import Path

KIT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = Path(__file__).resolve().parent
HOOKS = KIT_ROOT / ".claude" / "hooks"
for folder in (SCRIPTS, HOOKS):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

LINK_COLUMNS = ["link_id", "name", "category", "url", "source_system", "what_it_is", "last_verified", "notes"]
SOURCE_SYSTEM = "builders-hub"
SCHEDULED_MARKER = "PM_SCHEDULED_TASK"
LINK_ID_RE = re.compile(r"^L(\d+)$")
NOT_A_GATE_RESULT = "neither a pass nor a fail"


def _run(args: list[str]) -> tuple[int, str]:
    done = subprocess.run([sys.executable, *args], capture_output=True, text=True)
    return done.returncode, (done.stdout + done.stderr).strip()


def _tail(output: str, lines: int = 12) -> str:
    kept = output.splitlines()[-lines:]
    return "\n".join("    " + line for line in kept)


def gate_numbers(page: Path, ledger: Path | None) -> tuple[str, str]:
    import check_number_consistency as numbers

    figures = numbers._extract(numbers._artifact_text(page))
    if not figures:
        return "SKIP", "no figures in the page text"
    ledger = ledger or page.with_name(page.stem + "-number-ledger.md")
    if not ledger.is_file():
        return "FAIL", f"the page has {len(figures)} figures and no ledger at {ledger}; build the number ledger first"
    code, output = _run([str(SCRIPTS / "check_number_consistency.py"), "--ledger", str(ledger), str(page)])
    if code == 0:
        return "PASS", f"{len(figures)} figures traced to {ledger.name}"
    return "FAIL", f"figures not traced to {ledger.name}\n{_tail(output)}"


def gate_voice(page: Path, root: Path) -> tuple[str, str]:
    code, output = _run([str(SCRIPTS / "voice_check.py"), "--root", str(root), str(page)])
    if code == 0:
        if NOT_A_GATE_RESULT in output:
            return "SKIP", output.splitlines()[0] if output else "not a human-facing file"
        return "PASS", "voice check passed"
    if code == 2:
        return "FAIL", f"the voice check did not run; do not skip it\n{_tail(output)}"
    return "FAIL", f"voice findings\n{_tail(output)}"


def gate_external(page: Path, root: Path) -> tuple[str, str]:
    try:
        import check_external_artifact as external
        import check_number_consistency as numbers
    except Exception as exc:  # the gate could not run: that is a failure, never a pass
        return "FAIL", f"external readiness did not run: {exc}"
    text = numbers._artifact_text(page)
    found = external.find_banned(text, external.load_alias_phrases(root))
    if found:
        aliases = external.load_aliases(root)
        return "FAIL", "workspace-only labels in the page\n" + "\n".join(
            "    " + external.describe_alias_hit(item, aliases) for item in found)
    return "PASS", "no workspace-only labels"


def gate_design(page: Path, previous: Path | None, git_ref: str | None) -> tuple[str, str]:
    if previous is None and not git_ref:
        return "SKIP", "no earlier copy to compare (first publish)"
    flag = ["--before", str(previous)] if previous else ["--git", git_ref]
    code, output = _run([str(SCRIPTS / "check_design_preserved.py"), str(page), *flag])
    if code == 0:
        return "PASS", output.splitlines()[0] if output else "design preserved"
    return "FAIL", f"the design changed\n{_tail(output)}"


def run_check(page: Path, root: Path, ledger: Path | None, previous: Path | None, git_ref: str | None) -> int:
    results = [
        ("number consistency", gate_numbers(page, ledger)),
        ("voice", gate_voice(page, root)),
        ("external readiness", gate_external(page, root)),
        ("design preserved", gate_design(page, previous, git_ref)),
    ]
    for name, (status, detail) in results:
        print(f"{status} {name}: {detail}")
    failed = [name for name, (status, _) in results if status == "FAIL"]
    if failed:
        print(f"NOT READY: fix {', '.join(failed)}, then run check again. Nothing was published.")
        return 1
    print("READY for the publish skill. Show the file, section, page name, new or replace, and who can sign in, "
          "then wait for the words \"publish it\".")
    return 0


def _read_links(path: Path) -> list[dict]:
    if not path.is_file() or not path.read_text(encoding="utf-8").strip():
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != LINK_COLUMNS:
            raise ValueError(f"{path} has columns {reader.fieldnames}, expected {LINK_COLUMNS}")
        return list(reader)


def _next_link_id(rows: list[dict]) -> str:
    numbers = [int(match.group(1)) for row in rows if (match := LINK_ID_RE.match(row.get("link_id", "")))]
    return f"L{(max(numbers) if numbers else 0) + 1:03d}"


def run_record(url: str, source: Path, root: Path, name: str | None, section: str | None) -> int:
    if not re.match(r"^https?://\S+$", url):
        print(f"record needs the page URL the publish skill printed, got: {url}", file=sys.stderr)
        return 2
    if not source.is_file():
        print(f"record needs the source file that was published: {source} is not a file", file=sys.stderr)
        return 2
    try:
        shown = source.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        shown = source.name
    links = root / "reference" / "links.csv"
    try:
        rows = _read_links(links)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    today = date.today().isoformat()
    notes = f"published from {shown}" + (f"; section {section}" if section else "")
    existing = next((row for row in rows if row["url"] == url), None)
    if existing:
        existing["last_verified"] = today
        existing["notes"] = notes
        action = f"updated {existing['link_id']}"
    else:
        row = {
            "link_id": _next_link_id(rows),
            "name": name or source.stem,
            "category": "other",
            "url": url,
            "source_system": SOURCE_SYSTEM,
            "what_it_is": f"Published page from {shown}",
            "last_verified": today,
            "notes": notes,
        }
        rows.append(row)
        action = f"added {row['link_id']}"
    links.parent.mkdir(parents=True, exist_ok=True)
    with links.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=LINK_COLUMNS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    note = source.with_name(source.stem + ".hub-link.txt")
    with note.open("a", encoding="utf-8") as handle:
        handle.write(f"{today} {url}\n")
    print(f"{action} in {links.relative_to(root).as_posix()}; noted in {note.name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="run the gates on a page")
    check.add_argument("page", type=Path)
    check.add_argument("--ledger", type=Path)
    earlier = check.add_mutually_exclusive_group()
    earlier.add_argument("--previous", type=Path, help="the copy that is live now")
    earlier.add_argument("--git", metavar="REF", help="the copy at this git ref")
    record = sub.add_parser("record", help="record the URL the publish skill printed")
    record.add_argument("url")
    record.add_argument("source", type=Path)
    record.add_argument("--name")
    record.add_argument("--section")
    for command in (check, record):
        command.add_argument("--root", type=Path, default=Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    args = parser.parse_args(argv)

    if os.environ.get(SCHEDULED_MARKER):
        print(f"publish_internal.py does not run from a scheduled run ({SCHEDULED_MARKER} is set). "
              "Publishing waits for the user.", file=sys.stderr)
        return 1
    root = args.root.expanduser().resolve()
    if args.command == "check":
        page = args.page if args.page.is_absolute() else Path.cwd() / args.page
        if not page.is_file() or page.suffix.lower() not in {".html", ".htm"}:
            print(f"check needs one HTML file: {args.page}", file=sys.stderr)
            return 2
        return run_check(page, root, args.ledger, args.previous, args.git)
    source = args.source if args.source.is_absolute() else Path.cwd() / args.source
    return run_record(args.url, source, root, args.name, args.section)


if __name__ == "__main__":
    sys.exit(main())
