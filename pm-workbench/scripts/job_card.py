#!/usr/bin/env python3
"""Job card: the scope a big job states before it writes, and the PM's OK on it.

Restored 2026-12-01 from the Oct 20 reset, which archived it with the other Oct 16 gates. The usage review found the
two largest correction themes were the assistant doing more than asked and acting before reading what it had, and
this card is the check for both. Now:

- A job card names the job, audience, due date, stop rule, streams (what may be written), what was read,
  values to keep, assumptions, and the PM's ``approved:`` line.
- A dispatch of two or more subagents, or a write to a gated folder, needs a card that is complete and approved.
- With ``enforce: on``, a write whose path matches none of the streams is blocked.
- Several jobs can run at once. Each job keeps its own card at ``state/job-cards/<job>.md``; the older single
  ``state/job-card.md`` still works and counts as one more card. A gate passes when ANY complete, approved card covers
  the write (a dispatch passes when any complete approved card exists). A pending card never blocks another job's
  writes and still blocks its own streams. ``streams:`` takes commas or semicolons between entries.

    enforce: on
    job: One sentence finish line
    audience: who will read the result
    due: 2026-10-16
    stop: Do not start a workstream that is not listed
    streams: roadmap, release notes
    read: uploads/x.pdf, the roadmap page, repos/web-app
    keep: the quarter on each item, owners, dates the PM gave
    assumptions: none
    approved: PM, 2026-12-01 (the PM's words, e.g. "go")
    draft: outputs/strategy/2026-12-02-roadmap.md
    checkpoint: 10
    status: active

`draft:` names the one file the PM can open while the job runs. With it, the card also makes the job show its work:
after approval the first write is an outline at that path, and no more than `checkpoint:` read calls (default 10,
3 to 30, or `off`) may go by without the draft changing. `status: done` or `paused` ends it, and a card whose draft
and card file are both untouched for 12 hours is treated as finished. A card with no `draft:` line never gates reads.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path

GATED_PREFIXES = (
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
REQUIRED = ("job", "audience", "stop", "streams", "read", "keep", "approved")
DEFAULT_CHECKPOINT = 10
MIN_CHECKPOINT, MAX_CHECKPOINT = 3, 30
STALE_HOURS = 12


@dataclass
class JobCard:
    enforce: bool
    job: str
    audience: str
    due: str
    stop: str
    streams: tuple[str, ...]
    read: str = ""
    keep: str = ""
    assumptions: str = ""
    approved: str = ""
    draft: str = ""
    checkpoint: str = ""
    status: str = ""
    source: str = ""  # workspace-relative path of the card file, for messages and staleness

    def missing_fields(self) -> list[str]:
        blank = []
        for name in REQUIRED:
            value = getattr(self, name)
            if name == "streams":
                if not value:
                    blank.append(name)
            elif not str(value).strip():
                blank.append(name)
        return blank


LEGACY_CARD = "state/job-card.md"
CARD_DIR = "state/job-cards"


def card_path(root: Path) -> Path:
    return root / "state" / "job-card.md"


def card_paths(root: Path) -> list[Path]:
    """Every card file: the legacy single card first, then each state/job-cards/*.md (sorted)."""
    paths = [card_path(root)] if card_path(root).is_file() else []
    folder = root / "state" / "job-cards"
    if folder.is_dir():
        paths += sorted(p for p in folder.glob("*.md") if p.is_file() and not p.name.startswith(("_", ".")) and p.name.lower() != "readme.md")
    return paths


def _fields(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line or line.startswith("#"):
            continue
        key, value = line.split(":", 1)
        found[key.strip().lower()] = value.strip()
    return found


def parse_card(text: str, source: str = "") -> JobCard:
    fields = _fields(text)
    raw = fields.get("streams") or ""
    streams = tuple(part.strip() for part in re.split(r"[,;]", raw) if part.strip())
    return JobCard(
        enforce=(fields.get("enforce") or "").lower() == "on",
        job=fields.get("job") or "",
        audience=fields.get("audience") or "",
        due=fields.get("due") or "",
        stop=fields.get("stop") or "",
        streams=streams,
        read=fields.get("read") or "",
        keep=fields.get("keep") or "",
        assumptions=fields.get("assumptions") or "",
        approved=fields.get("approved") or "",
        draft=fields.get("draft") or "",
        checkpoint=fields.get("checkpoint") or "",
        status=fields.get("status") or "",
        source=source,
    )


def load_card(root: Path) -> JobCard | None:
    path = card_path(root)
    if not path.is_file():
        return None
    return parse_card(path.read_text(encoding="utf-8", errors="replace"), LEGACY_CARD)


def load_cards(root: Path) -> list[JobCard]:
    """All cards: legacy state/job-card.md first, then state/job-cards/*.md. An unreadable file is skipped."""
    cards = []
    for path in card_paths(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        try:
            source = path.relative_to(root).as_posix()
        except ValueError:
            source = path.name
        cards.append(parse_card(text, source))
    return cards


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def gated(relative: str) -> bool:
    rel = relative.replace("\\", "/")
    if rel == "state/job-card.md" or rel.startswith(("outputs/monthly/", "outputs/usage/", "outputs/daily/")):
        return False
    return rel.startswith(GATED_PREFIXES)


def stream_block(relative: str, card: JobCard | None) -> list[str]:
    """Findings for a write. Empty when the card is absent or not enforcing."""
    if card is None or not card.enforce or not gated(relative):
        return []
    missing = card.missing_fields()
    if missing:
        return [f"job card is on but incomplete: {', '.join(missing)}"]
    path_key = _norm(relative)
    if any(_norm(stream) and _norm(stream) in path_key for stream in card.streams):
        return []
    listed = ", ".join(card.streams)
    return [
        f"workstream not on the job card ({listed}). "
        "Add the stream only after the PM expands the job. Do not start it in this write."
    ]


def check_card(card: JobCard | None) -> list[str]:
    if card is None:
        return ["state/job-card.md is missing. Write it before the work starts."]
    if not card.enforce:
        return ["job card enforce is not on."]
    missing = card.missing_fields()
    if missing:
        return [f"job card missing: {', '.join(missing)}"]
    if card.approved.strip().lower() in ("", "pending", "no", "not yet"):
        return ["job card is not approved yet: show it to the PM and record their OK on the approved: line."]
    return []


def is_approved(card: JobCard | None) -> bool:
    return bool(card) and card.approved.strip().lower() not in ("", "pending", "no", "not yet")


def checkpoint_budget(card: JobCard) -> int | None:
    """Read calls allowed between draft updates, or None when the PM turned the checkpoint off."""
    raw = (card.checkpoint or "").strip().lower()
    if raw in ("off", "none", "no", "0"):
        return None
    try:
        return max(MIN_CHECKPOINT, min(MAX_CHECKPOINT, int(raw)))
    except ValueError:
        return DEFAULT_CHECKPOINT


def draft_path(card: JobCard, root: Path) -> Path | None:
    raw = (card.draft or "").strip().strip("`\"'")
    if not raw or raw.lower() in ("none", "n/a"):
        return None
    path = Path(raw)
    return path if path.is_absolute() else root / path


def on_stream(relative: str, card: JobCard) -> bool:
    """True when a path is in a gated folder and matches one of the card's streams."""
    if not gated(relative):
        return False
    key = _norm(relative)
    return any(_norm(stream) and _norm(stream) in key for stream in card.streams)


def job_active(card: JobCard | None, root: Path, now: float | None = None) -> bool:
    """True while the job is the one being worked: an enforced, approved card that names a draft, not done or
    paused, and touched (card or draft) within STALE_HOURS. A card from before `draft:` existed is never active."""
    if card is None or not card.enforce or not is_approved(card) or draft_path(card, root) is None:
        return False
    if card.status.strip().lower() in ("done", "paused", "complete", "finished"):
        return False
    stamps = []
    own_file = root / card.source if card.source else card_path(root)
    for path in (own_file, draft_path(card, root)):
        try:
            stamps.append(path.stat().st_mtime)
        except OSError:
            pass
    return bool(stamps) and (now or time.time()) - max(stamps) <= STALE_HOURS * 3600


def card_name(card: JobCard) -> str:
    return card.source or LEGACY_CARD


def card_ok(card: JobCard) -> bool:
    """Complete, enforcing and approved: the card can cover a write or a dispatch."""
    return not check_card(card)


def active_cards(cards: list[JobCard], root: Path, now: float | None = None) -> list[JobCard]:
    """Cards whose job is being worked (see job_active). The checkpoint gate runs when any card is active."""
    return [card for card in cards if job_active(card, root, now)]


def check_cards(cards: list[JobCard]) -> list[str]:
    """Findings for a dispatch. Empty when at least one card is complete and approved; otherwise each card's
    problems, tagged with its file when there is more than one card."""
    if not cards:
        return check_card(None)
    if any(card_ok(card) for card in cards):
        return []
    if len(cards) == 1:
        return check_card(cards[0])
    return [f"{card_name(card)}: {problem}" for card in cards for problem in check_card(card)]


def write_block(relative: str, cards: list[JobCard]) -> list[str]:
    """Findings for a write to a gated folder. Empty when at least one complete, approved, enforcing card has a
    stream that matches the path. A pending or incomplete card never blocks a write another approved card covers."""
    if not gated(relative):
        return []
    if not cards:
        return check_card(None)
    ok = [card for card in cards if card_ok(card)]
    for card in ok:
        if not stream_block(relative, card):
            return []
    if not ok:
        return check_cards(cards)
    if len(cards) == 1:
        return stream_block(relative, ok[0])
    listed = "; ".join(f"{card_name(card)} ({', '.join(card.streams)})" for card in ok)
    findings = [
        f"workstream not on any approved job card. Approved cards and their streams: {listed}. "
        "Add the stream only after the PM expands that job. Do not start it in this write."
    ]
    for card in cards:
        if card not in ok and on_stream(relative, card):
            reasons = "; ".join(check_card(card))
            findings.append(f"{card_name(card)} covers this path but is not usable yet: {reasons}")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the job cards.")
    parser.add_argument("--root", default=".")
    parser.add_argument("command", nargs="?", default="check", choices=("check",))
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    cards = load_cards(root)
    if not any(card_ok(card) for card in cards):
        print("JOB CARD BLOCKED", file=sys.stderr)
        if not cards:
            print(f"  - {check_card(None)[0]}", file=sys.stderr)
        for card in cards:
            for line in check_card(card):
                print(f"  - {card_name(card)}: {line}", file=sys.stderr)
        return 2
    ok = [card for card in cards if card_ok(card)]
    streams = ", ".join(stream for card in ok for stream in card.streams)
    print(f"job-card: ok streams={streams} cards={len(ok)}/{len(cards)} approved")
    for card in cards:
        if not card_ok(card):
            print(f"  not usable: {card_name(card)}: {'; '.join(check_card(card))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
