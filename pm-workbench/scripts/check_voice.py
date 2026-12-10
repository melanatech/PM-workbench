#!/usr/bin/env python3
"""Judge whether a team-facing draft is easy for its reader to read.

The model judge decides. It reads the prose against the External writing
section of ``reference/context/writing-style.md`` when that file has one,
otherwise a short generic rubric. A phrase list (contrastive negation,
announcement labels, brochure filler, slogan cadence) finds candidate lines
and hands them to the judge as hints. A phrase hit never fails a draft by
itself. Quoted lines and fenced code are skipped for the hints.

  python3 scripts/check_voice.py <file> [<file> ...]
  python3 scripts/check_voice.py --root <live> <file>
  python3 scripts/check_voice.py --patterns-only <file>

Exit 1 only when the model judge fails the draft. A write hook turns that into
a block. When the judge cannot run, the result is ``voice judge did not run``;
in Cursor the ``draft-reviewer`` subagent is the judge, and the stop hook
requires it. ``--patterns-only`` lists phrase hints and always exits 0; it is
never a voice verdict.

The model routes run in order: the routes.json voice-check lane on the gateway, then Claude (`claude -p`, 45 s
leash, VOICE_CHECK_CLAUDE_TIMEOUT), then Cursor's agent CLI (alt_model.ask_cursor) when Claude fails, times out or is
out of budget. A route counts only when it returns a pass/fail JSON verdict. VOICE_CHECK_CURSOR=0 turns the Cursor
route off. When every route fails the result is ``voice judge did not run`` and names each route's reason.

Set CHECK_VOICE_REPLY to a JSON reply to skip the model (tests).
Set CHECK_VOICE_DISABLE=1 to skip the check.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_RUBRIC = """
Sound like a person on the team talking: specific, spoken, worth reading.
Fail prose that performs structure or sharpness instead of saying the thing:
a memo cadence, a heading that announces the move the next lines will make,
a sentence that exists to set up its own opposite, or a throat-clearing open.
Fail heavy AI speak: contrastive negation ("X, not Y", "this is not",
"rather than", "instead of" as a style move), announcement labels ("Bottom
line", "Here's the thing", "The key is", "It's worth noting", "Importantly"),
brochure filler (delve, leverage, foster, robust, seamless, landscape, unlock,
empower, holistic, nuanced), slogan cadence (em-dash lectures, "don't
re-litigate", "Detail lives here"), fragment lead-ins (a short bold
sentence such as "The question." or "The test." used as a header), and
stacked refusal framing. State the thing itself.
A direct statement can stand, including a scope cut, an exclusion, or a
tradeoff named as a cost.
""".strip()

# Heavy AI speak as a voice class. Ordinary "does not" / "can't" is fine.
# Quoted blockquotes and fenced code are skipped in ai_speak_notes().
_FILLER = (
    "delve",
    "leverage",
    "foster",
    "robust",
    "seamless",
    "landscape",
    "unlock",
    "empower",
    "holistic",
    "nuanced",
)

AI_SPEAK_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r",\s+not\s+", re.I),
        "AI speak: contrastive negation (X, not Y)",
    ),
    (
        re.compile(r"\bthis is not\b", re.I),
        "AI speak: contrastive negation (this is not)",
    ),
    (
        re.compile(r"\bthis isn'?t\b.{0,100}?\bit'?s\b", re.I | re.S),
        "AI speak: contrastive negation (this isn't X, it's Y)",
    ),
    (
        re.compile(r"\bit'?s not\b.{0,100}?\bit'?s\b", re.I | re.S),
        "AI speak: contrastive negation (It's not X, it's Y)",
    ),
    (
        re.compile(r"\brather than\b", re.I),
        "AI speak: contrastive negation (rather than)",
    ),
    (
        re.compile(r"\binstead of\b", re.I),
        "AI speak: contrastive negation (instead of)",
    ),
    (
        re.compile(r"\*\*[A-Z][\w'’ /-]{0,40}\.\*\*"),
        "AI speak: fragment lead-in (a short bold sentence standing in for a header, like **The test.**)",
    ),
    (
        re.compile(r"\bdon'?t re-?litigate\b", re.I),
        "AI speak: slogan cadence (don't re-litigate)",
    ),
    (
        re.compile(r"\bdo not re-?litigate\b", re.I),
        "AI speak: slogan cadence (do not re-litigate)",
    ),
    (
        re.compile(r"(?i)\bbottom line\b"),
        "AI speak: announcement label (Bottom line)",
    ),
    (
        re.compile(r"(?i)\bhere'?s the thing\b"),
        "AI speak: announcement label (Here's the thing)",
    ),
    (
        re.compile(r"(?i)\bhere is the thing\b"),
        "AI speak: announcement label (Here is the thing)",
    ),
    (
        re.compile(r"(?i)\bthe key is\b"),
        "AI speak: announcement label (The key is)",
    ),
    (
        re.compile(r"(?i)\bit'?s worth noting\b"),
        "AI speak: announcement label (It's worth noting)",
    ),
    (
        re.compile(r"(?i)\bit is worth noting\b"),
        "AI speak: announcement label (It is worth noting)",
    ),
    (
        re.compile(r"(?i)\bimportantly\b"),
        "AI speak: announcement label (Importantly)",
    ),
    (
        re.compile(r"(?i)\bdetail lives here\b"),
        "AI speak: slogan cadence (Detail lives here)",
    ),
    (
        re.compile(
            r"[—–]\s*(?:don'?t|do not|never|remember|here'?s the|the point is|importantly)\b",
            re.I,
        ),
        "AI speak: em-dash lecture",
    ),
    (
        re.compile(
            r"\b(?:this is not|this isn'?t|it is not|it'?s not)\b.{0,80}\b(?:this is not|this isn'?t|it is not|it'?s not)\b",
            re.I | re.S,
        ),
        "AI speak: stacked negation / refusal framing",
    ),
    (
        re.compile(r"\b(?:" + "|".join(_FILLER) + r")\b", re.I),
        "AI speak: brochure filler",
    ),
)

# Back-compat alias for older tests and callers.
CONTRAST_PATTERNS = AI_SPEAK_PATTERNS

TEAM_PREFIXES = (
    "outputs/prds/",
    "outputs/external/",
    "outputs/weekly/",
    "outputs/strategy/",
    "drafts/",
)
TEXT_EXT = {".md", ".html", ".htm", ".txt"}
MIN_EDIT_CHARS = 240
MAX_DRAFT_CHARS = 60_000

FENCE_RE = re.compile(r"```.*?```", re.S)
FRONT_RE = re.compile(r"\A---\r?\n.*?\r?\n---\r?\n?", re.S)
TAG_RE = re.compile(r"<[^>]+>")
AUDIENCE_RE = re.compile(r"(?m)^audience:\s*(external|team)\s*$", re.I)
SECTION_RE = re.compile(
    r"^## External writing\b[^\n]*\n(.*?)(?=^## |\Z)",
    re.M | re.S,
)
TEMPLATE_RE = re.compile(r"(?m)^status:\s*template\s*$")
NAMES_RE = re.compile(r"^## Product names\b[^\n]*\n(.*?)(?=^## |\Z)", re.M | re.S)


@dataclass
class Note:
    quote: str
    why: str


@dataclass
class Verdict:
    """``ok`` is True on a pass. ``unavailable`` means the judge did not run.

    ``hints`` are phrase-list matches. They inform the judge and never fail a draft.
    """

    ok: bool
    notes: list[Note]
    unavailable: str = ""
    hints: list[Note] = field(default_factory=list)


# The one place that decides which files the voice judge runs on. It runs only on the documents the workbench
# writes for a person to read: files under outputs/ and drafts/, the kit docs a person reads (HUMAN_FACING_NAMES),
# and a file that declares `audience:` in its front matter. A known agent path always wins. Everything else is the
# kit's own instructions and scaffolding and is skipped, not judged.
HUMAN_FACING_ROOTS = ("outputs", "drafts")
# Kit docs a person reads, judged by file name at any depth (unless the path is an agent path below).
HUMAN_FACING_NAMES = frozenset({"readme.md", "getting-started.md", "benefits.md", "setup.md"})
AGENT_FACING_DIRS = frozenset({".claude", ".claude-live", ".cursor", ".codex", ".opencode", ".agents",
                               "company-staging"})
AGENT_FACING_NAMES = frozenset({"skill.md", "agents.md", "claude.md", "claude.local.md", "routes.json",
                                "tools.md", "starter-files.md"})
AGENT_FACING_SUBPATHS = ("reference/templates/",)
AGENT_LABEL = "agent-facing, not voice-checked"
NOT_HUMAN_LABEL = "not a human-facing output, not voice-checked"


def agent_facing_reason(relative: str, text: str = "", *also: str) -> str:
    """Why the voice judge does not run on a file, or '' when it should.

    ``relative`` is the workspace-relative path; ``also`` are other spellings of the same file (as typed, absolute),
    since a symlinked folder can drop a name from the resolved one. The reason starts with AGENT_LABEL for a known
    agent file (workflows, skills, rules, routing docs, TOOLS.md, starter-files.md, reference/templates/, company
    staging) and with NOT_HUMAN_LABEL for any other path outside outputs/ and drafts/."""
    spellings = [s.replace(os.sep, "/") for s in (relative, *also) if s]
    for spelling in spellings:
        parts = Path(spelling).parts
        for part in parts[:-1]:
            if part in AGENT_FACING_DIRS:
                return f"{AGENT_LABEL} (it sits under {part}/)"
        name = parts[-1].lower() if parts else ""
        if name in AGENT_FACING_NAMES:
            return f"{AGENT_LABEL} ({parts[-1]} is an instruction file)"
        if name.endswith(".mdc"):
            return f"{AGENT_LABEL} (a .mdc file is an agent rule)"
        if any("/" + sub in "/" + spelling.lstrip("/") for sub in AGENT_FACING_SUBPATHS):
            return f"{AGENT_LABEL} (it is a kit template)"
    if any(Path(spelling).parts[:1] and Path(spelling).parts[0] in HUMAN_FACING_ROOTS for spelling in spellings):
        return ""
    if any(Path(spelling).name.lower() in HUMAN_FACING_NAMES for spelling in spellings):
        return ""
    if _audience(text):
        return ""
    return f"{NOT_HUMAN_LABEL} (it is not under outputs/ or drafts/)"


def is_team_facing(relative: str, text: str = "") -> bool:
    rel = relative.replace(os.sep, "/").lstrip("./")
    if Path(rel).suffix.lower() not in TEXT_EXT:
        return False
    if any(rel.startswith(prefix) for prefix in TEAM_PREFIXES):
        return True
    return _audience(text)


def _audience(text: str) -> bool:
    return bool(text and AUDIENCE_RE.search(text))


def _external_section(text: str) -> str:
    match = SECTION_RE.search(text)
    body = match.group(1).strip() if match else ""
    if len(body) < 40:
        return ""
    return "## External writing\n" + body


def rubric_for(workspace: Path) -> str:
    """Live External writing wins. Otherwise the kit example, then a short default."""
    live = workspace / "reference" / "context" / "writing-style.md"
    if live.is_file():
        text = live.read_text(encoding="utf-8", errors="replace")
        if not TEMPLATE_RE.search(text):
            section = _external_section(text)
            if section:
                return section
    example = Path(__file__).resolve().parents[1] / "reference" / "context" / "writing-style.example.md"
    if example.is_file():
        section = _external_section(example.read_text(encoding="utf-8", errors="replace"))
        if section:
            return section
    return DEFAULT_RUBRIC


def product_names(workspace: Path) -> tuple[str, ...]:
    """Bullets under ``## Product names`` in the live writing-style.md.

    A listed name is matched case-sensitively, so a product called "Unlock Pay"
    passes while the verb "unlock" is still filler.
    """
    live = workspace / "reference" / "context" / "writing-style.md"
    if not live.is_file():
        return ()
    match = NAMES_RE.search(live.read_text(encoding="utf-8", errors="replace"))
    if not match:
        return ()
    names = []
    for line in match.group(1).splitlines():
        item = re.sub(r"^\s*[-*]\s+", "", line).strip().strip("`")
        if item and line.lstrip()[:1] in "-*":
            names.append(item)
    return tuple(names)


def _mask_names(line: str, names: tuple[str, ...]) -> str:
    for name in names:
        line = re.sub(r"(?<!\w)" + re.escape(name) + r"(?!\w)", " ", line)
    return line


def prose_of(text: str) -> str:
    body = FRONT_RE.sub("", text, count=1)
    body = FENCE_RE.sub(" ", body)
    if "<" in body and ">" in body:
        body = TAG_RE.sub(" ", body)
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if len(body) > MAX_DRAFT_CHARS:
        body = body[:MAX_DRAFT_CHARS]
    return body


_PATH_RE = re.compile(r"\]\([^)]*\)|`[^`]*`|https?://\S+")


def _line_for_ai_speak(line: str) -> str | None:
    """Return draft prose to scan, or None when the line is a quote/fence skip."""
    stripped = line.strip()
    if not stripped:
        return None
    if stripped.startswith("```"):
        return None
    if stripped.startswith(">"):
        return None
    # Drop surrounding straight or curly quotes that wrap a whole line.
    if len(stripped) >= 2 and stripped[0] in "\"'“‘" and stripped[-1] in "\"'”’":
        return None
    return stripped


def ai_speak_notes(text: str, names: tuple[str, ...] = ()) -> list[Note]:
    """Fail heavy AI-speak patterns in drafted prose.

    Skips fenced code, markdown blockquotes, a whole line wrapped in quotes
    (a copied product phrase), and the exact product names in ``names``.
    Ordinary negation such as "does not" or "can't" is allowed; phrase
    patterns catch the tic, not every "not".
    """
    body = FRONT_RE.sub("", text, count=1)
    body = FENCE_RE.sub("\n", body)
    if "<" in body and ">" in body:
        body = TAG_RE.sub(" ", body)
    found: list[Note] = []
    seen: set[tuple[str, str]] = set()
    for raw in body.splitlines():
        line = _line_for_ai_speak(raw)
        if line is None:
            continue
        # Link targets, inline code and bare URLs are paths and names, not prose.
        scan = _mask_names(_PATH_RE.sub(" ", line), names)
        for pattern, why in AI_SPEAK_PATTERNS:
            if not pattern.search(scan):
                continue
            key = (line, why)
            if key in seen:
                continue
            seen.add(key)
            found.append(Note(line, why))
    return found


def contrast_notes(text: str) -> list[Note]:
    """Back-compat name for :func:`ai_speak_notes`."""
    return ai_speak_notes(text)


def _prompt(rubric: str, draft: str, hints: list[Note] | None = None) -> str:
    hint_text = ""
    if hints:
        hint_text = (
            "A phrase script flagged these lines. They are hints only: fail one only "
            "if it actually makes the line harder to read or sound generated.\n"
            + "\n".join(f"- {n.quote} ({n.why})" for n in hints)
            + "\n\n"
        )
    return (
        "Judge this team-facing draft as its reader would. For each line, ask: would "
        "the reader understand it on the first pass, and does it sound like a person "
        "on the team wrote it?\n\n"
        f"Rubric:\n{rubric}\n\n"
        "Fail a line the reader would have to read twice: a run-on list, several ideas "
        "packed into one sentence or table cell, a string of links or ticket keys, detail "
        "below the level the reader acts on, an unexplained internal term, a memo cadence, "
        "a heading that announces its own move, a sentence set up to knock down its own "
        "opposite, or a throat-clearing open. Judge the line as a whole; a word on a "
        "list is not a failure by itself. Pass a direct statement, a scope cut, a named "
        "tradeoff, and the structure the document type requires.\n\n"
        f"{hint_text}"
        'Return JSON only, no markdown:\n{"pass": true}\nor\n'
        '{"pass": false, "notes": [{"quote": "the sentence", "why": "one short clause"}]}\n\n'
        "List every problem in this draft. Quote each one once. Do not stop after a sample, "
        "and do not rewrite the draft.\n\n"
        f"Draft:\n{draft}\n"
    )


# ask_model prefixes a failed Claude call with this so the reason survives.
_UNAVAILABLE = "__VOICE_JUDGE_UNAVAILABLE__\n"


def _parse(raw: str | None) -> Verdict:
    if not raw or not raw.strip():
        return Verdict(False, [], unavailable="the judge returned nothing")
    if raw.startswith(_UNAVAILABLE):
        reason = raw[len(_UNAVAILABLE):].strip() or "the judge returned nothing"
        return Verdict(False, [], unavailable=reason[:420])
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return Verdict(False, [], unavailable="the judge did not return JSON")
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return Verdict(False, [], unavailable="the judge returned unreadable JSON")
    if not isinstance(data, dict) or "pass" not in data:
        return Verdict(False, [], unavailable="the judge returned no verdict")
    if data.get("pass") is True:
        return Verdict(True, [])
    notes: list[Note] = []
    for item in data.get("notes") or []:
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "").strip()
        why = str(item.get("why") or "").strip()
        if quote or why:
            notes.append(Note(quote or "(the draft)", why or "reads as a memo"))
    return Verdict(False, notes)


def _claude_bin() -> str | None:
    forced = os.environ.get("VOICE_CHECK_CLAUDE")
    if forced:
        return forced
    found = shutil.which("claude")
    local = Path.home() / ".local" / "bin" / "claude"
    if found and "gocode/shims" in found and local.exists():
        return str(local)
    return found


def _lean_cwd() -> str:
    path = os.path.join(tempfile.gettempdir(), "claude-lean-call")
    os.makedirs(path, exist_ok=True)
    return path


def _ask_alt_model(prompt: str) -> str | None:
    """The voice-check lane in routes.json (a non-Claude family) judges first; None means use the Claude fallback.

    Off when VOICE_CHECK_MODEL is set (the PM pinned a model) or VOICE_CHECK_ALT=0."""
    if os.environ.get("VOICE_CHECK_MODEL") or os.environ.get("VOICE_CHECK_ALT") == "0":
        return None
    try:
        import alt_model  # noqa: PLC0415

        alt = alt_model.load_alt()
        model = alt_model.resolve(alt_model.lane_family(alt, task="voice-check"), "gateway", alt)
        if not model:
            return None
        text, _ = alt_model.ask(model, prompt, system="Answer the prompt. Reply with JSON only.", max_tokens=4000,
                                timeout_s=_judge_timeout())
        return text if text and "{" in text else None
    except (Exception, SystemExit):  # any failure falls through to the Claude judge
        return None


# A dead Claude budget hangs instead of erroring, so a judge call gets a short leash, then the Cursor route.
CLAUDE_TIMEOUT_S = 45
_CLAUDE_COOLDOWN_KEY = "claude-judge"
_CLAUDE_COOLDOWN_S = 600
_BUDGET_RE = re.compile(
    r"budget|usage limit|hit your limit|limit reached|rate.?limit|quota|too many requests|overloaded|\b429\b|credit",
    re.I,
)


def _judge_timeout() -> int:
    try:
        return max(1, int(os.environ.get("VOICE_CHECK_CLAUDE_TIMEOUT") or CLAUDE_TIMEOUT_S))
    except ValueError:
        return CLAUDE_TIMEOUT_S


def _has_verdict(reply: str | None) -> bool:
    """True when the reply holds a JSON object that answers pass or fail. Anything else is no verdict from that route."""
    match = re.search(r"\{.*\}", reply or "", re.S)
    if not match:
        return False
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return False
    return isinstance(data, dict) and "pass" in data


def _cooldown(action: str, reason: str = "") -> str:
    """read ('' when none) or write the short cooldown that skips a route known to be out of budget."""
    try:
        import alt_model  # noqa: PLC0415

        if action == "read":
            return alt_model.read_cooldown(_CLAUDE_COOLDOWN_KEY)
        alt_model.write_cooldown(_CLAUDE_COOLDOWN_KEY, reason, ttl_s=_CLAUDE_COOLDOWN_S)
    except (Exception, SystemExit):
        pass
    return ""


def _ask_claude(prompt: str) -> tuple[str | None, str]:
    """(reply, "") on a verdict; (None, why) when the Claude route failed, timed out or ran out of budget."""
    binary = _claude_bin()
    if not binary:
        return None, "claude CLI is not installed"
    cooled = _cooldown("read")
    if cooled:
        return None, f"skipped, it failed a moment ago ({cooled})"
    model = os.environ.get("VOICE_CHECK_MODEL", "sonnet")
    env = {**os.environ, "SESSION_MEMORY_INTERNAL": "1"}
    timeout = _judge_timeout()
    try:
        result = subprocess.run(
            # A check answers one prompt. No tools, no project context, and not saved as a session.
            [binary, "-p", prompt, "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
             "--system-prompt", "Answer the prompt. Reply with JSON only.",
             "--no-session-persistence", "--model", model, "--permission-mode", "dontAsk"],
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=_lean_cwd(),
            env=env,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        why = f"claude gave no answer within {timeout} s (budget likely spent)"
        _cooldown("write", why)
        return None, why
    except OSError as exc:
        return None, (str(exc).strip().splitlines() or ["claude could not start"])[0][:300]
    detail = (result.stdout or result.stderr or "").strip()
    if result.returncode == 0 and _has_verdict(result.stdout):
        return result.stdout, ""
    if result.returncode == 0 and detail:
        why = "claude replied without a verdict: " + detail.splitlines()[0][:200]
    else:
        why = detail.splitlines()[0][:300] if detail else f"claude exited {result.returncode} with no output"
    if _BUDGET_RE.search(detail):
        _cooldown("write", why)
    return None, why


def _ask_cursor(prompt: str) -> tuple[str | None, str]:
    """The same judge prompt through Cursor's agent CLI (alt_model.ask_cursor). (None, "") when turned off."""
    if os.environ.get("VOICE_CHECK_CURSOR") == "0":
        return None, ""
    try:
        import alt_model  # noqa: PLC0415

        alt = alt_model.load_alt()
        reply = alt_model.ask_cursor(
            alt_model.lane_family(alt, task="voice-check"), prompt,
            system="Answer the prompt. Reply with JSON only.", alt=alt,
        )
    except (Exception, SystemExit) as exc:
        return None, (str(exc).strip().splitlines() or [type(exc).__name__])[0][:300]
    if _has_verdict(reply):
        return reply, ""
    return None, "cursor replied without a verdict: " + (reply.strip().splitlines() or ["nothing"])[0][:200]


def ask_model(prompt: str) -> str | None:
    """Judge routes in order: the routes.json lane on the gateway, Claude, then Cursor.

    A route counts only when its reply holds a pass/fail JSON verdict; otherwise the next route is tried. When every
    route fails the reply is the _UNAVAILABLE marker naming each one, which _parse turns into "did not run"."""
    if "CHECK_VOICE_REPLY" in os.environ:
        return os.environ.get("CHECK_VOICE_REPLY") or None
    alt_reply = _ask_alt_model(prompt)
    if alt_reply:
        return alt_reply
    failures = []
    for name, route in (("claude", _ask_claude), ("cursor", _ask_cursor)):
        reply, why = route(prompt)
        if reply:
            return reply
        if why:
            failures.append(f"{name}: {why}")
    return (_UNAVAILABLE + "; ".join(failures)[:300]
            + " (in Cursor, dispatch the draft-reviewer subagent on the file for the voice judgment)")


DRAFT_OVERRIDE = (
    "This file is a working draft, not the share copy. Ignore any line in the "
    "rubric that bans workspace ids, ticket keys, or a status line. Do not flag "
    "a required section, a table, or a one-line scope cut. Flag a sentence that "
    "exists to sound sharp, a heading that announces its own move, or an opening "
    "that clears its throat."
)


def evaluate(
    text: str,
    rubric: str,
    ask=ask_model,
    relative: str = "",
    patterns_only: bool = False,
    names: tuple[str, ...] = (),
) -> Verdict:
    draft = prose_of(text)
    hits = ai_speak_notes(text, names)
    if patterns_only or len(draft) < 24:
        return Verdict(True, [], hints=hits)
    rel = relative.replace(os.sep, "/")
    if rel.startswith(("outputs/prds/", "drafts/")) or "/outputs/prds/" in f"/{rel}" or "/drafts/" in f"/{rel}":
        rubric = rubric + "\n\n" + DRAFT_OVERRIDE
    model = _parse(ask(_prompt(rubric, draft, hits)))
    if model.unavailable:
        return Verdict(False, [], unavailable=model.unavailable, hints=hits)
    if not model.ok:
        return Verdict(False, model.notes)
    return Verdict(True, [])


def _hint_lines(hints: list[Note]) -> list[str]:
    if not hints:
        return []
    return ["Phrase hints for the judge (not failures):"] + [
        f"  - {n.quote} ({n.why})" for n in hints
    ]


def report(relative: str, verdict: Verdict, patterns_only: bool = False) -> str:
    if verdict.unavailable and not verdict.notes:
        return "\n".join(
            [
                f"voice judge did not run: {verdict.unavailable}. "
                "Save the file. This is not a voice failure."
            ]
            + _hint_lines(verdict.hints)
        )
    if verdict.ok:
        if patterns_only:
            first = (
                f"phrase hints: {relative} ({len(verdict.hints)}; model voice judge not run)"
                if verdict.hints
                else f"phrase check passed: {relative} (model voice judge not run)"
            )
            return "\n".join([first] + _hint_lines(verdict.hints))
        return f"voice check passed: {relative}"
    lines = [
        f"VOICE in {relative}",
        "This draft does not sound like a person on the team. Every problem found is listed below.",
    ]
    if not verdict.notes:
        lines.append("  - the piece reads as a memo. Say the thing in a spoken sentence.")
    for note in verdict.notes:
        lines.append(f"  - {note.quote} ({note.why})")
    lines.append(
        "Fix every note above, then run the check once more to confirm. "
        "A plain scope cut or a named tradeoff can stand. "
        "Rubric: reference/context/writing-style.md § External writing."
    )
    return "\n".join(lines)


def judge(
    text: str,
    workspace: Path,
    ask=ask_model,
    relative: str = "",
    patterns_only: bool = False,
) -> Verdict:
    if os.environ.get("CHECK_VOICE_DISABLE") == "1":
        return Verdict(True, [])
    return evaluate(
        text,
        rubric_for(workspace),
        ask=ask,
        relative=relative,
        patterns_only=patterns_only,
        names=product_names(workspace),
    )


def check_file(
    path: Path,
    workspace: Path,
    ask=ask_model,
    patterns_only: bool = False,
) -> Verdict:
    text = path.read_text(encoding="utf-8", errors="replace")
    try:
        relative = str(path.resolve().relative_to(workspace.resolve()))
    except ValueError:
        relative = path.name
    return judge(
        text, workspace, ask=ask, relative=relative, patterns_only=patterns_only
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    workspace = Path.cwd()
    patterns_only = False
    if args[:1] == ["--patterns-only"]:
        patterns_only = True
        args = args[1:]
    if args[:1] == ["--root"]:
        if len(args) < 3:
            print(
                "usage: check_voice.py [--patterns-only] [--root <live>] <file> ...",
                file=sys.stderr,
            )
            return 2
        workspace = Path(args[1]).expanduser().resolve()
        args = args[2:]
    if args[:1] == ["--patterns-only"]:
        patterns_only = True
        args = args[1:]
    if not args:
        print(
            "usage: check_voice.py [--patterns-only] [--root <live>] <file> ...",
            file=sys.stderr,
        )
        return 2
    failed = False
    for raw in args:
        path = Path(raw)
        if not path.is_file():
            path = workspace / raw
        if not path.is_file():
            print(f"voice check did not run: {raw} is not a file")
            continue
        verdict = check_file(path, workspace, patterns_only=patterns_only)
        print(report(str(raw), verdict, patterns_only=patterns_only))
        if not verdict.ok and not verdict.unavailable:
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
