#!/usr/bin/env python3
"""Classify a workspace output by kind and say which checks it gets.

The table is `.claude/output-kinds.json`. A workspace can add its own
patterns in `reference/context/output-kinds.local.json`:

    {"extend": {"leadership_update": {"names": ["*my-report*.md"]}},
     "kinds": [ {"id": "...", "match": {...}, "checks": {...}} ]}

Local kinds are tried before the kit's; `extend` adds patterns to a kit kind.

Also holds two checks that only make sense per kind:

- product rules: regexes in `reference/context/product-rules.json`
  (`{"rules": [{"id", "pattern", "message", "unless"?}]}`), checked on
  kinds with `product_rules`;
- result is real: a saved query result that is an error, a traceback,
  a setup log, or all zeros.

Usage:
    python3 scripts/output_kinds.py classify <path>...
    python3 scripts/output_kinds.py check <path>...     # product rules + result
    python3 scripts/output_kinds.py stale [--move] [--dry-run]  # list (or archive) stale copies
    python3 scripts/output_kinds.py archive <path>... [--dry-run]  # move to archive/, repoint links
"""
from __future__ import annotations

import argparse
import csv
import fnmatch
import io
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

TABLE = Path(".claude/output-kinds.json")
LOCAL = Path("reference/context/output-kinds.local.json")
RULES = Path("reference/context/product-rules.json")


@dataclass
class Kind:
    id: str
    label: str
    reader: str
    checks: dict = field(default_factory=dict)
    archive: bool = False
    warn: str = ""

    def has(self, check: str) -> bool:
        value = self.checks.get(check)
        return bool(value) and value != "off"

    @property
    def claims(self) -> str:
        return self.checks.get("claims") or "off"


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def load_table(root: Path) -> dict:
    table = _load_json(root / TABLE)
    if not table:
        return {}
    local = _load_json(root / LOCAL)
    kinds = [dict(k) for k in table.get("kinds", [])]
    by_id = {k["id"]: k for k in kinds}
    for kind_id, extra in (local.get("extend") or {}).items():
        target = by_id.get(kind_id)
        if not target:
            continue
        match = {key: list(value) for key, value in (target.get("match") or {}).items()}
        for key, value in extra.items():
            match[key] = list(value) + match.get(key, [])
        target["match"] = match
    table = dict(table)
    table["kinds"] = list(local.get("kinds") or []) + kinds
    table["roots"] = list(dict.fromkeys(table.get("roots", []) + local.get("roots", [])))
    return table


def first_line(path: Path) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if line.strip():
                    return line.strip()
    except OSError:
        pass
    return ""


def _matches(match: dict, rel: str, name: str, head: str) -> bool:
    if any(fnmatch.fnmatch(rel, pattern) for pattern in match.get("paths", [])):
        return True
    if any(fnmatch.fnmatch(name, pattern) for pattern in match.get("names", [])):
        return True
    return any(re.search(pattern, head, re.I) for pattern in match.get("first_line", []) if head)


def under_roots(rel: str, table: dict) -> bool:
    return any(rel.startswith(root) for root in table.get("roots", []))


def classify(root: Path, rel: str, head: str | None = None, table: dict | None = None) -> Kind | None:
    """Kind for `rel`, or None when it is outside the output roots or no table exists."""
    table = table if table is not None else load_table(root)
    rel = rel.replace("\\", "/")
    if rel.startswith("./"):
        rel = rel[2:]
    if not table or not under_roots(rel, table):
        return None
    name = Path(rel).name
    if head is None:
        head = first_line(root / rel)
    for spec in table.get("kinds", []):
        if _matches(spec.get("match") or {}, rel, name, head):
            return Kind(spec["id"], spec.get("label", spec["id"]), spec.get("reader", ""),
                        dict(spec.get("checks") or {}), bool(spec.get("archive")))
    fallback = table.get("unclassified") or {}
    if Path(rel).suffix.lower() not in fallback.get("text_suffixes", [".md", ".html", ".htm", ".txt"]):
        return Kind("other", "Other file", "", {})
    return Kind(fallback.get("id", "unclassified"), fallback.get("label", "Unclassified"),
                fallback.get("reader", ""), dict(fallback.get("checks") or {}),
                warn=f"{rel} matches no output kind; checked as a human-facing doc. "
                     f"Add a pattern to {LOCAL} if it is something else.")


# --- product rules -------------------------------------------------------

@dataclass
class RuleHit:
    rule: str
    line: int
    text: str
    message: str


def load_rules(root: Path) -> list[dict]:
    rules = _load_json(root / RULES).get("rules") or []
    return [rule for rule in rules if not str(rule.get("id", "")).startswith("example")]


def product_rule_hits(text: str, rules: list[dict]) -> list[RuleHit]:
    hits: list[RuleHit] = []
    lines = text.splitlines()
    for rule in rules:
        flags = 0 if rule.get("case_sensitive") else re.I
        try:
            pattern = re.compile(rule["pattern"], flags)
            unless = re.compile(rule["unless"], flags) if rule.get("unless") else None
        except (KeyError, re.error):
            continue
        for number, line in enumerate(lines, 1):
            if pattern.search(line) and not (unless and unless.search(line)):
                hits.append(RuleHit(rule.get("id", "rule"), number, line.strip()[:160],
                                    rule.get("message", "")))
    return hits


# --- result is real ------------------------------------------------------

_ERROR_TEXT = re.compile(
    r"Traceback \(most recent call last\)|^\s*(ERROR|Error|error):|"
    r"\b(SQL compilation error|syntax error at or near|permission denied|AccessDenied|"
    r"timed out|connection refused)\b", re.M)


_HONEST_NAMES = re.compile(r"\.error\.txt$|^(rerun_)?setup_", re.I)


def result_problems(path: Path, named_ok: bool = False) -> list[str]:
    """Why a saved result is not a result. ``named_ok`` skips files whose name
    already says they are an error or a setup log (fine to keep, not to cite)."""
    name = path.name.lower()
    if named_ok and _HONEST_NAMES.search(name):
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    problems: list[str] = []
    if name.endswith(".error.txt"):
        problems.append("saved file is an error output, not a result")
    elif _ERROR_TEXT.search(text[:4000]):
        problems.append("contains an error or traceback, not a result")
    if path.suffix.lower() == ".csv":
        rows = list(csv.reader(io.StringIO(text)))
        body = [row for row in rows[1:] if any(cell.strip() for cell in row)]
        if not body:
            problems.append("has a header and no rows")
        else:
            numeric = [cell for row in body for cell in row
                       if re.fullmatch(r"-?[\d,]*\.?\d+", cell.strip() or "x")]
            if numeric and all(float(cell.replace(",", "")) == 0 for cell in numeric):
                problems.append("every number is zero; check the query before using it")
    elif path.suffix.lower() == ".md" and len(text.strip().splitlines()) <= 3 \
            and re.search(r"\b(created|dropped|inserted|executed|ok)\b", text, re.I):
        problems.append("is a setup log line, not a result")
    return problems


_CITED_PATH = re.compile(r"`([^`\n]+\.(?:csv|md|txt|json))`|\]\(([^)\s]+\.(?:csv|md|txt|json))\)")


def cited_bad_results(root: Path, ledger: Path) -> list[str]:
    """Saved results a number ledger cites that are errors, setup logs, or empty."""
    try:
        text = ledger.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    table = load_table(root)
    bad: list[str] = []
    for match in _CITED_PATH.finditer(text):
        cited = match.group(1) or match.group(2)
        for candidate in (root / cited, ledger.parent / cited):
            if not candidate.is_file():
                continue
            try:
                rel = candidate.resolve().relative_to(root.resolve()).as_posix()
            except ValueError:
                break
            kind = classify(root, rel, table=table)
            problems = result_problems(candidate) if kind and kind.has("result_real") else []
            if problems:
                bad.append(f"{cited}: {problems[0]}")
            break
    return list(dict.fromkeys(bad))


# --- stale copies --------------------------------------------------------

def stale_copies(root: Path) -> list[str]:
    table = load_table(root)
    found: list[str] = []
    for top in table.get("roots", []):
        base = root / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            kind = classify(root, rel, table=table)
            if kind and kind.archive:
                found.append(rel)
    return found


_LINK_RE = re.compile(r"\]\(([^)\s]+)\)")
# Logs and registers keep the paths they recorded; they are reported, not rewritten.
_LINK_SCAN = ("outputs", "drafts", "roadmap", "reference", "learning", ".claude-live")
_LINK_REPORT = ("registers", "state")
_LINK_SUFFIXES = {".md", ".csv", ".html", ".htm", ".txt", ".json"}


def archive(root: Path, rels: list[str], dry_run: bool = False) -> list[str]:
    """Move files to archive/<same path> and repoint links to them. Returns change lines."""
    import os
    import shutil

    moves = {rel: f"archive/{rel}" for rel in rels if (root / rel).is_file()}
    changes: list[str] = []
    for top in _LINK_SCAN:
        base = root / top
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in _LINK_SUFFIXES:
                continue
            rel_file = path.relative_to(root).as_posix()
            if rel_file in moves or rel_file.startswith(("archive/", "state/hooks/")):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            new = text

            def relink(match: re.Match) -> str:
                target = match.group(1)
                bare, _, anchor = target.partition("#")
                anchor = "#" + anchor if anchor else ""
                if "://" in bare or not bare:
                    return match.group(0)
                for base, root_style in ((path.parent, False), (root, True)):
                    try:
                        resolved = (base / bare).resolve().relative_to(root.resolve()).as_posix()
                    except ValueError:
                        continue
                    if resolved in moves:
                        fixed = moves[resolved] if root_style else os.path.relpath(root / moves[resolved], path.parent)
                        return f"]({fixed}{anchor})"
                return match.group(0)

            new = _LINK_RE.sub(relink, new)
            for old, dest in moves.items():
                new = re.sub(rf"(?<![\w/.-]){re.escape(old)}", dest, new)
            if new != text:
                changes.append(f"relinked {rel_file}")
                if not dry_run:
                    path.write_text(new, encoding="utf-8")
    for top in _LINK_REPORT:
        base = root / top
        for path in (base.rglob("*") if base.is_dir() else []):
            if path.is_file() and path.suffix.lower() in _LINK_SUFFIXES and "hooks" not in path.parts:
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                for old in moves:
                    if old in text:
                        changes.append(f"not rewritten (log or register): {path.relative_to(root).as_posix()} names {old}")
    for old, dest in moves.items():
        changes.append(f"moved {old} -> {dest}")
        if not dry_run:
            (root / dest).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(root / old), str(root / dest))
    return changes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["classify", "check", "stale", "archive"])
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--root", default=".")
    parser.add_argument("--move", action="store_true", help="stale: archive what it lists")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    table = load_table(root)
    if not table:
        print(f"no {TABLE} under {root}", file=sys.stderr)
        return 2
    if args.command in {"stale", "archive"}:
        rels = stale_copies(root) if args.command == "stale" else [Path(p).as_posix() for p in args.paths]
        if args.command == "stale" and not args.move:
            print("\n".join(rels))
            return 0
        for line in archive(root, rels, dry_run=args.dry_run):
            print(line)
        return 0
    rules = load_rules(root)
    failed = False
    for raw in args.paths:
        path = Path(raw)
        path = path if path.is_absolute() else (root / path)
        try:
            rel = path.resolve().relative_to(root).as_posix()
        except ValueError:
            rel = raw
        kind = classify(root, rel, table=table)
        if args.command == "classify":
            if kind is None:
                print(f"{rel}: not an output")
                continue
            on = ", ".join(f"{k}={v}" if v is not True else k for k, v in kind.checks.items() if v and v != "off")
            print(f"{rel}: {kind.id} ({kind.label}) -> {on or 'no checks'}")
            if kind.warn:
                print(f"  warning: {kind.warn}")
            continue
        if kind is None:
            continue
        if kind.has("product_rules") and path.suffix.lower() in {".md", ".html", ".htm", ".txt"}:
            for hit in product_rule_hits(path.read_text(encoding="utf-8", errors="replace"), rules):
                failed = True
                print(f"{rel}:{hit.line}: product rule {hit.rule}: {hit.message}\n  {hit.text}")
        if kind.has("result_real"):
            for problem in result_problems(path, named_ok=True):
                failed = True
                print(f"{rel}: {problem}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
