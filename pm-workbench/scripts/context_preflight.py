#!/usr/bin/env python3
"""Cache-first context preflight (like intake_status for analyses).

Usage:
  python3 scripts/context_preflight.py --root ~/pm-live --topic "INIT-033 instrumentation"
  python3 scripts/context_preflight.py --root ~/pm-live --backfill-scan
  python3 scripts/context_preflight.py --root ~/pm-live --topic "…" --allow-repos

Writes state/.context-preflight.json and appends logs/context-preflight.csv.
Exit 0 when root ok (empty hits valid); exit 2 on bad root.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote

_SCRIPTS = Path(__file__).resolve().parent
_HOOKS = _SCRIPTS.parent / ".claude" / "hooks"
sys.path.insert(0, str(_SCRIPTS))
sys.path.insert(0, str(_HOOKS))

import analysis_index  # noqa: E402
import check_external_artifact as external_artifact  # noqa: E402
import research_catalog  # noqa: E402

SCAN_DIRS = (
    "outputs/daily",
    "outputs/weekly",
    "outputs/monthly",
    "outputs/prds",
    "outputs/strategy",
    "outputs/research",
    "outputs/todo-drafts",
    "roadmap",
    "learning",
    "drafts",
    "state/web-search",
    "state/competitive",
)

# Lookup order for "what do we know about X". Uploaded material first, then previous outputs, then derived
# drafts; registers come last as an index that points at sources and are never the answer. Within each tier,
# dated hits are listed newest first. SCAN_DIRS above stays the backfill set for the analysis index.
SEARCH_TIERS = (
    ("uploaded", ("reference", "archive")),
    ("output", ("outputs", "learning", "roadmap", "state/web-search", "state/competitive")),
    ("derived", ("drafts",)),
)
TIER_LIMITS = {"uploaded": 8, "output": 8, "derived": 3}
# A file the topic names directly (its path carries the topic words, or a matching initiative row links it) gets
# its own slots in its tier, so body-only matches cannot push it past TIER_LIMITS.
NAMED_LIMIT = 8
INITIATIVE_LINK_COLUMNS = ("prd", "prototype", "experiment", "launch")
SKIP_PARTS = ("/backup", "-backup", "-seed/", "pre-revision", ".pre-", "archive/registers/", "state/hooks/",
              "/node_modules/")
TEXT_SUFFIXES = {".md", ".csv", ".yml", ".yaml", ".txt"}
REGISTER_FILES = ("decisions.csv", "initiatives.csv", "risks.csv", "evidence.csv", "commitments.csv")
REGISTER_DATE_COLUMNS = ("last_updated", "date", "date_raised", "capture_date", "source_date")
REGISTER_LIMIT = 6
STOP_TOKENS = {"the", "and", "for", "with", "what", "how", "does", "did", "our", "is", "of", "to", "in", "on", "we"}

KIND_HINTS = (
    ("instrumentation", ("instrument", "instrumentation", "tracking")),
    ("events", ("event", "events", "analytics-events")),
    ("code-dive", ("code-dive", "code dive", "code-findings")),
    ("api-spike", ("api-spike", "api spike", "spike-verdict")),
    ("product-flow", ("product-flow", "learn-product")),
    ("competitive", ("competitive", "competitor")),
    ("web-search", ("web-search", "state/web-search")),
    ("strategy", ("strategy", "okr")),
    ("reconcile", ("reconcil",)),
    ("research", ("research",)),
    ("brief", ("product-brief", "explore-brief", "check-in")),
    ("discovery", ("discovery", "evidence")),
)

DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
INIT_RE = re.compile(r"\bINIT-\d{3,5}\b", re.I)
COM_RE = re.compile(r"\bCOM-\d{3,5}\b", re.I)
def _load_aliases(root: Path) -> list[dict]:
    """Read reference/context/workspace-aliases.md (or .example.md).

    The hook parser is the one alias-table reader. Extra treatment columns
    stay on that row and are ignored here; name resolution only needs the phrase.
    """
    for name in ("workspace-aliases.md", "workspace-aliases.example.md"):
        path = root / "reference" / "context" / name
        if not path.is_file():
            continue
        return [
            {
                "phrase": " / ".join(alias.phrases),
                "path": alias.path,
                "meaning": alias.meaning,
            }
            for alias in external_artifact.load_alias_file(path)
        ]
    return []


def _alias_hits(root: Path, topic: str) -> list[dict]:
    """Match topic against alias phrases (substring, case-insensitive)."""
    topic_l = topic.lower()
    hits = []
    for a in _load_aliases(root):
        # Support "a / b" alternate phrases in the Phrase column
        phrases = [p.strip() for p in re.split(r"\s*/\s*", a["phrase"]) if p.strip()]
        matched = None
        for ph in phrases:
            if ph.lower() in topic_l or topic_l in ph.lower():
                matched = ph
                break
        if not matched:
            continue
        dest = a["path"].split()[0].rstrip(",")  # first path token if extras
        # Strip glob/parenthetical notes like `(e.g. …)`
        dest = dest.split("(")[0].strip()
        rel = dest.lstrip("./")
        full = root / rel
        exists = full.exists()
        hits.append({
            "path": rel if exists or "*" not in rel else rel,
            "kind": "alias",
            "as_of": "",
            "one_line": f"alias '{matched}' → {a['path']}: {a['meaning'][:120]}",
            "primary_sources": "",
            "source": "alias",
            "exists": exists,
        })
    return hits


def _tokens(topic: str) -> list[str]:
    words = re.findall(r"[a-z0-9][a-z0-9-]*[a-z0-9]", topic.lower())
    return list(dict.fromkeys(research_catalog._stem(w) for w in words if w not in STOP_TOKENS))


def _score(blob: str, tokens: list[str]) -> int:
    return sum(1 for t in set(tokens) if t in blob)


def _needed(tokens: list[str]) -> int:
    return 1 if len(set(tokens)) <= 2 else 2


FRONT_AS_OF_RE = re.compile(r"(?m)^(?:as_of|last-updated|date):\s*['\"]?(20\d{2}-\d{2}-\d{2})")


def _as_of_for(rel: str, text: str, path: Path) -> str:
    found = _as_of_from_path(rel)
    if found:
        return found
    m = FRONT_AS_OF_RE.search(text[:600])
    if m:
        return m.group(1)
    return date.fromtimestamp(path.stat().st_mtime).isoformat()


def _path_score(rel: str, tokens: list[str]) -> int:
    return _score(research_catalog.searchable_path(rel).lower(), tokens)


def _subject_initiatives(root: Path, subject: set[str]) -> set[str]:
    """Initiative ids whose name carries a subject word, for a topic that names no initiative."""
    path = root / "registers" / "initiatives.csv"
    if not subject or not path.is_file():
        return set()
    with path.open(encoding="utf-8", newline="") as fh:
        return {row["id"].strip().upper() for row in csv.DictReader(fh)
                if row.get("id") and any(t in (row.get("name") or "").lower() for t in subject)}


def _linked_artifacts(root: Path, tokens: list[str]) -> set[str]:
    """Paths that an initiative whose id or name matches the topic links in its artifact columns."""
    path = root / "registers" / "initiatives.csv"
    if not tokens or not path.is_file():
        return set()
    need = _needed(tokens)
    linked: set[str] = set()
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if _score(f"{row.get('id') or ''} {row.get('name') or ''}".lower(), tokens) < need:
                continue
            for col in INITIATIVE_LINK_COLUMNS:
                for cell in re.split(r"[;\s]+", row.get(col) or ""):
                    rel = cell.strip().strip("`").lstrip("./")
                    if rel and (root / rel).is_file():
                        linked.add(rel)
    return linked


# Words that name the deliverable rather than what it is about ("insights product brief" is about insights).
ARTIFACT_WORDS = {"brief", "product", "prd", "doc", "document", "draft", "plan", "update", "page", "deck",
                  "package", "spec", "proposal", "memo", "summary", "review", "check-in", "one-pager", "v2", "v3"}


def _subject_tokens(root: Path, topic: str) -> set[str]:
    """What the topic is about, as opposed to the angle on it: the words before the first `:` or `(`, plus the
    name of any initiative the topic cites. A file whose name carries one of these is named by the topic."""
    head = re.split(r"[:(]", topic, maxsplit=1)[0]
    words = {w for w in _tokens(head) if w not in ARTIFACT_WORDS}
    ids = {m.upper() for m in INIT_RE.findall(topic)}
    path = root / "registers" / "initiatives.csv"
    if ids and path.is_file():
        with path.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                if (row.get("id") or "").strip().upper() in ids:
                    words.update(_tokens(row.get("name") or ""))
    return {w for w in words if not INIT_RE.fullmatch(w) and not COM_RE.fullmatch(w)}


def _rarity(blobs: list[str], tokens: list[str]) -> dict[str, float]:
    """Weight per token: a word in most files (a generic word in a long topic) counts for little."""
    n = len(blobs)
    return {t: math.log((n + 1) / (sum(t in b for b in blobs) + 1)) for t in set(tokens)}


COMMON_SHARE = 0.4
# Uploaded sources cited by a file the topic names, or by a register row linked to the topic's initiative, get
# their own slots: a survey or report is often relevant because the analysis that used it is.
CITED_LIMIT = 8
UPLOAD_ROOTS = ("archive/", "reference/")
CITE_RES = (
    re.compile(r"\]\(([^)\s]+)\)"),
    re.compile(r"`((?:archive|reference)/[^`]+)`"),
    re.compile(r"\(((?:archive|reference)/[^()]+?\.[A-Za-z]{2,4})\)"),
    re.compile(r"(?<![\w/(`])((?:archive|reference)/[^,;|\"'`<>\]\n]+)"),
)
EXT_END_RE = re.compile(r"\.[A-Za-z0-9]{2,5}(?=[^A-Za-z0-9]|$)")


def _resolve_cited(root: Path, base: Path, raw: str) -> str:
    """A cited path as a workspace-relative upload file, matching `%20` and space spellings of the name."""
    raw = raw.strip().strip("<>").split("#", 1)[0].rstrip(".")
    if not raw or "://" in raw:
        return ""
    for start in (base, root):
        cand = start / raw
        for name in dict.fromkeys((cand.name, unquote(cand.name), quote(cand.name, safe="()&,'-_.~"))):
            try:
                full = cand.with_name(name).resolve()
                rel = full.relative_to(root.resolve()).as_posix()
            except (ValueError, OSError):
                continue
            if full.is_file() and rel.startswith(UPLOAD_ROOTS) and not any(s in "/" + rel for s in SKIP_PARTS):
                return research_catalog.text_path_for(root, rel) or rel
    return ""


def _cited_in(root: Path, base: Path, text: str) -> set[str]:
    found = set()
    for rx in CITE_RES:
        for m in rx.finditer(text):
            raw = m.group(1)
            # A bare path may contain spaces, so try the longest prefix that ends in a file extension first.
            ends = [e.end() for e in EXT_END_RE.finditer(raw)][::-1] or [len(raw)]
            for end in ends:
                rel = _resolve_cited(root, base, raw[:end])
                if rel:
                    found.add(rel)
                    break
    return found


def _register_cited(root: Path, init_ids: set[str]) -> dict[str, int]:
    """Upload files cited by register rows that name one of the initiatives, with how many rows cite each."""
    found: dict[str, int] = {}
    if not init_ids:
        return found
    for name in REGISTER_FILES:
        path = root / "registers" / name
        if not path.is_file():
            continue
        with path.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                blob = " ".join(v or "" for v in row.values())
                if any(i in blob.upper() for i in init_ids):
                    for rel in _cited_in(root, root, blob):
                        found[rel] = found.get(rel, 0) + 1
    return found


def _search_tiers(root: Path, tokens: list[str], subject: set[str] = frozenset(),
                  init_ids: set[str] = frozenset()) -> tuple[list[dict], set[str]]:
    """Uploaded docs, then outputs, then drafts; newest first inside each tier. Directly named files rank first.
    Also returns the subject words left after dropping ones most files carry."""
    if not tokens:
        return [], set()
    need = _needed(tokens)
    path_need = min(len(set(tokens)), 2)
    linked = _linked_artifacts(root, tokens)
    files: list[tuple[str, str, Path, str, str]] = []
    for tier, dirs in SEARCH_TIERS:
        for rel_dir in dirs:
            base = root / rel_dir
            if not base.is_dir():
                continue
            for path in base.rglob("*"):
                if not path.is_file() or path.suffix.lower() not in TEXT_SUFFIXES:
                    continue
                rel = path.relative_to(root).as_posix()
                if any(s in "/" + rel for s in SKIP_PARTS):
                    continue
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")[:4000]
                except OSError:
                    continue
                files.append((tier, rel, path, text, f"{research_catalog.searchable_path(rel)} {text}".lower()))
    every = _rarity([f[4] for f in files], list(tokens) + list(subject))
    weights = {t: every[t] for t in set(tokens)}
    subject = {t for t in subject if every[t] > math.log(1 / COMMON_SHARE)}

    def path_named(rel: str) -> bool:
        path_l = research_catalog.searchable_path(rel).lower()
        return _path_score(rel, tokens) >= path_need or any(t in path_l for t in subject)

    # cited path -> (how many files or register rows cite it, newest citing file date)
    init_ids = set(init_ids) or _subject_initiatives(root, subject)
    cited: dict[str, tuple[int, str]] = {rel: (n, "") for rel, n in _register_cited(root, init_ids).items()}
    for tier, rel, path, text, _blob in files:
        if tier != "uploaded" and (rel in linked or path_named(rel)):
            try:
                body = path.read_text(encoding="utf-8", errors="replace")[:200_000]
            except OSError:
                continue
            when = _as_of_for(rel, text, path)
            for c in _cited_in(root, path.parent, body):
                n, newest = cited.get(c, (0, ""))
                cited[c] = (n + 1, max(newest, when))
    out: list[dict] = []
    for tier, _dirs in SEARCH_TIERS:
        found: list[dict] = []
        for _tier, rel, path, text, blob in (f for f in files if f[0] == tier):
            score = _score(blob, tokens)
            if score < need and rel not in linked and rel not in cited and not path_named(rel):
                continue
            path_l = research_catalog.searchable_path(rel).lower()
            path_score = _path_score(rel, tokens)
            named = "linked" if rel in linked else "path" if path_named(rel) else "cited" if rel in cited else ""
            as_of = _as_of_for(rel, text, path)
            derived = tier == "derived"
            found.append({
                "named": named,
                "path_score": path_score,
                "path_weight": sum(w for t, w in weights.items() if t in path_l),
                "weight": sum(w for t, w in weights.items() if t in blob),
                "path": rel,
                "as_of": as_of,
                "one_line": _first_heading(text),
                "age_days": _age_days(as_of),
                "source": "scan",
                "tier": tier,
                "score": score,
                "kind": _guess_kind(rel, text),
                "primary_sources": "",
                "derived": derived,
                "evidence": not derived,
                "stale_since": "",
            })
        found.sort(key=lambda h: (h["weight"], h["as_of"]), reverse=True)
        named = sorted((h for h in found if h["named"] in ("linked", "path")),
                       key=lambda h: (h["named"] == "linked", h["path_weight"], h["weight"]),
                       reverse=True)[:NAMED_LIMIT]
        by_cite = sorted((h for h in found if h["named"] == "cited"),
                         key=lambda h: (*cited[h["path"]], h["weight"]), reverse=True)[:CITED_LIMIT]
        top = named + by_cite + [h for h in found if not h["named"]][: TIER_LIMITS[tier]]
        top.sort(key=lambda h: h["as_of"], reverse=True)
        for h in top:
            del h["path_weight"], h["weight"]
        out.extend(top)
    return out, subject


def _register_hits(root: Path, tokens: list[str], sources: list[dict]) -> list[dict]:
    """Register rows that match, as an index only. A row is flagged stale when a newer source it cites, or a newer
    source that cites its id, is among the hits."""
    if not tokens:
        return []
    need = _needed(tokens)
    rows: list[dict] = []
    for name in REGISTER_FILES:
        path = root / "registers" / name
        if not path.is_file():
            continue
        with path.open(encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                blob = " ".join(v or "" for v in row.values()).lower()
                score = _score(blob, tokens)
                if score < need:
                    continue
                row_id = (row.get("id") or row.get("evidence_id") or "").strip()
                row_date = next(((row.get(c) or "").strip()[:10] for c in REGISTER_DATE_COLUMNS if (row.get(c) or "").strip()), "")
                text = next((row.get(c) for c in ("decision", "risk", "description", "name", "exact_observation") if row.get(c)), "")
                rows.append({"path": f"registers/{name}#{row_id}", "as_of": row_date, "one_line": (text or "")[:140],
                             "age_days": _age_days(row_date), "source": "register", "tier": "register-index",
                             "score": score, "kind": "register", "primary_sources": "", "derived": False,
                             "evidence": False, "stale_since": "", "cells": blob})
    rows.sort(key=lambda h: (h["score"], h["as_of"]), reverse=True)
    rows = rows[:REGISTER_LIMIT]
    for row in rows:
        row_id = row["path"].split("#", 1)[1].lower()
        newer = []
        for src in sources:
            if not row["as_of"] or not src.get("evidence", True) or (src.get("as_of") or "") <= row["as_of"]:
                continue
            if src["path"].lower() in row["cells"]:
                newer.append((src, "the row cites it"))
                continue
            try:
                text = (root / src["path"]).read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                continue
            if row_id and re.search(r"\b" + re.escape(row_id) + r"\b", text):
                newer.append((src, f"it cites {row_id.upper()}"))
        if newer:
            best, why = max(newer, key=lambda pair: pair[0]["as_of"])
            row["stale_vs"] = best["path"]
            row["stale_vs_as_of"] = best["as_of"]
            row["stale_kind"] = why
        del row["cells"]
    return rows


def _guess_kind(path: str, text: str = "") -> str:
    blob = f"{path} {text}".lower()
    for kind, hints in KIND_HINTS:
        if any(h in blob for h in hints):
            return kind
    return "other"


def _as_of_from_path(path: str) -> str:
    m = DATE_RE.search(path)
    return m.group(1) if m else ""


def _first_heading(text: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            return re.sub(r"^#+\s*", "", s)[:160]
    for line in text.splitlines():
        if line.strip():
            return line.strip()[:160]
    return ""


def _age_days(as_of: str) -> int | None:
    if not as_of:
        return None
    try:
        d = date.fromisoformat(as_of[:10])
        return (date.today() - d).days
    except ValueError:
        return None


def _init_last_updated(root: Path, init_id: str) -> str:
    path = root / "registers" / "initiatives.csv"
    if not path.is_file() or not init_id:
        return ""
    with path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            if (row.get("id") or "").strip().upper() == init_id.upper():
                return (row.get("last_updated") or "").strip()
    return ""


def _index_hits(root: Path, tokens: list[str], init_id: str) -> list[dict]:
    out = []
    for r in analysis_index.read_rows(root):
        blob = " ".join(
            [
                r.get("topic_key", ""),
                r.get("initiative_ids", ""),
                r.get("kind", ""),
                r.get("path", ""),
                r.get("one_line", ""),
            ]
        ).lower()
        if init_id and init_id.lower() in blob:
            match = True
        elif tokens:
            match = any(t in blob for t in tokens)
        else:
            match = False
        if not match:
            continue
        as_of = r.get("as_of_date") or _as_of_from_path(r.get("path", ""))
        rel = r.get("path") or ""
        derived = rel.startswith("drafts/") or rel.startswith("prototypes/")
        out.append(
            {
                "path": rel,
                "as_of": as_of,
                "one_line": r.get("one_line", ""),
                "age_days": _age_days(as_of),
                "source": "index",
                "kind": r.get("kind", "other"),
                "primary_sources": r.get("primary_sources", ""),
                "derived": derived,
                "evidence": not derived,
                "stale_since": (r.get("stale_since") or "").strip(),
            }
        )
    return out


CATALOG_LIMIT = 10
CATALOG_POOL = 100_000
# Uploads from the last RECENT_DAYS that match the topic get their own slots: a capture often has a generic
# title ("Clipboard capture") and would otherwise lose to older documents that name the topic.
RECENT_DAYS = 14
RECENT_LIMIT = 6


def _catalog_hits(root: Path, topic: str, subject: set[str] = frozenset()) -> list[dict]:
    """Research-catalog rows for the topic, matched on related terms and the full text. Rows whose name or title
    carries the subject come first, then recent uploads, then the best-weighted rest."""
    try:
        pool = research_catalog.search(root, topic, limit=CATALOG_POOL)
    except Exception:
        return []
    named: dict[bool, list] = {True: [], False: []}
    recent, rest = [], []
    for r in pool:
        title = f"{research_catalog.searchable_path(r['path'])} {r.get('title', '')}".lower()
        upload = r["path"].startswith(UPLOAD_ROOTS)
        try:
            age = (date.today() - date.fromtimestamp((root / r["path"]).stat().st_mtime)).days
        except OSError:
            age = None
        if subject and any(t in title for t in subject) and r["covered"] >= 2:
            named[upload].append(r)
        elif upload and age is not None and age <= RECENT_DAYS and r["covered"] >= max(2, r["of"] // 3):
            recent.append((age, r))
        elif r["covered"] >= max(1, (r["of"] + 1) // 2):
            rest.append(r)
    recent = [r for _age, r in sorted(recent, key=lambda x: (x[0], -x[1]["weight"]))]
    rows = named[True][:NAMED_LIMIT] + named[False][:NAMED_LIMIT] + recent[:RECENT_LIMIT] + rest[:CATALOG_LIMIT]
    out = []
    for r in rows:
        rel = r["path"]
        as_of = r.get("source_date") or _as_of_from_path(rel)
        out.append({
            "path": rel,
            "as_of": as_of,
            "one_line": f"{r.get('title', '')} ({r['covered']}/{r['of']} terms)",
            "age_days": _age_days(as_of),
            "source": "catalog",
            "tier": "uploaded" if rel.startswith(("archive/", "reference/")) else "output",
            "kind": r.get("kind") or "other",
            "primary_sources": "",
            "derived": False,
            "evidence": True,
            "stale_since": "",
        })
    return out


def _repo_map_rows(root: Path, tokens: list[str]) -> list[dict]:
    path = root / "reference" / "repo-map.md"
    profiles = root / "state" / "repo-profiles.json"
    rows: list[dict] = []
    if profiles.is_file():
        try:
            data = json.loads(profiles.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            data = {}
        surfaces = data.get("surfaces") or {}
        for surface, candidates in surfaces.items():
            if tokens and not any(t in surface.lower() for t in tokens):
                # keep broad surfaces if topic empty-ish
                if len(tokens) > 2 and not any(t in surface.lower() for t in tokens[:3]):
                    continue
            if isinstance(candidates, list) and candidates:
                top = candidates[0]
                rows.append(
                    {
                        "surface": surface,
                        "repo": top.get("name"),
                        "role": top.get("role"),
                        "commit": top.get("commit"),
                        "as_of": top.get("commit_date"),
                    }
                )
        if rows:
            return rows[:12]
    if path.is_file():
        rows.append({"surface": "(see reference/repo-map.md)", "repo": "", "role": "map", "commit": "", "as_of": ""})
    return rows


def _recommendation(hits: list[dict], newer_signals: list[str]) -> str:
    if not hits:
        return "investigate"
    if newer_signals:
        return "reuse_and_refresh"
    return "reuse"


def _log_preflight(root: Path, topic: str, recommendation: str, hit_count: int, allow_repos: bool) -> None:
    log = root / "logs" / "context-preflight.csv"
    log.parent.mkdir(parents=True, exist_ok=True)
    new = not log.is_file()
    with log.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        if new:
            w.writerow(["timestamp", "topic", "recommendation", "hit_count", "allow_repos"])
        w.writerow(
            [
                datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                topic,
                recommendation,
                hit_count,
                "yes" if allow_repos else "no",
            ]
        )


def run_preflight(
    root: Path,
    topic: str,
    init_id: str = "",
    allow_repos: bool = False,
    verify: bool = False,
) -> dict:
    tokens = _tokens(topic)
    if init_id:
        tokens = list(dict.fromkeys(tokens + [init_id.lower()]))
    # pull INIT/COM from topic text
    for m in INIT_RE.findall(topic):
        init_id = init_id or m.upper()
        tokens.append(m.lower())
    for m in COM_RE.findall(topic):
        tokens.append(m.lower())

    alias_hits = _alias_hits(root, topic)
    index_hits = _index_hits(root, tokens, init_id)
    init_ids = {m.upper() for m in INIT_RE.findall(topic)} | ({init_id.upper()} if init_id else set())
    scan_hits, subject = _search_tiers(root, tokens, _subject_tokens(root, topic), init_ids)
    tier_hits = _catalog_hits(root, topic, subject) + scan_hits
    for h in index_hits:
        h["tier"] = "derived" if h.get("derived") else "output"
    # merge: aliases (name resolution), uploaded docs, outputs (index rows with the scan, newest first), drafts
    seen: set[str] = set()
    hits: list[dict] = []
    for h in alias_hits:
        p = h.get("path") or ""
        if p and p not in seen:
            hits.append(h)
            seen.add(p)
    for tier, _dirs in SEARCH_TIERS:
        group: list[dict] = []
        catalog_first = sorted((x for x in tier_hits if x["tier"] == tier),
                               key=lambda x: x.get("source") != "catalog")
        for h in [x for x in index_hits if x["tier"] == tier] + catalog_first:
            p = h.get("path") or ""
            if p and p not in seen:
                group.append(h)
                seen.add(p)
        group.sort(key=lambda x: x.get("as_of") or "", reverse=True)
        hits.extend(group)
    register_hits = _register_hits(root, tokens, hits)

    newer_signals: list[str] = []
    if verify:
        newer_signals.append("PM asked verify")
    for hit in hits:
        stale_since = (hit.get("stale_since") or "").strip()
        if stale_since:
            newer_signals.append(f"stale_since {stale_since} on {hit.get('path')}")
            break
    init_lu = _init_last_updated(root, init_id)
    if init_lu and hits:
        for h in hits:
            as_of = h.get("as_of") or ""
            if as_of and init_lu[:10] > as_of[:10]:
                newer_signals.append(f"INIT {init_id} last_updated {init_lu} after analysis {as_of}")
                break
    # newer scan file same kind
    by_kind: dict[str, list] = {}
    for h in hits:
        by_kind.setdefault(h.get("kind") or "other", []).append(h)
    for kind, group in by_kind.items():
        dated = sorted(
            [g for g in group if g.get("as_of")],
            key=lambda x: x["as_of"],
            reverse=True,
        )
        if len(dated) >= 2 and dated[0]["as_of"] > dated[-1]["as_of"]:
            if dated[0]["source"] == "scan" and dated[-1]["source"] == "index":
                newer_signals.append(f"newer {kind} digest {dated[0]['path']} vs indexed {dated[-1]['path']}")

    for row in register_hits:
        if row.get("stale_vs"):
            newer_signals.append(
                f"register row {row['path']} ({row['as_of']}) is older than {row['stale_vs']} "
                f"({row['stale_vs_as_of']}, {row['stale_kind']}): answer from the source"
            )
    recommendation = _recommendation(hits, newer_signals)
    hits = hits + register_hits
    # allow_repos: empty cache, refresh, or explicit flag
    if allow_repos or recommendation in ("investigate", "reuse_and_refresh"):
        allow = True
    else:
        allow = False

    repo_rows = _repo_map_rows(root, tokens)
    # refresh repo profiles if script present and HEAD drifted
    try:
        import repo_profile  # noqa: WPS433

        repo_profile.ensure_profiles(root)
        repo_rows = _repo_map_rows(root, tokens)
    except Exception:
        pass

    marker = {
        "topic": topic,
        "init": init_id,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "keywords": tokens,
        "hits": hits,
        "newer_signals": newer_signals,
        "recommendation": recommendation,
        "allow_repos": allow,
        "repo_map": repo_rows,
    }
    state = root / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / ".context-preflight.json").write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
    _log_preflight(root, topic, recommendation, len(hits), allow)
    return marker


def backfill_scan(root: Path) -> int:
    n = 0
    for rel_dir in SCAN_DIRS:
        base = root / rel_dir
        if not base.is_dir():
            continue
        for path in base.rglob("*.md"):
            if not path.is_file():
                continue
            rel = path.relative_to(root).as_posix()
            try:
                text = path.read_text(encoding="utf-8", errors="replace")[:3000]
            except OSError:
                continue
            as_of = _as_of_from_path(rel) or date.fromtimestamp(path.stat().st_mtime).isoformat()
            kind = _guess_kind(rel, text)
            topic_key = "|".join(
                sorted(
                    {
                        t
                        for t in re.split(r"[^\w-]+", Path(rel).stem.lower())
                        if len(t) > 2 and t not in {"the", "and", "for", "with"}
                    }
                )[:8]
            )
            inits = ";".join(sorted(set(INIT_RE.findall(text)))[:5])
            if analysis_index.append_row(
                root,
                topic_key=topic_key or kind,
                path=rel,
                kind=kind,
                as_of_date=as_of,
                one_line=_first_heading(text),
                primary_sources="",
                initiative_ids=inits,
                source_workflow="backfill-scan",
            ):
                n += 1
                print(f"+ {rel}")
    print(f"backfill_appended={n}")
    return n


def print_marker(marker: dict) -> None:
    print(f"topic={marker.get('topic')}")
    print(f"recommendation={marker.get('recommendation')}")
    print(f"allow_repos={'yes' if marker.get('allow_repos') else 'no'}")
    hits = marker.get("hits") or []
    print(f"hits={len(hits)}")
    print("order: uploaded docs, then outputs (newest first), then drafts; registers last, as an index only. "
          "Cite the source file, not the register row.")
    for h in hits:
        prim = h.get("primary_sources") or "(none recorded)"
        derived = " derived" if h.get("derived") else ""
        non_evidence = " non-evidence" if h.get("evidence") is False else ""
        stale = f" stale_since={h.get('stale_since')}" if h.get("stale_since") else ""
        tier = f" tier={h.get('tier')}" if h.get("tier") else ""
        named = f" named={h.get('named')}" if h.get("named") else ""
        print(
            f"  [{h.get('source')}]{tier}{named}{derived}{non_evidence}{stale} {h.get('path')} | as_of={h.get('as_of')} "
            f"| age_days={h.get('age_days')} | {h.get('one_line')}"
        )
        if h.get("stale_vs"):
            print(f"    STALE: older than {h['stale_vs']} ({h['stale_vs_as_of']}); use the source")
        print(f"    primary_sources: {prim}")
    for s in marker.get("newer_signals") or []:
        print(f"newer_signal: {s}")
    for r in marker.get("repo_map") or []:
        print(
            f"repo_map: surface={r.get('surface')} repo={r.get('repo')} "
            f"role={r.get('role')} commit={r.get('commit')} as_of={r.get('as_of')}"
        )
    print("PREFLIGHT_OK" if hits else "PREFLIGHT_EMPTY")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", required=True)
    p.add_argument("--topic", default="")
    p.add_argument("--init", default="")
    p.add_argument("--allow-repos", action="store_true")
    p.add_argument("--verify", action="store_true", help="PM asked to verify against newer sources")
    p.add_argument("--backfill-scan", action="store_true")
    args = p.parse_args(argv)

    root = Path(os.path.expanduser(args.root)).resolve()
    if not root.is_dir():
        print(f"ERROR: root not found: {root}", file=sys.stderr)
        return 2

    analysis_index.ensure_index(root)

    if args.backfill_scan:
        backfill_scan(root)
        if not args.topic:
            return 0

    if not args.topic:
        print("ERROR: --topic required (or use --backfill-scan alone)", file=sys.stderr)
        return 2

    marker = run_preflight(
        root,
        args.topic,
        init_id=args.init,
        allow_repos=args.allow_repos,
        verify=args.verify,
    )
    print_marker(marker)
    return 0


if __name__ == "__main__":
    sys.exit(main())
