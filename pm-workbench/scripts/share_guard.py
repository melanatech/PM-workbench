#!/usr/bin/env python3
"""Two guards for a file that will be shared: source receipts and the "not ready to share" banner. Standard library only.

Receipts. A shared readout carries the hashes of the files its numbers came from, so a reader (or the next run)
can tell whether those files changed after the readout was written. The block sits at the top of the file as a
comment, after any front matter and any banner:

  <!-- source-receipts
  outputs/analysis/2026-12-01/result.csv  sha256:3fa9c1d84b2e
  -->

  python3 scripts/share_guard.py receipts <file> --ledger <number-ledger.md>     # sources from its "## Gate sources"
  python3 scripts/share_guard.py receipts <file> --source path/a.csv --source path/b.csv
  python3 scripts/share_guard.py verify <file> [--root DIR]                       # exit 1 on a changed or missing source

Banner. A failed readiness check (the number gate, the external-readiness reviewer, a voice or link check) puts
one line first in the file, so nobody forwards a draft that did not pass:

  python3 scripts/share_guard.py mark-not-ready <file> --reason "3 numbers not traced to the ledger"
  python3 scripts/share_guard.py clear-not-ready <file>       # after the check passes
  python3 scripts/share_guard.py check <file>                 # exit 1 while the banner is there

`scripts/publish.py` refuses a draft that carries the banner. For a file with front matter the banner follows the
front matter, because the front matter has to stay first for the tools that read it. In HTML the banner is the
first element of the body.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path

MARK = "NOT READY TO SHARE"
RECEIPT_RE = re.compile(r"<!-- source-receipts\n(.*?)-->\n?", re.S)
RECEIPT_LINE_RE = re.compile(r"^(?P<path>.+?)\s+sha256:(?P<hash>[0-9a-f]{12})\s*$")
MD_BANNER_RE = re.compile(r"^> \*\*" + MARK + r":\*\*.*\n?", re.M)
HTML_BANNER_RE = re.compile(r'<div class="not-ready-banner"[^>]*>.*?</div>\n?', re.S)
FRONT_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n", re.S)
HTML_STYLE = "background:#b00020;color:#fff;padding:10px 14px;font:600 14px/1.4 sans-serif;margin:0 0 12px"


def is_html(path: Path) -> bool:
    return path.suffix.lower() in {".html", ".htm"}


def short_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def banner_line(path: Path, reason: str) -> str:
    reason = re.sub(r"\s+", " ", reason).strip().rstrip(".")
    if is_html(path):
        safe = reason.replace("&", "&amp;").replace("<", "&lt;")
        return f'<div class="not-ready-banner" style="{HTML_STYLE}">{MARK}: {safe}. Remove this line only after the check passes.</div>\n'
    return f"> **{MARK}:** {reason}. Remove this line only after the check passes.\n"


def is_marked(text: str) -> bool:
    return bool(MD_BANNER_RE.search(text) or HTML_BANNER_RE.search(text))


def strip_banner(text: str) -> str:
    return HTML_BANNER_RE.sub("", MD_BANNER_RE.sub("", text, count=1), count=1)


def top_split(text: str, path: Path) -> tuple[str, str]:
    """(head, rest): the part that must stay first (front matter, doctype), and everything after it."""
    if is_html(path):
        match = re.match(r"\s*<!doctype[^>]*>\s*", text, re.I)
        return (text[: match.end()], text[match.end():]) if match else ("", text)
    match = FRONT_RE.match(text)
    return (text[: match.end()], text[match.end():]) if match else ("", text)


def mark_not_ready(path: Path, reason: str) -> None:
    text = path.read_text(encoding="utf-8")
    text = strip_banner(text)
    line = banner_line(path, reason)
    if is_html(path):
        body = re.search(r"<body[^>]*>\s*", text, re.I)
        if body:
            text = text[: body.end()] + line + text[body.end():]
        else:
            head, rest = top_split(text, path)
            text = head + line + rest
    else:
        head, rest = top_split(text, path)
        text = head + line + ("\n" if not rest.startswith("\n") else "") + rest
    path.write_text(text, encoding="utf-8")


def clear_not_ready(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    if not is_marked(text):
        return False
    cleaned = strip_banner(text)
    cleaned = re.sub(r"^\n(?=\S)", "", cleaned, count=1) if not FRONT_RE.match(cleaned) else cleaned
    path.write_text(cleaned, encoding="utf-8")
    return True


def sources_from_ledger(ledger: Path) -> list[Path]:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import check_number_consistency as cnc
    return cnc._parse_gate_sources(ledger.read_text(encoding="utf-8"))


def receipts_block(sources: list[Path], root: Path) -> str:
    lines = []
    for source in sources:
        target = source if source.is_absolute() else root / source
        if not target.is_file():
            raise FileNotFoundError(f"source not found: {source}")
        try:
            shown = target.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            shown = str(target)
        lines.append(f"{shown}  sha256:{short_hash(target)}")
    return "<!-- source-receipts\n" + "\n".join(lines) + "\n-->\n"


def write_receipts(path: Path, sources: list[Path], root: Path) -> str:
    block = receipts_block(sources, root)
    text = RECEIPT_RE.sub("", path.read_text(encoding="utf-8"), count=1)
    head, rest = top_split(text, path)
    # keep the banner (if any) ahead of the receipts
    banner = MD_BANNER_RE.match(rest) or HTML_BANNER_RE.match(rest)
    if banner:
        head, rest = head + rest[: banner.end()], rest[banner.end():]
    elif is_html(path):
        body = re.search(r"<body[^>]*>\s*", rest, re.I)
        if body and is_marked(rest[body.end(): body.end() + 400]):
            head, rest = head + rest[: body.end()], rest[body.end():]
            banner = HTML_BANNER_RE.match(rest)
            if banner:
                head, rest = head + rest[: banner.end()], rest[banner.end():]
    path.write_text(head + block + rest, encoding="utf-8")
    return block


def verify_receipts(path: Path, root: Path) -> list[str]:
    """Problems found; an empty list means every listed source still matches."""
    match = RECEIPT_RE.search(path.read_text(encoding="utf-8"))
    if not match:
        return ["no source-receipts block in the file"]
    problems = []
    listed = 0
    for raw in match.group(1).splitlines():
        item = RECEIPT_LINE_RE.match(raw.strip())
        if not item:
            continue
        listed += 1
        source = Path(item.group("path"))
        target = source if source.is_absolute() else root / source
        if not target.is_file():
            problems.append(f"{item.group('path')}: missing")
        elif short_hash(target) != item.group("hash"):
            problems.append(f"{item.group('path')}: changed since the readout was written")
    if not listed:
        problems.append("the source-receipts block lists no files")
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    receipts = sub.add_parser("receipts", help="write the source-receipts block at the top of a file")
    receipts.add_argument("file", type=Path)
    receipts.add_argument("--source", action="append", default=[], type=Path)
    receipts.add_argument("--ledger", type=Path, help="read the sources from its '## Gate sources' list")
    receipts.add_argument("--root", type=Path, default=Path.cwd())
    verify = sub.add_parser("verify", help="re-hash the sources a file lists")
    verify.add_argument("file", type=Path)
    verify.add_argument("--root", type=Path, default=Path.cwd())
    mark = sub.add_parser("mark-not-ready", help="put the 'not ready to share' line first in the file")
    mark.add_argument("file", type=Path)
    mark.add_argument("--reason", required=True)
    clear = sub.add_parser("clear-not-ready", help="remove the banner after the check passes")
    clear.add_argument("file", type=Path)
    check = sub.add_parser("check", help="exit 1 while the banner is in the file")
    check.add_argument("file", type=Path)
    args = parser.parse_args(argv)

    if not args.file.is_file():
        print(f"ERROR: file not found: {args.file}", file=sys.stderr)
        return 2
    if args.command == "receipts":
        sources = list(args.source)
        if args.ledger:
            sources += sources_from_ledger(args.ledger)
        if not sources:
            print("ERROR: no sources: pass --source or a --ledger with a '## Gate sources' list.", file=sys.stderr)
            return 2
        try:
            block = write_receipts(args.file, sources, args.root)
        except FileNotFoundError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(block, end="")
        return 0
    if args.command == "verify":
        problems = verify_receipts(args.file, args.root)
        for problem in problems:
            print(f"RECEIPT MISMATCH: {problem}")
        if not problems:
            print("receipts match")
        return 1 if problems else 0
    if args.command == "mark-not-ready":
        mark_not_ready(args.file, args.reason)
        print(f"marked {args.file} not ready to share")
        return 0
    if args.command == "clear-not-ready":
        print("banner removed" if clear_not_ready(args.file) else "no banner in the file")
        return 0
    marked = is_marked(args.file.read_text(encoding="utf-8"))
    print(f"{args.file}: {'NOT READY TO SHARE' if marked else 'no banner'}")
    return 1 if marked else 0


if __name__ == "__main__":
    sys.exit(main())
