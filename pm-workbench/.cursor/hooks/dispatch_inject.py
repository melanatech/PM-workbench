#!/usr/bin/env python3
"""preToolUse: prepend the workbench dispatch block to every Task (subagent) prompt.

Cursor's Task tool runs its own preToolUse with tool_input
{description, prompt, subagent_type, run_in_background, resume, ...} and merges
`updated_input` into those arguments. Other tools pass through untouched.
A CallDynamicTool wrapper around Task is never rewritten (rewriting the wrapper's
arguments can be rejected), but it can be denied: the same hard denies run on its arguments.
Two checks deny the Task call back to the coordinator (see hard_deny): a top-tier worker
told to bulk-read, and a rewrite of a draft briefed without existing requirements and source files.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _common import (  # noqa: E402
    DEFAULT_ROOT,
    emit,
    load_identity,
    log_decision,
    log_payload_keys,
    project_root,
    read_stdin_json,
)

MARKER = "[WORKBENCH DISPATCH BLOCK"
# Coordinators can reference the rendered block instead of pasting it.
DISPATCH_BLOCK_REF = ".cursor/hooks/dispatch-block.md"

FALLBACK_HEADER = (
    "> Edit `<path>` in place. Keep its design, CSS, markup structure, layout, components, "
    "and copy voice; change only the content asked for. A new design, template, or rebuild "
    "needs the PM's explicit ask; if the structure cannot hold the new content, stop and "
    "return the question. For HTML, run `python3 scripts/check_design_preserved.py <path> "
    "--git HEAD` (or `--before <old copy>`) before saving over, committing, or pushing; a "
    "FAIL means restore the previous design."
)
FALLBACK_NUMBER = (
    "Number-consistency gate (every mode, including Fast — not skippable): any external "
    "artifact that carries numbers needs `<artifact-stem>-number-ledger.md` and must pass "
    "`python3 scripts/check_number_consistency.py --ledger <ledger.md> <artifact>` before "
    "it is called ready."
)


def dispatch_header(root: Path) -> str:
    try:
        text = (root / "AGENTS.md").read_text(encoding="utf-8")
    except OSError:
        return FALLBACK_HEADER
    m = re.search(r"## Dispatch header.*?\n((?:>.*\n?)+)", text, re.S)
    return m.group(1).strip() if m else FALLBACK_HEADER


def number_line(root: Path) -> str:
    try:
        text = (root / ".claude" / "workflows" / "_protocol.md").read_text(encoding="utf-8")
    except OSError:
        return FALLBACK_NUMBER
    for line in text.splitlines():
        if "**Number-consistency gate" in line:
            return re.sub(r"^\s*\d+\.\s*", "", line).strip()
    return FALLBACK_NUMBER


def workflow_line(root: Path, prompt: str) -> str:
    wf_dir = root / ".claude" / "workflows"
    names = sorted(
        (p.stem for p in wf_dir.glob("*.md") if not p.stem.startswith("_")),
        key=len,
        reverse=True,
    ) if wf_dir.is_dir() else []
    hits = [n for n in names if re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", prompt)]
    if hits:
        paths = ", ".join(f"`.claude/workflows/{n}.md`" for n in hits[:3])
        return (
            f"Workflow: this task names {paths}. Read that workflow file and "
            "`.claude/workflows/_operator-rules.md` in full before acting, and follow its steps. "
            "Do not invent a lighter path."
        )
    return (
        "Workflow: if this task matches a workbench workflow (menu: "
        "`.claude/workflows/_plain-language.md`; files: `.claude/workflows/<name>.md`), read "
        "that workflow file and `.claude/workflows/_operator-rules.md` before acting, and "
        "follow its steps. Do not invent a lighter path."
    )


WRITING = (
    "Writing: if you write anything a person will read (a doc, brief, draft, message, page, or the result you "
    "return), first read `reference/context/pm-brain.md` and `reference/context/settled-facts.md` with the Read "
    "tool and apply their writing guidance. After your last edit, run `python3 scripts/voice_check.py <file>` on "
    "each draft file and fix every finding until it exits 0. A hook denies the write without the read and queues "
    "the gap without the check. No AI-sounding headers or prose: no template headers, no em-dash chains, no "
    "\"not X, it's Y\", no runs of three, no robust, streamline, leverage, seamless, or comprehensive."
)

REVISION = (
    "Revision: if you are asked to revise or rewrite an existing human-facing draft, first collect all of the "
    "PM's feedback on it from the conversation transcript and the plan into one requirements list, together with "
    "the original ask. Take facts only from the source-reading artifacts (trace, internal notes, extracts, plan). "
    "The previous draft only records what the PM objected to and is never a source for a fact. Before you "
    "return, check the final draft against every item on that list."
)

REVISION_MARKER = "[REVISION CHECK"
REVISE_VERB = re.compile(r"\b(re-?writ\w*|revis\w*|re-?do(ne|ing)?|re-?draft\w*|rework\w*)\b", re.I)
NEGATED = re.compile(
    r"\b(do\s+not|don't|dont|never)\s+(touch|edit|modify|change|write\s+to|rewrite|revise|redo|redraft|rework)"
    r"\b[^.\n]*",
    re.I,
)
DRAFT_PATH = re.compile(r"(?<![\w/])(outputs|drafts)/[^\s`\"')\]]+")
SOURCE_HINT = re.compile(r"\btrace|source-|\bnotes?\b|extract|\bplan\b|inventory", re.I)
REQUIREMENTS_HINT = re.compile(
    r"requirements?\s+list|consolidated|every\s+(pm\s+)?instruction|"
    r"all\s+(of\s+)?(the\s+)?(pm'?s?\s+|her\s+|their\s+)?(feedback|instructions)",
    re.I,
)


def revision_warning(prompt: str) -> str:
    """Worker-only warning when a brief asks for a rewrite of a draft without its sources or the full feedback."""
    text = prompt.split("[END WORKBENCH DISPATCH BLOCK]")[-1]
    if REVISION_MARKER in text:
        return ""
    cleaned = NEGATED.sub(" ", text.lower())
    paths = sorted(set(m.group(0).rstrip(".,;:") for m in DRAFT_PATH.finditer(cleaned)))
    if not REVISE_VERB.search(cleaned) or not paths:
        return ""
    missing = []
    if not SOURCE_HINT.search(text):
        missing.append("the source-reading artifacts (trace, internal notes, extracts, plan, inventory)")
    if not REQUIREMENTS_HINT.search(text):
        missing.append("a consolidated list of every PM instruction on this deliverable")
    if not missing:
        return ""
    return (
        f"{REVISION_MARKER} — dispatch hook] This brief asks you to revise "
        + ", ".join(f"`{p}`" for p in paths[:3])
        + " but does not name " + " or ".join(missing) + ". Before you write, find the source-reading "
        "artifacts for this deliverable (usually next to the draft or under `state/`) and the PM's feedback on "
        "it in the conversation transcript and plan, and merge that feedback with the original ask into one "
        "requirements list. Take facts only from the sources; the previous draft only records what the PM "
        "objected to. Check the final draft against the full list. If you cannot find the sources or the "
        "feedback, say so at the top of your result instead of drafting from the previous version."
    )


MODEL = (
    "Model: an Opus or other top-tier worker never does bulk reading. Reading, extraction, transcript pulls, and "
    "fact checks go to a Sonnet-or-cheaper worker that writes a compact pack under `state/`; the top-tier worker "
    "reads only that pack plus `reference/context/pm-brain.md` and `reference/context/settled-facts.md`, then "
    "writes (`.claude/workflows/_protocol.md` § Model routing)."
)

MODEL_MARKER = "[MODEL CHECK"
TOP_TIER = re.compile(r"opus|astra", re.I)
BULK_READ = re.compile(
    r"\bread\b(?P<what>[^.\n]{0,120}?)\bin\s+full\b|transcripts?\b|\.jsonl\b|\bevery\s+file|\ball\s+(the\s+)?sources\b",
    re.I,
)
SMALL_READS = re.compile(r"dispatch-block\.md|pm-brain|settled-facts|\bpack\b", re.I)
NEGATED_READ = re.compile(r"\b(do\s+not|don't|dont|never)\s+(read|pull|open|re-?read)\b[^.\n]*", re.I)


def worker_model(root: Path, tool_input: dict) -> str:
    model = str(tool_input.get("model") or "")
    if model:
        return model
    agent = str(tool_input.get("subagent_type") or "")
    for folder in (".cursor/agents", ".claude/agents"):
        try:
            text = (root / folder / f"{agent}.md").read_text(encoding="utf-8")
        except OSError:
            continue
        m = re.search(r"^model:\s*(\S+)", text, re.M)
        if m:
            return m.group(1)
    return ""


def model_warning(prompt: str, model: str) -> str:
    """Worker-only warning when a top-tier worker is told to do the bulk reading itself."""
    if not TOP_TIER.search(model or ""):
        return ""
    text = prompt.split("[END WORKBENCH DISPATCH BLOCK]")[-1]
    if MODEL_MARKER in text:
        return ""
    text = text.split(REVISION_MARKER)[0]
    cleaned = NEGATED_READ.sub(" ", text)
    hits = [m for m in BULK_READ.finditer(cleaned) if not (m.group("what") and SMALL_READS.search(m.group("what")))]
    if not hits:
        return ""
    return (
        f"{MODEL_MARKER} — dispatch hook] You run on a top-tier model and this brief asks you to do bulk reading "
        f"(\"{hits[0].group(0).strip()[:60]}\"). Do not do that reading yourself. If a compact pack for this job "
        "exists under `state/`, work from it plus `reference/context/pm-brain.md` and "
        "`reference/context/settled-facts.md`. If none exists, stop and return a result that asks the coordinator "
        "to run a Sonnet-or-cheaper worker to do the reading, extraction, transcript pulls, and fact checks and "
        "write that pack under `state/`, then dispatch you again on the pack."
    )


OVERRIDE = "[override: PM approved]"
MODEL_DENY = (
    "Denied: top-tier worker asked to bulk-read. Dispatch a Sonnet-or-cheaper reader to write a pack under "
    "`state/`, then brief the top-tier worker with the pack paths only."
)
STOP_ONLY = re.compile(r"^\s*(please\s+)?(stop|interrupt|cancel|abort|halt)\b", re.I)
STATUS_ASK = re.compile(r"\b(status|progress|how\s+far|where\s+are\s+you|are\s+you\s+(done|finished)|"
                        r"finished\?|report\s+back|what.s\s+left)\b", re.I)
SHORT_PROMPT = 300
PATH_TOKEN = re.compile(r"(?<![\w:/])(?:~|\.{0,2})?/?[\w.@+-]+(?:/[\w.@+-]+)+/?")
REQ_NAME = re.compile(r"requirements|pm-feedback", re.I)
SOURCE_NAME = re.compile(r"trace|source-|inventory|extract|writer-pack|facts|plan", re.I)
NOT_A_SOURCE = ("reference/context/pm-brain.md", "reference/context/settled-facts.md",
                ".cursor/hooks/dispatch-block.md")


def _exists(root: Path, token: str) -> bool:
    token = token.rstrip(".,;:)")
    try:
        p = Path(token).expanduser()
        return (p if p.is_absolute() else root / p).exists()
    except (OSError, ValueError):
        return False


def _existing_paths(root: Path, text: str, skip: set[str]) -> list[str]:
    out = []
    for m in PATH_TOKEN.finditer(text):
        tok = m.group(0).rstrip(".,;:)")
        if tok in skip or tok.lstrip("./") in skip or tok.lstrip("./") in NOT_A_SOURCE:
            continue
        if tok.lstrip("./").startswith((".claude/", ".cursor/")):
            continue
        if _exists(root, tok):
            out.append(tok)
    return out


def revision_deny(root: Path, prompt: str) -> str:
    """Coordinator-facing denial: a rewrite of a draft briefed without a requirements file and a source artifact
    that both exist on disk. A keyword mention does not pass."""
    text = prompt.split("[END WORKBENCH DISPATCH BLOCK]")[-1]
    if REVISION_MARKER in text:
        text = text.split(REVISION_MARKER)[0]
    cleaned = NEGATED.sub(lambda m: " " * len(m.group(0)), text)
    drafts = sorted(set(m.group(0).rstrip(".,;:") for m in DRAFT_PATH.finditer(cleaned)))
    if not REVISE_VERB.search(cleaned) or not drafts:
        return ""
    found = _existing_paths(root, text, set(drafts))
    has_req = any(REQ_NAME.search(p) for p in found)
    has_src = any(SOURCE_NAME.search(p) for p in found)
    missing = []
    if not has_req:
        missing.append("an existing requirements file (a path on disk containing `requirements` or `pm-feedback`)")
    if not has_src:
        missing.append("an existing source artifact (a path on disk containing trace, source-, inventory, extract, "
                       "writer-pack, facts, or plan)")
    if not missing:
        return ""
    return (
        "Denied: revision brief for " + ", ".join(f"`{p}`" for p in drafts[:3]) + " is missing "
        + " and ".join(missing) + ". Keyword mentions do not count; the path must exist. Dispatch a cheap reader "
        "(Sonnet or cheaper) first to extract every PM instruction on this deliverable from the whole conversation "
        "into `state/<project>/.../requirements.md` and to write the source pack (trace, extracts, plan) next to it, "
        "then brief the rewrite with those two paths, not the previous draft."
    )


def model_deny(prompt: str, model: str) -> str:
    if not TOP_TIER.search(model or ""):
        return ""
    return MODEL_DENY if model_warning(prompt, model) else ""


def exempt(prompt: str, resume: bool) -> str:
    """Why this prompt skips the hard denies ('' when it does not)."""
    text = prompt.split("[END WORKBENCH DISPATCH BLOCK]")[-1].strip()
    short = len(text) <= SHORT_PROMPT
    if short and STOP_ONLY.search(text):
        return "stop-only"
    if resume and short and STATUS_ASK.search(text) and not REVISE_VERB.search(text):
        return "resume-status"
    return ""


def hard_deny(root: Path, tool_input: dict, base: dict) -> dict | None:
    """The deny response for a Task call, or None. Logs every deny and every override."""
    prompt = str(tool_input.get("prompt") or "")
    why = exempt(prompt, bool(tool_input.get("resume")))
    if why:
        return None
    reasons = [(kind, msg) for kind, msg in (
        ("model", model_deny(prompt, worker_model(root, tool_input))),
        ("revision", revision_deny(root, prompt)),
    ) if msg]
    if not reasons:
        return None
    if OVERRIDE in prompt:
        log_decision(root, {**base, "decision": "allow", "reason": "override: PM approved",
                            "overridden": [k for k, _ in reasons], "prompt_preview": prompt[:160]})
        return None
    log_decision(root, {**base, "decision": "deny", "denied": [k for k, _ in reasons],
                        "prompt_preview": prompt[:160]})
    msg = "\n\n".join(m for _, m in reasons)
    return {
        "permission": "deny",
        "user_message": "Blocked a worker brief: " + " ".join(k for k, _ in reasons) + " check failed.",
        "agent_message": msg + f" To proceed deliberately, the PM must approve and the brief must carry `{OVERRIDE}`.",
    }


PM_BRAIN = "reference/context/pm-brain.md"
SETTLED_FACTS = "reference/context/settled-facts.md"
STANDING_FILES = (PM_BRAIN, SETTLED_FACTS)
MAX_RULES_CHARS = 12000


def read_standing_rules(root: Path) -> tuple[str, str]:
    """How the PM thinks (pm-brain) plus the facts and decisions they settled. Returns (text, version)."""
    parts = []
    for name in STANDING_FILES:
        try:
            text = (root / name).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if text:
            parts.append(f"<!-- {name} -->\n{text}")
    text = "\n\n".join(parts)
    if not text:
        return "", ""
    return text[:MAX_RULES_CHARS], hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def standing_rules_lines(root: Path, embed: bool) -> list[str]:
    conflict = (
        "If the task brief conflicts with one of these rules, do not choose silently: "
        "follow the rule and name the conflict in your result."
    )
    text, version = read_standing_rules(root)
    if not text:
        return []
    if embed:
        return [
            f"Standing rules ({' and '.join(STANDING_FILES)}, read at dispatch, version {version}). These are the PM's "
            "saved rules. Apply each one that governs the file you write or the text you draft. "
            + conflict,
            text,
            "",
        ]
    return [
        f"Standing rules: read `{PM_BRAIN}` and `{SETTLED_FACTS}` in full before you write anything, and apply each rule "
        "that governs the file you write or the text you draft. " + conflict,
        "",
    ]


def build_block(root: Path, prompt: str, embed: bool = True) -> str:
    ident = load_identity(root)
    if ident.get("name") and ident.get("email"):
        account = f"; Jira accountId {ident['jira_account_id']}" if ident.get("jira_account_id") else ""
        pm = f"PM: {ident['name']} ({ident['email']}{account})."
        pm_first = ident["name"].split()[0]
    else:
        pm = "PM: [NEEDS INPUT: PM name/email]."
        pm_first = "the PM"
    examples = [e for e in (ident.get("username_examples") or []) if isinstance(e, str) and e]
    example_text = (
        " or ".join(f"`{e}`" for e in examples[:3]) if examples else "your OS username or a cloud account name"
    )
    return "\n".join(
        [
            f"{MARKER} — injected by .cursor/hooks/dispatch_inject.py]",
            f"{pm} \"The PM\", \"me\", and \"my\" in this task mean {pm_first}. Never infer a "
            f"person's name from a username, file path, or account name (for example {example_text}). "
            "Any other person you name must come from a source you cite.",
            "",
            workflow_line(root, prompt),
            "",
            *standing_rules_lines(root, embed),
            WRITING,
            "",
            REVISION,
            "",
            MODEL,
            "",
            "Dispatch header (AGENTS.md) — applies whenever you add to, update, or extend an existing file:",
            dispatch_header(root),
            "",
            "Number gate (_protocol.md Publish step 2): " + number_line(root),
            "",
            "Verification rule: never invent a person, owner, assignee, date, metric, status, or "
            "decision. Any claim that something is absent or stale (\"no ticket\", \"no PRD\", \"no "
            "epic\", \"empty description\", \"stale\", \"needs a PRD\") and any claim that names a "
            "person or assignee (\"assigned to X\", \"owner: X\") is checked against the source in "
            "your thinking, then cited in the sentence (a Jira key plus the JQL or issue fetch, a "
            "Confluence page id and version, or file:line). Check an absence claim against the "
            "artifact's own links and Sources section, not one search. If you cannot source a "
            "claim, remove it or say it is unverified in the sentence. Do not write a claim table "
            "into a file, a reply, or your result. A subagentStop hook sends your result back if "
            "these claims appear with no source.",
            "[END WORKBENCH DISPATCH BLOCK]",
            "",
        ]
    )


def main() -> int:
    if "--write-block" in sys.argv:
        out = DEFAULT_ROOT / DISPATCH_BLOCK_REF
        out.write_text(build_block(DEFAULT_ROOT, "", embed=False), encoding="utf-8")
        print(f"wrote {out}")
        return 0
    payload = read_stdin_json()
    root = project_root(payload)
    tool_name = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input") or {}
    if (root / "state" / "hooks" / ".debug-pretooluse").exists():
        log_decision(root, {"hook": "preToolUse", "decision": "debug", "tool_name": tool_name,
                            "payload_keys": sorted(payload.keys()),
                            "tool_input_keys": sorted(tool_input.keys()) if isinstance(tool_input, dict) else str(type(tool_input))})
    if not isinstance(tool_input, dict):
        emit({})
        return 0

    is_task = tool_name.lower() in {"task", "subagent"} or (
        "prompt" in tool_input and "subagent_type" in tool_input
    )
    is_dynamic_task = (
        tool_name == "CallDynamicTool"
        and str(tool_input.get("toolName", "")).lower() == "task"
    )
    if is_task or is_dynamic_task:
        log_payload_keys(root, "preToolUse", payload)

    if is_dynamic_task:
        args = tool_input.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = None
        if isinstance(args, dict):
            denied = hard_deny(root, args, {"hook": "preToolUse", "tool_name": tool_name, "via": "CallDynamicTool",
                                            "conversation_id": payload.get("conversation_id")})
            if denied:
                emit(denied)
                return 0
        log_decision(
            root,
            {
                "hook": "preToolUse",
                "decision": "log",
                "reason": "CallDynamicTool(Task) wrapper; inner Task preToolUse injects",
                "tool_name": tool_name,
                "payload_keys": sorted(payload.keys()),
                "conversation_id": payload.get("conversation_id"),
                "parent_tool_call_id": payload.get("parent_tool_call_id"),
            },
        )
        emit({})
        return 0

    if not is_task:
        emit({})
        return 0

    prompt = tool_input.get("prompt") or ""
    base = {
        "hook": "preToolUse",
        "tool_name": tool_name,
        "payload_keys": sorted(payload.keys()),
        "tool_input_keys": sorted(tool_input.keys()),
        "conversation_id": payload.get("conversation_id"),
        "parent_tool_call_id": payload.get("parent_tool_call_id"),
        "resume": bool(tool_input.get("resume")),
    }
    denied = hard_deny(root, tool_input, base)
    if denied:
        emit(denied)
        return 0
    revision = revision_warning(prompt)
    model = model_warning(prompt, worker_model(root, tool_input))
    warning = "\n\n".join(w for w in (revision, model) if w)
    tail = "\n\n" + warning if warning else ""
    if MARKER in prompt:
        log_decision(root, {**base, "decision": "allow", "reason": "block already present",
                            "revision_warning": bool(revision), "model_warning": bool(model)})
        if warning:
            emit({"permission": "allow", "updated_input": {"prompt": prompt + tail}})
        else:
            emit({"permission": "allow"})
        return 0

    block = build_block(root, prompt)
    log_decision(
        root,
        {
            **base,
            "decision": "inject",
            "block_chars": len(block),
            "standing_rules_version": read_standing_rules(root)[1],
            "needs_input": "[NEEDS INPUT" in block,
            "revision_warning": bool(revision),
            "model_warning": bool(model),
            "prompt_preview": prompt[:160],
        },
    )
    emit({"permission": "allow", "updated_input": {"prompt": block + "\n" + prompt + tail}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
