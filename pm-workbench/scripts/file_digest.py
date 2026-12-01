#!/usr/bin/env python3
"""Write a short digest of a long shared file so subagents read the digest, not the whole file.

Python only, no model. A digest is the file's heading outline with line numbers, the first sentence under each
heading, and every line the file marks as a rule, decision or open question. An agent reads the digest first and
opens the full file only for the line range it needs.

  python3 scripts/file_digest.py outputs/roadmap-grooming/PLAN.md          # writes PLAN.digest.md beside it
  python3 scripts/file_digest.py PLAN.md --max-kb 6                          # keep the digest under 6 KB
  python3 scripts/file_digest.py --list-big outputs --min-kb 40               # files worth a digest

The digest names its source and the source's modified time. Regenerate it when the source changes: a stale
digest is worse than none, so `--check` exits 1 when the source is newer than its digest.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

HEADING = re.compile(r"^(#{1,4})\s+(.*\S)\s*$")
MARKED = re.compile(r"^\s*(?:[-*]\s*)?(?:\*\*)?(rule|decision|decided|open question|must|never|always|constraint)\b", re.I)


def first_sentence(lines: list[str]) -> str:
    for raw in lines:
        text = raw.strip()
        if not text or text.startswith(("#", "|", "```", "---", ">")):
            continue
        text = re.sub(r"^[-*\d.\s]+", "", text)
        match = re.search(r"(.{20,}?[.!?])(\s|$)", text)
        return (match.group(1) if match else text)[:200]
    return ""


def digest(source: Path, max_kb: float = 8.0) -> str:
    text = source.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    heads = [(i, m.group(1), m.group(2)) for i, line in enumerate(lines) if (m := HEADING.match(line))]
    out = [f"# Digest of {source.name}", "",
           f"Source: `{source}` ({source.stat().st_size / 1024:.0f} KB, {len(lines)} lines). Read the line range for any "
           "section you need in full. This digest is not the source.", "", "## Outline", ""]
    for n, (i, hashes, title) in enumerate(heads):
        end = heads[n + 1][0] if n + 1 < len(heads) else len(lines)
        summary = first_sentence(lines[i + 1:end])
        indent = "  " * (len(hashes) - 1)
        out.append(f"{indent}- L{i + 1}-{end} **{title}**" + (f": {summary}" if summary else ""))
    marked = [(i + 1, line.strip()[:220]) for i, line in enumerate(lines) if MARKED.match(line)]
    if marked:
        out += ["", "## Rules, decisions and open questions the file marks", ""]
        out += [f"- L{n}: {t}" for n, t in marked[:40]]
    body = "\n".join(out) + "\n"
    limit = int(max_kb * 1024)
    if len(body.encode("utf-8")) > limit:
        body = body.encode("utf-8")[:limit].decode("utf-8", "ignore").rsplit("\n", 1)[0] + "\n\n(digest cut at the size limit; raise --max-kb)\n"
    return body


def digest_path(source: Path) -> Path:
    return source.with_name(source.stem + ".digest.md")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", nargs="?")
    ap.add_argument("--max-kb", type=float, default=8.0)
    ap.add_argument("--check", action="store_true", help="exit 1 when the digest is missing or older than the source")
    ap.add_argument("--list-big", metavar="DIR", help="list files over --min-kb that have no fresh digest")
    ap.add_argument("--min-kb", type=float, default=40.0)
    args = ap.parse_args(argv)
    if args.list_big:
        for path in sorted(Path(args.list_big).rglob("*.md")):
            if path.name.endswith(".digest.md") or path.stat().st_size < args.min_kb * 1024:
                continue
            d = digest_path(path)
            fresh = d.exists() and d.stat().st_mtime >= path.stat().st_mtime
            print(f"{path.stat().st_size / 1024:7.0f} KB  {'digest ok' if fresh else 'NO DIGEST'}  {path}")
        return 0
    if not args.file:
        ap.error("a file is required")
    source = Path(args.file)
    if not source.is_file():
        print(f"no such file: {source}", file=sys.stderr)
        return 2
    target = digest_path(source)
    if args.check:
        ok = target.exists() and target.stat().st_mtime >= source.stat().st_mtime
        print(f"{'fresh' if ok else 'missing or stale'}: {target}")
        return 0 if ok else 1
    target.write_text(digest(source, args.max_kb), encoding="utf-8")
    print(f"wrote {target} ({target.stat().st_size / 1024:.1f} KB from {source.stat().st_size / 1024:.0f} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
