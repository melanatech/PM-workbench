#!/usr/bin/env python3
"""Research and file catalog (state/research-catalog.csv), searched with related terms.

One row per uploaded file or research capture: what it is, what it covers, the
companies and topics it names, and register / initiative links. The image
catalog does the same job for pictures.

Search never depends on one literal word. Each query word is expanded to its
related terms (built-in groups plus state/search-terms.csv), matched on word
stems, and checked against the catalog description and the full text of the
file or its extracted-text sidecar (`<name>.vision.md` for a PDF or deck).

Usage:
  python3 scripts/research_catalog.py search --root ~/pm-live --query "competitor AI analytics"
  python3 scripts/research_catalog.py seed --root ~/pm-live          # add auto rows for new files
  python3 scripts/research_catalog.py scan --root ~/pm-live          # files missing a written description
  python3 scripts/research_catalog.py append --root ~/pm-live --path archive/documents/x.pdf \\
    --title "..." --description "..." --topics "a, b" --companies "X, Y" --related-ids INIT-001
  python3 scripts/research_catalog.py terms --root ~/pm-live --query "competitor"  # show the expansion
"""
from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from datetime import date
from pathlib import Path
from urllib.parse import unquote

HEADER = [
    "path",
    "kind",
    "title",
    "description",
    "topics",
    "companies",
    "related_ids",
    "source_date",
    "captured_date",
    "text_path",
    "unread",
    "sensitivity",
    "description_source",
    "status",
]

KINDS = {
    "pdf",
    "deck",
    "document",
    "spreadsheet",
    "web-capture",
    "competitive-capture",
    "user-research",
    "meeting",
    "chat-export",
    "other",
}
STATUSES = {"open", "superseded", "ignored"}
DESCRIPTION_SOURCES = {"auto", "written"}

CATALOG_DIRS = (
    "archive/documents",
    "archive/discovery",
    "archive/captures",
    "archive/meetings",
    "archive/slack",
    "archive/walkthroughs",
    "reference/user-research",
    "state/web-search",
    "state/competitive",
    "outputs/research",
)
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".mp4", ".mov"}
SKIP_NAMES = {"README.md", "manifest.txt", ".DS_Store"}
TEXT_SUFFIXES = {".md", ".txt", ".csv", ".html", ".htm", ".json", ".yml", ".yaml"}
SIDECAR_SUFFIXES = (".vision.md", ".extracted.txt", ".md", ".txt")
SIDECAR_MARKERS = (".vision.md", ".extracted.txt")
FULL_TEXT_LIMIT = 600_000

STOP_WORDS = {
    "a", "an", "the", "and", "or", "for", "with", "what", "how", "does", "did", "do", "our", "is", "are",
    "of", "to", "in", "on", "we", "i", "me", "my", "about", "any", "all", "that", "this", "there", "find",
    "show", "from", "have", "has", "was", "were", "be", "it", "its", "by", "at", "as", "who", "which",
}

# Generic related-term groups. Workspace-specific names (products, companies, internal
# shorthand) go in state/search-terms.csv, one group per line, comma-separated.
BUILTIN_GROUPS = (
    ("competitor", "competitors", "competitive", "competition", "rival", "landscape", "benchmark",
     "market scan", "alternatives", "head-to-head", "parity"),
    ("analytics", "reporting", "report", "reports", "insights", "insight", "dashboard", "metrics", "kpi",
     "bi", "business intelligence"),
    ("ai", "assistant", "llm", "chatbot", "copilot", "agent", "agentic", "generative", "gpt", "conversational",
     "natural language", "machine learning"),
    ("mcp", "model context protocol", "connector", "integration", "server", "tool calls"),
    ("research", "study", "survey", "interview", "interviews", "findings", "synthesis", "readout",
     "user research", "focus group", "usability"),
    ("customer", "customers", "user", "users", "merchant", "merchants", "seller", "sellers", "owner",
     "operator", "operators", "client", "clients", "small business", "smb"),
    ("price", "pricing", "cost", "costs", "fee", "fees", "margin"),
    ("churn", "retention", "attrition", "cancel", "cancellation", "switching"),
    ("accountant", "accountants", "bookkeeper", "bookkeeping", "accounting", "cpa", "reconciliation",
     "reconcile"),
    ("roadmap", "plan", "planning", "priorities", "initiative", "initiatives"),
    ("strategy", "vision", "narrative", "north star", "okr", "okrs"),
    ("security", "privacy", "permissions", "access control", "prompt injection", "leak", "vulnerability"),
    ("accuracy", "accurate", "correct", "error", "errors", "trust", "hallucination", "mismatch"),
    ("support", "care", "tickets", "contact", "complaints", "feedback"),
    ("experiment", "a/b", "test", "ab test", "rollout", "ramp"),
)

_WORD_RE = re.compile(r"[a-z0-9][a-z0-9/&.+-]*")
_SUFFIXES = ("ations", "ation", "ings", "ing", "ies", "ers", "er", "ed", "es", "s")


def catalog_path(root: Path) -> Path:
    return root / "state" / "research-catalog.csv"


def terms_path(root: Path) -> Path:
    return root / "state" / "search-terms.csv"


def _blank_row(raw: dict) -> dict:
    return {column: (raw.get(column) or "") for column in HEADER}


def _write_all(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEADER, lineterminator="\n")
        writer.writeheader()
        for raw in rows:
            writer.writerow(_blank_row(raw))


def read_rows(root: Path) -> list[dict]:
    path = catalog_path(root)
    if not path.is_file() or path.stat().st_size == 0:
        _write_all(path, [])
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        rows = [_blank_row(row) for row in csv.DictReader(fh)]
    # Tracker links are read live from the source index, never copied, so a re-link there shows up here.
    index = _source_index_rows(root)
    for row in rows:
        entry = index.get(_normalize_path(row["path"])) or {}
        live = f"{entry.get('linked_ids') or ''},{entry.get('entities') or ''}"
        ids = re.findall(r"\b[A-Z]{2,5}-\d{1,4}\b", f"{row.get('related_ids', '')},{live}")
        row["related_ids"] = ",".join(dict.fromkeys(ids))
    return rows


def _normalize_path(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def guess_kind(path: str) -> str:
    rel = _normalize_path(path).lower()
    name = Path(rel).name
    suffix = Path(rel).suffix
    if rel.startswith("state/web-search/"):
        return "web-capture"
    if rel.startswith("state/competitive/"):
        return "competitive-capture"
    if rel.startswith("reference/user-research/"):
        return "user-research"
    if suffix == ".pdf":
        return "pdf"
    if suffix in {".ppt", ".pptx", ".key"}:
        return "deck"
    if suffix in {".csv", ".xlsx", ".xlsm", ".xls"}:
        return "spreadsheet"
    if "transcript" in name or "meeting" in name or "notes" in name:
        return "meeting"
    if "slack" in name or "chat" in name:
        return "chat-export"
    if suffix in TEXT_SUFFIXES or suffix in {".docx", ".doc"}:
        return "document"
    return "other"


def text_path_for(root: Path, rel: str) -> str:
    """The file whose text search reads: the file itself, or its extracted-text sidecar."""
    path = root / rel
    if path.suffix.lower() in TEXT_SUFFIXES and not rel.endswith(SIDECAR_MARKERS):
        return rel
    stem = path.with_suffix("")
    for suffix in SIDECAR_SUFFIXES:
        for candidate in (Path(str(stem) + suffix), Path(str(path) + suffix)):
            if candidate.is_file():
                return candidate.relative_to(root).as_posix()
    return ""


def _is_catalogable(path: Path) -> bool:
    if not path.is_file():
        return False
    if path.name in SKIP_NAMES or path.name.startswith("."):
        return False
    if path.suffix.lower() in SKIP_SUFFIXES:
        return False
    if path.name.endswith(SIDECAR_MARKERS):
        return False
    if any(part.endswith(".pages") for part in path.parts):
        return False
    return True


def catalogable_files(root: Path, dirs: tuple[str, ...] = CATALOG_DIRS) -> list[str]:
    out: list[str] = []
    for rel_dir in dirs:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if _is_catalogable(path):
                out.append(path.relative_to(root).as_posix())
    return out


def _read_text(root: Path, rel: str, limit: int = FULL_TEXT_LIMIT) -> str:
    if not rel:
        return ""
    try:
        return (root / rel).read_text(encoding="utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def _title_from_text(text: str, rel: str) -> str:
    for line in text.splitlines()[:80]:
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()[:160]
    return Path(rel).stem.replace("_", " ").strip()[:160]


def _headings(text: str, limit: int = 8) -> list[str]:
    found = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## ") or s.startswith("### "):
            heading = re.sub(r"^#+\s*", "", s).strip()
            if heading and heading not in found:
                found.append(heading[:80])
        if len(found) >= limit:
            break
    return found


def _source_index_rows(root: Path) -> dict[str, dict]:
    path = root / "state" / "source-index.csv"
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8", newline="") as fh:
        return {_normalize_path(row.get("source_path") or ""): row for row in csv.DictReader(fh)}


def auto_row(root: Path, rel: str, index: dict[str, dict] | None = None) -> dict:
    """A searchable starting row built from the file's own title, headings, and triage note."""
    index = index if index is not None else _source_index_rows(root)
    text_rel = text_path_for(root, rel)
    text = _read_text(root, text_rel, 40_000)
    title = _title_from_text(text, rel) if text else Path(rel).stem
    parts = []
    triage = index.get(rel) or {}
    if (triage.get("summary") or "").strip():
        parts.append(triage["summary"].strip().rstrip(".") + ".")
    heads = _headings(text)
    if heads:
        parts.append("Sections: " + "; ".join(heads) + ".")
    if not text_rel:
        parts.append("No extracted text; only this description is searchable.")
    date_match = re.search(r"(20\d{2}-\d{2}-\d{2})", rel)
    return {
        "path": rel,
        "kind": guess_kind(rel),
        "title": title,
        "description": " ".join(parts),
        "topics": "",
        "companies": "",
        "related_ids": (triage.get("linked_ids") or "").strip(),
        "source_date": (triage.get("source_date") or (date_match.group(1) if date_match else "")).strip(),
        "captured_date": (triage.get("captured_date") or date.today().isoformat()).strip(),
        "text_path": text_rel,
        "unread": (triage.get("unread") or "").strip(),
        "sensitivity": (triage.get("sensitivity") or "none").strip() or "none",
        "description_source": "auto",
        "status": "open",
    }


def append_row(root: Path, **fields: str) -> dict:
    rel = _normalize_path(fields.get("path") or "")
    if not rel:
        raise ValueError("path is required")
    rows = read_rows(root)
    existing = next((row for row in rows if row["path"] == rel), None)
    base = dict(existing) if existing else auto_row(root, rel)
    for key, value in fields.items():
        if key == "path" or value is None or value == "":
            continue
        base[key] = value.strip() if isinstance(value, str) else value
    base["path"] = rel
    if fields.get("description"):
        base["description_source"] = fields.get("description_source") or "written"
    if base["kind"] not in KINDS:
        raise ValueError(f"unknown kind: {base['kind']}")
    if base["status"] not in STATUSES:
        raise ValueError(f"unknown status: {base['status']}")
    if base["description_source"] not in DESCRIPTION_SOURCES:
        raise ValueError(f"unknown description_source: {base['description_source']}")
    if not base["description"].strip():
        raise ValueError("description is required")
    if existing:
        rows[rows.index(existing)] = _blank_row(base)
    else:
        rows.append(_blank_row(base))
    _write_all(catalog_path(root), rows)
    return base


def import_rows(root: Path, jsonl: Path) -> tuple[int, list[str]]:
    """Apply written descriptions from a JSON-lines file, one object per row."""
    import json

    written, failed = 0, []
    for number, line in enumerate(jsonl.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            rel = _normalize_path(obj.get("path") or "")
            if not (root / rel).is_file():
                raise ValueError(f"no such file: {rel}")
            fields = {key: str(obj.get(key) or "") for key in HEADER if key in obj}
            fields["path"] = rel
            fields["description_source"] = "written"
            append_row(root, **fields)
            written += 1
        except (ValueError, json.JSONDecodeError) as exc:
            failed.append(f"line {number}: {exc}")
    return written, failed


def seed(root: Path, dirs: tuple[str, ...] = CATALOG_DIRS) -> list[str]:
    rows = read_rows(root)
    have = {row["path"] for row in rows}
    index = _source_index_rows(root)
    added = []
    for rel in catalogable_files(root, dirs):
        if rel in have:
            continue
        rows.append(_blank_row(auto_row(root, rel, index)))
        added.append(rel)
    if added:
        _write_all(catalog_path(root), rows)
    return added


# ---------- search ----------

def searchable_path(rel: str) -> str:
    """A file name with URL escapes decoded and `_` as a space, so `Small%20Business_Insights` matches word by
    word. Folder names are left out: they say what kind of file it is (`web-search`), not what it covers."""
    return unquote(rel.rsplit("/", 1)[-1]).replace("_", " ")


def _stem(word: str) -> str:
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 4:
            return word[: -len(suffix)]
    return word


def load_groups(root: Path) -> list[tuple[str, ...]]:
    groups = [tuple(term.lower() for term in group) for group in BUILTIN_GROUPS]
    path = terms_path(root)
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            terms = tuple(t.strip().lower() for t in line.split(",") if t.strip())
            if len(terms) >= 2:
                groups.append(terms)
    return groups


def _query_concepts(query: str) -> list[str]:
    phrases = [p.strip().lower() for p in re.findall(r'"([^"]+)"', query) if p.strip()]
    rest = re.sub(r'"[^"]+"', " ", query.lower())
    words = [w for w in _WORD_RE.findall(rest) if w not in STOP_WORDS and len(w) >= 2]
    return list(dict.fromkeys(phrases + words))


def expand(root: Path, query: str) -> dict[str, list[str]]:
    """Each query concept mapped to itself plus every term in any group that contains it."""
    groups = load_groups(root)
    out: dict[str, list[str]] = {}
    for concept in _query_concepts(query):
        terms = [concept]
        stem = _stem(concept)
        for group in groups:
            if any(concept == t or (len(stem) >= 4 and _stem(t) == stem) for t in group):
                terms.extend(group)
        out[concept] = list(dict.fromkeys(terms))
    return out


def _term_pattern(term: str) -> re.Pattern:
    words = term.split()
    if len(words) > 1:
        body = r"\s+".join(re.escape(w) for w in words)
        return re.compile(r"\b" + body + r"\w*", re.I)
    stem = _stem(term)
    if len(term) <= 3:
        return re.compile(r"\b" + re.escape(term) + r"\b", re.I)
    return re.compile(r"\b" + re.escape(stem) + r"\w*", re.I)


def search(root: Path, query: str, limit: int = 25, include_uncatalogued: bool = True) -> list[dict]:
    """Rank catalog rows (and, when asked, uncatalogued files) by how many query concepts they cover."""
    concepts = expand(root, query)
    if not concepts:
        return []
    patterns = {c: [_term_pattern(t) for t in terms] for c, terms in concepts.items()}
    literals = {c: _term_pattern(c) for c in concepts}
    rows = read_rows(root)
    if include_uncatalogued:
        have = {row["path"] for row in rows}
        index = _source_index_rows(root)
        rows = rows + [auto_row(root, rel, index) for rel in catalogable_files(root) if rel not in have]
    results = []
    scanned = 0
    for row in rows:
        if row.get("status") == "ignored":
            continue
        scanned += 1
        meta = " ".join([searchable_path(row.get("path", ""))] + [row.get(k, "") for k in (
            "title", "description", "topics", "companies", "related_ids")])
        body = _read_text(root, row.get("text_path", ""))
        matched_meta, matched_body, terms_hit, density, literal = [], [], [], {}, {}
        for concept, pats in patterns.items():
            density[concept] = min(sum(len(p.findall(body)) for p in pats), 20) / 20
            lit = literals[concept]
            literal[concept] = ("meta" if lit.search(meta) else "body" if lit.search(body) else "",
                                min(len(lit.findall(body)), 20) / 20)
            in_meta = next((p for p in pats if p.search(meta)), None)
            if in_meta:
                matched_meta.append(concept)
                terms_hit.append(in_meta.search(meta).group(0))
                continue
            in_body = next((p for p in pats if p.search(body)), None)
            if in_body:
                matched_body.append(concept)
                terms_hit.append(in_body.search(body).group(0))
        covered = len(matched_meta) + len(matched_body)
        if not covered:
            continue
        results.append({
            **row,
            "covered": covered,
            "of": len(concepts),
            "matched_in_description": ",".join(matched_meta),
            "matched_in_text": ",".join(matched_body),
            "terms_hit": ",".join(dict.fromkeys(t.lower() for t in terms_hit)),
            "_meta": matched_meta,
            "_body": matched_body,
            "_density": density,
            "_literal": literal,
        })
    # A concept most files match (a generic word in a long query, or a word whose related terms are everywhere)
    # counts for little; a rare one counts for a lot. The query's own word is weighted apart from its related
    # terms, so "insights" in a title still counts when "reporting" is in every file.
    def idf(count: int) -> float:
        return math.log((scanned + 1) / (count + 1))

    idf_any = {c: idf(sum(c in r["_meta"] or c in r["_body"] for r in results)) for c in concepts}
    idf_lit = {c: idf(sum(bool(r["_literal"][c][0]) for r in results)) for c in concepts}
    for r in results:
        weight = 0.0
        for c in concepts:
            where, lit_density = r["_literal"][c]
            if where:
                weight += idf_lit[c] * ((3 if where == "meta" else 1) + lit_density)
            elif c in r["_meta"] or c in r["_body"]:
                weight += idf_any[c] * ((3 if c in r["_meta"] else 1) + r["_density"][c]) / 2
        r["weight"] = round(weight, 2)
        del r["_meta"], r["_body"], r["_density"], r["_literal"]
    results.sort(key=lambda r: (r["weight"], r["covered"], r.get("source_date", "")), reverse=True)
    return results[:limit]


def needs_description(root: Path) -> list[dict]:
    have = {row["path"]: row for row in read_rows(root)}
    out = []
    for rel in catalogable_files(root):
        row = have.get(rel)
        if row is None or row.get("description_source") != "written":
            out.append(row or {"path": rel, "description_source": "missing"})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    search_p = sub.add_parser("search", help="ranked search with related terms")
    search_p.add_argument("--root", required=True)
    search_p.add_argument("--query", required=True)
    search_p.add_argument("--limit", type=int, default=25)

    terms_p = sub.add_parser("terms", help="show how a query expands")
    terms_p.add_argument("--root", required=True)
    terms_p.add_argument("--query", required=True)

    seed_p = sub.add_parser("seed", help="add auto rows for files not yet catalogued")
    seed_p.add_argument("--root", required=True)

    scan_p = sub.add_parser("scan", help="list files without a written description")
    scan_p.add_argument("--root", required=True)

    append_p = sub.add_parser("append", help="add or update a row")
    append_p.add_argument("--root", required=True)
    append_p.add_argument("--path", required=True)
    for flag in ("kind", "title", "description", "topics", "companies", "related-ids", "source-date",
                 "unread", "sensitivity", "status"):
        append_p.add_argument(f"--{flag}", default="")

    import_p = sub.add_parser("import", help="apply written rows from a JSON-lines file")
    import_p.add_argument("--root", required=True)
    import_p.add_argument("--file", required=True)

    list_p = sub.add_parser("list", help="list catalog rows")
    list_p.add_argument("--root", required=True)
    list_p.add_argument("--kind", default="")

    args = parser.parse_args(argv)
    root = Path(args.root).expanduser().resolve()

    if args.command == "search":
        results = search(root, args.query, limit=args.limit)
        expansion = expand(root, args.query)
        print("searched for: " + "; ".join(f"{c} -> {', '.join(t)}" for c, t in expansion.items()))
        for r in results:
            where = []
            if r["matched_in_description"]:
                where.append(f"description: {r['matched_in_description']}")
            if r["matched_in_text"]:
                where.append(f"text: {r['matched_in_text']}")
            flag = "" if r.get("description_source") == "written" else " [auto description]"
            print(f"{r['covered']}/{r['of']}  {r['path']}{flag}")
            print(f"      {r.get('title', '')[:100]}")
            print(f"      matched {'; '.join(where)}  (terms: {r['terms_hit'][:120]})")
        print(f"research-catalog: results={len(results)}")
        return 0

    if args.command == "terms":
        for concept, terms in expand(root, args.query).items():
            print(f"{concept}: {', '.join(terms)}")
        return 0

    if args.command == "seed":
        added = seed(root)
        for rel in added:
            print(f"+ {rel}")
        print(f"research-catalog: seeded={len(added)}")
        return 0

    if args.command == "scan":
        rows = needs_description(root)
        for row in rows:
            print(f"{row.get('description_source', 'missing')}\t{row['path']}")
        print(f"research-catalog: need_written_description={len(rows)}")
        return 0

    if args.command == "append":
        fields = {
            "path": args.path,
            "kind": args.kind,
            "title": args.title,
            "description": args.description,
            "topics": args.topics,
            "companies": args.companies,
            "related_ids": args.related_ids,
            "source_date": args.source_date,
            "unread": args.unread,
            "sensitivity": args.sensitivity,
            "status": args.status,
        }
        try:
            row = append_row(root, **fields)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 2
        print(f"research-catalog: wrote {row['path']} ({row['description_source']})")
        return 0

    if args.command == "import":
        written, failed = import_rows(root, Path(args.file).expanduser())
        for line in failed:
            print(f"skip: {line}", file=sys.stderr)
        print(f"research-catalog: imported={written} skipped={len(failed)}")
        return 0 if not failed else 1

    if args.command == "list":
        rows = read_rows(root)
        if args.kind:
            rows = [row for row in rows if row["kind"] == args.kind]
        for row in rows:
            print(f"{row['path']}\t{row['kind']}\t{row['description_source']}\t{row['title'][:70]}")
        print(f"research-catalog: rows={len(rows)}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
