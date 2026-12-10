#!/usr/bin/env python3
"""Show-your-work gate: a big job writes its draft as it goes, and says nothing else until it is done.

Three modes, one script (settings pass the mode as the first argument):

  pre     PreToolUse on read-type tools. While a job is active (a card in state/job-cards/ or the legacy
          state/job-card.md names a `draft:` file, is approved, and is not done or paused; with several cards
          the one this session owns applies), count the read calls since the draft last changed. At the
          budget (`checkpoint:` on the card, default 10) the next read is blocked with an instruction to write
          what has been learned into the draft first. The first budget starts at approval, so the outline
          comes before the research. Writes, questions to the PM and the final reply are never blocked.
  post    PostToolUse on every tool. A write to the draft (or a stream path) resets the count and, at most
          once every 90 seconds, tells the agent to send the PM one `Draft:` line. It also catches commentary:
          after 3 lines of "now I'll..." between tool calls in one turn it tells the agent, once per turn,
          that the only text allowed before the reply is a `Draft:`, `Blocked:` or `Question:` line.
  prompt  UserPromptSubmit. When the last reply had 3 or more lines of commentary, a one-line reminder goes to
          the agent before it starts.

Both notes reach the agent as hidden context, never as a chat message. Sub-agents are counted on their own, and
read-only ones (session-reader, Explore, the code explorers, the reviewers) are exempt: their output is what they
return. Scheduled runs are exempt. Every error fails open.
"""
import hashlib
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:  # Windows has no fcntl; locked() below uses msvcrt there. macOS and Linux still use flock.
    fcntl = None

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, root  # noqa: E402

STATE = os.path.join("state", "hooks", "checkpoints.json")
LOCK = os.path.join("state", "hooks", ".checkpoints.lock")
LOG = os.path.join("state", "hooks", "hook-log.jsonl")
WRITES = {"Write", "Edit", "StrReplace", "MultiEdit", "NotebookEdit"}
COUNTED = {"Read", "Grep", "Glob", "Bash", "Shell", "WebFetch", "WebSearch", "Agent", "Task", "Subagent"}
READ_ONLY_AGENTS = {
    "session-reader", "explore", "plan", "code-repo-explorer", "internal-docs-reader", "discovery-source-reader",
    "competitive-capture-agent", "return-window-scanner", "claude-code-guide", "cursor-guide", "statusline-setup",
    "fullstory:session-context", "session-context", "ci-investigator", "draft-reviewer", "final-reviewer",
    "external-readiness-reviewer", "strategy-red-team-reviewer", "eng-feasibility-reviewer", "design-ux-reviewer",
    "data-instrumentation-reviewer", "business-revenue-reviewer", "customer-facing-reviewer", "causal-reviewer",
    "instrumentation-reviewer", "ux-harm-reviewer", "business-value-reviewer", "ops-feasibility-reviewer",
    "results-integrity-reviewer", "launch-drift-detector", "prd-context-gatherer", "strategy-synthesizer",
    "todo-worker", "prd-prototype-reconciler",
}
MIN_WRITE_CHARS = 120
NOTE_GAP_S = 90
NARRATION_LIMIT = 3
SCAN_FILE_CAP = 20000
SCAN_SECONDS = 1.5
TAIL_BYTES = 600_000
STATE_KEYS = 60
CONFORMING = re.compile(r"^\W*(?:Draft|Blocked|Question)\s*:", re.I)

BLOCK_TEXT = (
    "CHECKPOINT: {n} read calls since the draft last changed (limit {budget}). Write what you have into {draft} now "
    "with the Write or Edit tool: an outline if there is none yet, otherwise what you learned since, with each "
    "section marked [draft], [checked] or [open question]. Then keep reading. The PM reads the draft as it grows and "
    "answers on the side. Replying, asking the PM a question and writing are never blocked. If the PM moved to "
    "something else, set `status: paused` in {card}.")
NOTE_TEXT = (
    "Draft updated ({draft}). Send the PM exactly one line now: `Draft: [{draft}]({draft}) — <what is new, up to "
    "20 words>. Feedback useful on: <one specific question, or none yet>.` Apply any feedback the PM sent since the "
    "last checkpoint before the next batch of reading. Write nothing else between tool calls.")
NARRATION_TEXT = (
    "You have written {n} lines of commentary between tool calls this turn. The PM asked for none. Until the final "
    "reply, the only text allowed between tool calls is a `Draft:` line, a `Blocked:` line or a `Question:` line. "
    "Let the draft show the work.")
PROMPT_TEXT = (
    "Your last reply had {n} lines of commentary between tool calls. The PM asked for none: before the final reply "
    "write only a `Draft:`, `Blocked:` or `Question:` line, and let the draft show the work.")
PUSHBACK_TEXT = (
    "CIRCUIT BREAKER — PM PUSHBACK ON FRAMING/QUALITY: Do NOT generate another full draft or rewrite in this turn. "
    "Stop rewriting, diagnose why the frame missed (wrong altitude, relying on secondary register summaries instead "
    "of primary sources, or missing live context outside the workspace), ask 1-3 pointed framing questions "
    "(use your question tool if available, otherwise ask directly in chat), and provide ready-to-paste companion-agent "
    "prompts (`.claude/workflows/_operator-rules.md` § Companion agents) for any live chat thread, shared deck, or "
    "external doc outside the workspace before drafting again.")

PUSHBACK_RE = re.compile(
    r"(?:"
    r"\b(?:this|that|it|output|draft)\s+(?:is|isn't|is\s+not|was|wasn't|feels|looks)\s+"
    r"(?:not\s+good|bad|wrong|off|terrible|useless|garbage|awful|too\s+(?:dense|wordy|long|verbose|detailed|generic|shallow)|dense\s+and\s+wordy)\b"
    r"|\bnone\s+of\s+(?:that|this)\s+makes\s+sense\b"
    r"|\bstop\s+(?:anchoring|repeating|quoting|dumping|guessing|relying)\b"
    r"|\byou\s+keep\s+(?:anchoring|repeating|doing|ignoring|missing|quoting)\b"
    r"|\bwhy\s+(?:are\s+you|do\s+you\s+keep|don't\s+you\s+ever|didn't\s+you)\b"
    r"|\bwasting\s+tokens?\b|\brokens\s+are\s+wasting\b"
    r"|\bnot\s+what\s+i\s+(?:asked|meant|wanted)\b"
    r"|\bwrong\s+(?:angle|altitude|direction|approach|level|framing)\b"
    r"|\bmissing\s+the\s+point\b"
    r")",
    re.I,
)


# ---------------------------------------------------------------- state

@contextmanager
def locked(base):
    path = os.path.join(base, LOCK)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a+") as fh:
        if fcntl is not None:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
            return
        import msvcrt  # Windows: lock the first byte, retrying until it is free
        fh.seek(0)
        while True:
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                time.sleep(0.05)
        try:
            yield
        finally:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def load_state(base):
    try:
        with open(os.path.join(base, STATE), encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(base, state):
    if len(state) > STATE_KEYS:
        keep = sorted(state, key=lambda k: (state[k] or {}).get("touched", 0))[-STATE_KEYS:]
        state = {k: state[k] for k in keep}
    path = os.path.join(base, STATE)
    tmp = path + ".tmp%d" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.replace(tmp, path)


def log(base, **row):
    try:
        os.makedirs(os.path.join(base, "state", "hooks"), exist_ok=True)
        row = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "hook": "gate_checkpoints", **row}
        with open(os.path.join(base, LOG), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------- the job

def load_jobs(base):
    """(job_card module, every card). Several jobs run at once, each with its own card file."""
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "scripts")
    for folder in (os.path.join(base, "scripts"), here):
        if os.path.isfile(os.path.join(folder, "job_card.py")):
            if folder not in sys.path:
                sys.path.insert(0, folder)
            import job_card  # noqa: E402
            return job_card, job_card.load_cards(Path(base))
    return None, []


def load_job(base):
    """(job_card module, first card or None), for callers that want one card."""
    job, cards = load_jobs(base)
    return job, (cards[0] if cards else None)


def agent_identity(data):
    """(state key, agent type, is a sub-agent)."""
    session = data.get("conversation_id") or data.get("session_id") or "chat"
    parent_conv = data.get("parent_conversation_id") or ""
    agent = data.get("agent_id") or data.get("subagent_id") or data.get("parent_agent_id") or ""
    if not agent and parent_conv and parent_conv != session:
        agent = session
        session = parent_conv
    match = re.search(r"/subagents/([^/]+?)\.jsonl$", data.get("transcript_path") or "")
    if not agent and match:
        agent = match.group(1)
    agent_type = (data.get("agent_type") or data.get("subagent_type") or "").lower()
    return "%s:%s" % (session, agent or "main"), agent_type, bool(agent)


def _session_from_data(data):
    parent_conv = data.get("parent_conversation_id") or ""
    session = data.get("conversation_id") or data.get("session_id") or "chat"
    if parent_conv and parent_conv != session:
        return parent_conv
    return session


def _card_sig(card):
    return hashlib.sha1(("|".join([card.draft, card.approved, ",".join(card.streams)])).encode()).hexdigest()[:12]


def _transcript_owns_card(transcript_path, card, base):
    """True if this session's transcript successfully wrote/edited the card's file or the card's draft."""
    if not transcript_path or not os.path.isfile(transcript_path):
        return False
    draft_rel = (card.draft or "").strip().strip("`\"'").lstrip("./")
    targets = {(card.source or "state/job-card.md")}
    if draft_rel:
        targets.add(draft_rel)
    rows = read_rows(transcript_path)
    failed_ids = set()
    has_any_results = False
    for row in rows:
        if _row_role(row) != "user":
            continue
        content = (row.get("message") or {}).get("content")
        if not isinstance(content, list):
            continue
        for b in content:
            if not isinstance(b, dict) or b.get("type") != "tool_result":
                continue
            has_any_results = True
            tid = b.get("tool_use_id")
            body = str(b.get("content") or "")
            if b.get("is_error") or body.lstrip().startswith(("Rejected:", "Error:")):
                if tid:
                    failed_ids.add(tid)
    for row in rows:
        if _row_role(row) != "assistant":
            continue
        for b in (row.get("message") or {}).get("content") or []:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            if (b.get("name") or "") not in WRITES:
                continue
            tid = b.get("id")
            if tid and tid in failed_ids:
                continue
            inp = b.get("input") or {}
            raw = str(inp.get("file_path") or inp.get("path") or "").replace("\\", "/")
            if not raw:
                continue
            for t in targets:
                if raw == t or raw.endswith("/" + t):
                    # In Cursor transcripts, tool results may be omitted or stored without tool_result blocks;
                    # only count edits that actually carried card/draft content (>= 40 chars), not a tiny probe.
                    if not has_any_results and written_chars(b.get("name") or "", inp) < 40:
                        continue
                    return True
    return False


def card_applies_to_session(state, data, card, base):
    """Ensure a job card in Chat A does not lock unrelated parallel Chat B onto Chat A's draft."""
    session = _session_from_data(data)
    sig = _card_sig(card)
    owners = state.get("_card_owners") if isinstance(state.get("_card_owners"), dict) else {}
    owner = owners.get(sig)
    if owner:
        return owner == session
    tp = data.get("transcript_path") or ""
    if not tp:
        # Unit tests and callers without a transcript file apply the active card directly.
        return True
    if _transcript_owns_card(tp, card, base):
        owners = dict(owners)
        owners[sig] = session
        state["_card_owners"] = owners
        return True
    return False


def entry_for(state, key, card, job, base):
    sig = _card_sig(card)
    entry = state.get(key)
    if not isinstance(entry, dict) or entry.get("sig") != sig:
        try:
            since = os.path.getmtime(os.path.join(base, card.source) if card.source else job.card_path(Path(base)))
        except OSError:
            since = time.time()
        entry = {"sig": sig, "count": 0, "since": since, "note_ts": 0}
    entry["touched"] = time.time()
    state[key] = entry
    return entry


def mentions_draft(tool_input, card):
    text = json.dumps(tool_input or {}, default=str)
    draft = (card.draft or "").strip().strip("`\"'")
    base = os.path.basename(draft)
    return bool(draft) and (draft in text or (len(base) >= 8 and base in text))


def written_chars(tool, ti):
    if tool == "Write":
        return len(ti.get("content") or ti.get("contents") or "")
    if tool in ("Edit", "StrReplace"):
        return len(ti.get("new_string") or "")
    if tool == "MultiEdit":
        return sum(len(e.get("new_string") or "") for e in ti.get("edits") or [] if isinstance(e, dict))
    if tool == "NotebookEdit":
        return len(ti.get("new_source") or "")
    return 0


def counts_as_draft_write(tool, ti, card, job, base):
    if tool not in WRITES or written_chars(tool, ti) < MIN_WRITE_CHARS:
        return False
    target = ti.get("file_path") or ti.get("path") or ti.get("notebook_path") or ""
    if not target:
        return False
    full = os.path.realpath(target if os.path.isabs(target) else os.path.join(base, target))
    draft = job.draft_path(card, Path(base))
    if draft is not None:
        d = os.path.realpath(str(draft))
        if full == d or full.startswith(d + os.sep):
            return True
    try:
        relative = os.path.relpath(full, os.path.realpath(base)).replace(os.sep, "/")
    except ValueError:
        return False
    return job.on_stream(relative, card)


def touched_since(base, job, card, since):
    """A draft or stream file changed after `since`, however it was written (a shell redirect, a script)."""
    draft = job.draft_path(card, Path(base))
    try:
        if draft is not None and draft.is_file() and draft.stat().st_mtime > since and draft.stat().st_size >= MIN_WRITE_CHARS:
            return True
    except OSError:
        pass
    deadline = time.monotonic() + SCAN_SECONDS
    seen = 0
    for prefix in job.GATED_PREFIXES:
        top = os.path.join(base, prefix)
        for folder, dirs, files in os.walk(top):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d != "node_modules"]
            for name in files:
                seen += 1
                if seen > SCAN_FILE_CAP or time.monotonic() > deadline:
                    return True  # too much to check cheaply: do not block on a guess
                path = os.path.join(folder, name)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                if st.st_mtime > since and st.st_size >= MIN_WRITE_CHARS:
                    relative = os.path.relpath(path, base).replace(os.sep, "/")
                    if job.on_stream(relative, card):
                        return True
    return False


# ---------------------------------------------------------------- pre

def counted(tool):
    return tool in COUNTED or tool.startswith("mcp__")


def pre(data, base):
    tool = data.get("tool_name") or ""
    if tool in WRITES or not counted(tool) or os.environ.get("PM_SCHEDULED_TASK"):
        return
    job, cards = load_jobs(base)
    if job is None:
        return
    active = job.active_cards(cards, Path(base))
    if not active:
        return
    key, agent_type, _ = agent_identity(data)
    if agent_type in READ_ONLY_AGENTS:
        return
    with locked(base):
        state = load_state(base)
        card = next((c for c in active if card_applies_to_session(state, data, c, base)), None)
        if card is None:
            return
        budget = job.checkpoint_budget(card)
        if budget is None or mentions_draft(data.get("tool_input"), card):
            if state.get("_card_owners"):
                save_state(base, state)
            return
        entry = entry_for(state, key, card, job, base)
        if entry["count"] >= budget:
            if touched_since(base, job, card, entry["since"]):
                entry.update(count=0, since=time.time())
                log(base, decision="reset-by-file-time", key=key)
            else:
                save_state(base, state)
                log(base, decision="block", key=key, count=entry["count"], budget=budget, tool=tool)
                block(BLOCK_TEXT.format(n=entry["count"], budget=budget, draft=card.draft.strip(), card=card.source or "state/job-card.md"))
        entry["count"] += 1
        save_state(base, state)


# ---------------------------------------------------------------- the PM's turn, from the transcript

def _row_role(row):
    return row.get("type") or row.get("role")


def typed_user(row):
    if _row_role(row) != "user" or row.get("isSidechain") or row.get("isMeta"):
        return False
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        kinds = [b.get("type") for b in content if isinstance(b, dict)]
        if "text" not in kinds or "tool_result" in kinds:
            return False
        text = " ".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
    else:
        return False
    if not text.strip():
        return False
    # Cursor compaction rows inject <available_subagent_types> without <user_query>.
    if "<available_subagent_types>" in text and "<user_query>" not in text:
        return False
    return True


def read_rows(path):
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            fh.seek(max(0, size - TAIL_BYTES))
            raw = fh.read()
    except (OSError, TypeError):
        return []
    lines = raw.split(b"\n")
    if size > TAIL_BYTES:
        lines = lines[1:]
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows


def narration_stats(path, previous=False):
    """Commentary lines in the PM's latest turn: text written before a later tool call that is not a Draft,
    Blocked or Question line. `previous=True` takes the latest turn that already has a reply (for a new prompt)."""
    segments, current = [], None
    for row in read_rows(path):
        if typed_user(row):
            current = {"turn": row.get("timestamp") or str(len(segments)), "blocks": []}
            segments.append(current)
        elif current is not None and _row_role(row) == "assistant" and not row.get("isSidechain"):
            for b in (row.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") in ("text", "tool_use"):
                    current["blocks"].append((b["type"], b.get("text") or ""))
    candidates = [s for s in segments if s["blocks"]] if previous else segments[-1:]
    if not candidates:
        return None
    segment = candidates[-1]
    last_tool = max((i for i, (kind, _) in enumerate(segment["blocks"]) if kind == "tool_use"), default=-1)
    commentary = sum(1 for i, (kind, text) in enumerate(segment["blocks"])
                     if kind == "text" and i < last_tool and text.strip() and not CONFORMING.match(text.strip()))
    return {"turn": segment["turn"], "commentary": commentary}


# ---------------------------------------------------------------- post and prompt

def emit(event, text):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}))


def _touches_job_card(tool, ti, base, card=None):
    """True when the write is to the card's own file (the legacy card when no card is given)."""
    if tool not in WRITES:
        return False
    target = str((ti or {}).get("file_path") or (ti or {}).get("path") or "")
    if not target:
        return False
    full = os.path.realpath(target if os.path.isabs(target) else os.path.join(base, target))
    own = (card.source if card is not None and card.source else "state/job-card.md")
    return full == os.path.realpath(os.path.join(base, own))


def post(data, base):
    tool = data.get("tool_name") or ""
    notes = []
    key, agent_type, is_sub = agent_identity(data)
    job, cards = load_jobs(base)
    ti = data.get("tool_input") or {}
    session = _session_from_data(data)
    for card in cards:
        if _touches_job_card(tool, ti, base, card):
            with locked(base):
                state = load_state(base)
                owners = state.setdefault("_card_owners", {})
                owners[_card_sig(card)] = session
                save_state(base, state)
    if job is not None and not os.environ.get("PM_SCHEDULED_TASK") and tool in WRITES:
        hits = [c for c in job.active_cards(cards, Path(base)) if counts_as_draft_write(tool, ti, c, job, base)]
        if len(hits) > 1:
            # Several jobs claim this path: prefer the card whose draft it is, then the ones this session owns or nobody owns.
            exact = [c for c in hits if mentions_draft(ti, c)]
            owners = load_state(base).get("_card_owners") or {}
            hits = exact or [c for c in hits if owners.get(_card_sig(c)) in (None, session)]
        for card in hits:
            with locked(base):
                state = load_state(base)
                owners = state.setdefault("_card_owners", {})
                owners[_card_sig(card)] = session
                entry = entry_for(state, key, card, job, base)
                entry.update(count=0, since=time.time())
                if not is_sub and time.time() - entry.get("note_ts", 0) >= NOTE_GAP_S:
                    entry["note_ts"] = time.time()
                    notes.append(NOTE_TEXT.format(draft=card.draft.strip().strip("`\"'")))
                save_state(base, state)
    if not is_sub and not os.environ.get("PM_SCHEDULED_TASK"):
        stats = narration_stats(data.get("transcript_path") or "")
        if stats and stats["commentary"] >= NARRATION_LIMIT:
            with locked(base):
                state = load_state(base)
                marks = state.setdefault("_narration", {})
                if marks.get("turn") != stats["turn"]:
                    marks["turn"] = stats["turn"]
                    marks["touched"] = time.time()
                    notes.append(NARRATION_TEXT.format(n=stats["commentary"]))
                    save_state(base, state)
    if notes:
        emit("PostToolUse", "\n\n".join(notes))


def _extract_prompt_text(data):
    for key in ("prompt", "user_prompt", "message", "input", "query"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val
    tp = data.get("transcript_path") or ""
    if tp and os.path.isfile(tp):
        for row in reversed(read_rows(tp)):
            if typed_user(row):
                content = (row.get("message") or {}).get("content")
                if isinstance(content, str):
                    return content
                if isinstance(content, list):
                    return " ".join(b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text")
                break
    return ""


def prompt(data, base):
    if os.environ.get("PM_SCHEDULED_TASK"):
        return
    notes = []
    stats = narration_stats(data.get("transcript_path") or "", previous=True)
    if stats and stats["commentary"] >= NARRATION_LIMIT:
        notes.append(PROMPT_TEXT.format(n=stats["commentary"]))
    user_text = _extract_prompt_text(data)
    if user_text and PUSHBACK_RE.search(user_text):
        log(base, decision="pushback-circuit-breaker")
        notes.append(PUSHBACK_TEXT)
    if notes:
        emit("UserPromptSubmit", "\n\n".join(notes))


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    data = payload()
    base = root()
    {"pre": pre, "post": post, "prompt": prompt}.get(mode, lambda *_: None)(data, base)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # fail open
        sys.stderr.write("[workbench hook] gate_checkpoints skipped: %s\n" % exc)
    sys.exit(0)
