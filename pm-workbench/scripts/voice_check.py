#!/usr/bin/env python3
"""Run the voice check on one or more drafts and record that it ran.

  python3 scripts/voice_check.py <file> [<file> ...]
  python3 scripts/voice_check.py --root <workspace> <file>

Two passes, cheapest first:
  1. A mechanical pre-pass for the known AI-voice tells. Any hit fails the file (exit 1) and the model is not
     called, so a draft with an obvious tell costs nothing to reject.
  2. The model judge in scripts/check_voice.py, which asks scripts/alt_model.py for the voice-check lane
     (the cheap tier named in .claude/workflows/_protocol.md) and falls back as that script does.

A pass records the file's path, sha256 and a timestamp in state/hooks/voice-checks.json under the workspace root.
The Cursor writing gate (.cursor/hooks/writing_gate.py) accepts the check only while the file's bytes still match
that hash, so any later edit means running this again.

The judge runs only on human-facing documents: files under outputs/ and drafts/, README.md, GETTING-STARTED.md,
BENEFITS.md and SETUP.md at any depth, or a file with an `audience:` line in its front matter. Kit files (workflows, SKILL.md, rules, TOOLS.md, starter-files.md, reference/templates/, company
staging) print "agent-facing, not voice-checked", and any other path prints "not a human-facing output". Both exit 0
and record nothing, so they are neither a pass nor a fail. The rule is check_voice.agent_facing_reason.

Exit 0 every file passed or was skipped as not human-facing; 1 a finding; 2 the judge could not run (nothing is recorded as a pass).
Set CHECK_VOICE_REPLY to a JSON reply to skip the model (tests).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_voice  # noqa: E402

MARKS = Path("state") / "hooks" / "voice-checks.json"

BANNED = ("robust", "streamline", "leverage", "seamless", "comprehensive")
BANNED_RE = re.compile(r"\b(" + "|".join(BANNED) + r")(?:s|d|ed|ing)?\b", re.I)
# Template headers the workflow names as tells unless the PM asked for that shape (_protocol.md, External copy voice).
TEMPLATE_HEADERS = ("key takeaways", "takeaways", "action items", "actions")
HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*?)\s*#*\s*$")
NOT_X_ITS_Y_RE = re.compile(r"\b(?:it|this|that)(?:'s| is|’s) not\b[^.\n]{0,100}?[,;:—–-]\s*(?:it|this|that)(?:'s| is|’s)\b", re.I)
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _prose_lines(text: str) -> list[str]:
    """Lines to scan: no front matter, fenced code, quotes, link targets, inline code or URLs."""
    body = check_voice.FRONT_RE.sub("", text, count=1)
    body = check_voice.FENCE_RE.sub("\n", body)
    if "<" in body and ">" in body:
        body = check_voice.TAG_RE.sub(" ", body)
    lines = []
    for raw in body.splitlines():
        line = check_voice._line_for_ai_speak(raw)
        if line is not None:
            lines.append(check_voice._PATH_RE.sub(" ", line))
    return lines


def mechanical_findings(text: str, names: tuple[str, ...] = ()) -> list[str]:
    """``names`` are the exact-case product names from writing-style.md ``## Product names`` (check_voice.product_names).

    A listed name is masked before the banned-word and filler checks, so a product named like a banned word passes
    while the lowercase adjective is still flagged."""
    found: list[str] = []
    seen: set[str] = set()

    def add(line: str, why: str) -> None:
        key = f"{why}|{line}"
        if key not in seen:
            seen.add(key)
            found.append(f"  - {line[:160]} ({why})")

    lines = _prose_lines(text)
    for line in lines:
        m = HEADING_RE.match(line)
        if m and re.sub(r"[^a-z ]", "", m.group(1).lower()).strip() in TEMPLATE_HEADERS:
            add(line, "template header; say it in the prose unless the PM asked for this shape")
        banned = BANNED_RE.search(check_voice._mask_names(line, names))
        if banned:
            add(line, f"banned word: {banned.group(0)}")
        if len(re.findall(r"[—–]", line)) >= 2:
            add(line, "em-dash chain")
        if NOT_X_ITS_Y_RE.search(line):
            add(line, "contrast framing: not X, it's Y")
        sentences = [s for s in SENTENCE_RE.split(line) if s.strip()]
        words = [re.findall(r"[\w'’-]+", s) for s in sentences]
        for i, w in enumerate(words):
            if len(w) == 3 and len(sentences) == 1 and not re.search(r"\d", sentences[0]) and sentences[0].count(",") == 2:
                add(line, "rule-of-three rhythm (three bare items as a sentence)")
            if i + 2 < len(words) and all(0 < len(x) <= 5 for x in words[i:i + 3]) and \
                    len({x[0].lower() for x in words[i:i + 3]}) == 1:
                add(" ".join(sentences[i:i + 3]), "rule-of-three rhythm (three short sentences with the same opening)")
    for note in check_voice.ai_speak_notes(text, names):
        # check_voice's list also carries announcement labels, slogan cadence and filler. Its plain-contrast hints
        # ("X, not Y", "rather than", "instead of", "this is not") stay hints for the judge: they are ordinary prose.
        if any(soft in note.why for soft in ("(X, not Y)", "(rather than)", "(instead of)", "(this is not)")):
            continue
        add(note.quote, note.why)
    return found


def file_digest(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def record(root: Path, rel: str, digest: str, status: str, note: str = "") -> None:
    marks_path = root / MARKS
    marks_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        marks = json.loads(marks_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        marks = {}
    marks[rel] = {
        "hash": digest,
        "status": status,
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        "task": "voice-check",
        "note": note[:200],
    }
    marks_path.write_text(json.dumps(marks, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def check_one(root: Path, raw: str) -> int:
    path = Path(raw)
    if not path.is_absolute():
        path = root / raw
    if not path.is_file():
        print(f"voice check did not run: {raw} is not a file")
        return 2
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        rel = path.name
    # .claude/ is often a symlink into the kit, so resolve() can drop the folder name; test the path as typed too.
    text = path.read_text(encoding="utf-8", errors="replace")
    skip = check_voice.agent_facing_reason(rel, text, os.path.relpath(path.absolute(), root), path.absolute().as_posix())
    if skip:
        # Not a pass and not a fail: nothing is recorded, so the writing gate never counts it as checked.
        print(f"{rel}: {skip}. This is neither a pass nor a fail; nothing was recorded.")
        return 0
    digest = file_digest(path)
    findings = mechanical_findings(text, check_voice.product_names(root))
    if findings:
        record(root, rel, digest, "fail", "mechanical")
        print(f"VOICE (mechanical) in {rel}: fix every line below, then run this again.")
        print("\n".join(findings))
        return 1
    verdict = check_voice.check_file(path, root)
    if verdict.unavailable and not verdict.notes:
        record(root, rel, digest, "unavailable", verdict.unavailable)
        print(check_voice.report(rel, verdict))
        print("Nothing was recorded as a pass. Run this again; do not skip it.")
        return 2
    if not verdict.ok:
        record(root, rel, digest, "fail", "judge")
        print(check_voice.report(rel, verdict))
        return 1
    record(root, rel, digest, "pass")
    print(f"voice check passed: {rel} (recorded for sha256 {digest[:12]}; an edit invalidates it)")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    root = Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    if args[:1] == ["--root"]:
        if len(args) < 3:
            print("usage: voice_check.py [--root <workspace>] <file> ...", file=sys.stderr)
            return 2
        root = Path(args[1]).expanduser()
        args = args[2:]
    if not args:
        print("usage: voice_check.py [--root <workspace>] <file> ...", file=sys.stderr)
        return 2
    root = root.resolve()
    if (os.environ.get("CHECK_VOICE_REPLY") or os.environ.get("CHECK_VOICE_DISABLE")) and \
            os.environ.get("VOICE_CHECK_TEST") != "1":
        print("voice check refused: CHECK_VOICE_REPLY / CHECK_VOICE_DISABLE skip the judge and are for tests only. "
              "Unset them and run again.")
        return 2
    codes = [check_one(root, a) for a in args]
    return 1 if 1 in codes else (2 if 2 in codes else 0)


if __name__ == "__main__":
    sys.exit(main())
