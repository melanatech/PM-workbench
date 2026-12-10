#!/usr/bin/env python3
"""Shared gate library for the workbench hooks (live workspace).

Every editor's hooks load this one file: Claude Code (`.claude/hooks/output_gates.py`), the
bridge in `scripts/claude_hook_bridge.py`, and Cursor's hook folder through a one-line shim.
"""
from __future__ import annotations

import fnmatch
import hashlib
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GATES_DIR = Path(__file__).resolve().parent
# scripts/gates -> project root
DEFAULT_ROOT = GATES_DIR.parents[1]
CONFIG_PATH = GATES_DIR / "shared-artifacts.json"
STATE_DIR = DEFAULT_ROOT / "state" / "hooks"
STATUS_PATH = STATE_DIR / "gate-status.json"
LOG_PATH = STATE_DIR / "hook-log.jsonl"
DESIGN_BASELINES_DIRNAME = "design-baselines"

DESIGN_SCRIPT = "scripts/check_design_preserved.py"
NUMBER_SCRIPT = "scripts/check_number_consistency.py"
VOICE_SCRIPT = "scripts/check_voice.py"

# Team-facing prose paths that must pass the voice gate (matches scripts/check_voice.py).
VOICE_PREFIXES = (
    "outputs/prds/",
    "outputs/external/",
    "outputs/weekly/",
    "outputs/strategy/",
    "drafts/",
)

# Stable phrases required in Task prompts that edit shared artifacts.
DESIGN_HEADER_PHRASE = "Keep its design, CSS, markup structure"
NUMBER_GATE_PHRASE = "number gate"
NUMBER_GATE_ALT = "check_number_consistency"

# Digits that look like reported counts (mirrors check_number_consistency bounds).
_NUM_RE = re.compile(
    r"(?<![\w./-])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d+|\d{4,}|\d{1,3})(?![\w./-])"
)
_MIN_ABS = 3

ATLASSIAN_WRITE_TOOLS = {
    "createJiraIssue",
    "editJiraIssue",
    "transitionJiraIssue",
    "addOrEditJiraIssueComment",
    "createConfluenceContent",
    "updateConfluenceContent",
    "executeWrite",
    "executeDestructive",
}

ATLASSIAN_READ_PREFIXES = (
    "get",
    "search",
    "discover",
    "executeRead",
    "atlassianUserInfo",
)

SLACK_READ_HINTS = (
    "search",
    "get",
    "list",
    "fetch",
    "read",
    "lookup",
    "find",
    "mcp_auth",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read()
    if not raw.strip():
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"_raw": raw, "_parse_error": True}


def emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def project_root(payload: dict[str, Any] | None = None) -> Path:
    roots = (payload or {}).get("workspace_roots") or []
    for r in roots:
        p = Path(r)
        if (p / "scripts" / "check_design_preserved.py").exists() or (
            p / "scripts" / "gates"
        ).exists():
            return p
    if roots:
        return Path(roots[0])
    return DEFAULT_ROOT


def load_config(root: Path | None = None) -> dict[str, Any]:
    """A workspace's own `.claude/shared-artifacts.json` wins (its old home was the Cursor hook
    folder, still read), then the kit's default beside this file."""
    base = root or DEFAULT_ROOT
    path = next((p for p in (base / ".claude" / "shared-artifacts.json",
                             base / ".cursor" / "hooks" / "shared-artifacts.json") if p.is_file()), CONFIG_PATH)
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def ensure_state_dir(root: Path) -> Path:
    d = root / "state" / "hooks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_decision(root: Path, entry: dict[str, Any]) -> None:
    ensure_state_dir(root)
    row = {"ts": utc_now(), **entry}
    path = root / "state" / "hooks" / "hook-log.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


# Payload spike: ids, model, and type fields only. Never task text, prompts, or file content.
_PAYLOAD_SCALARS = (
    "hook_event_name", "cursor_version", "conversation_id", "session_id",
    "parent_conversation_id", "child_conversation_id", "subagent_id", "subagent_type",
    "subagent_model", "model", "model_id", "is_parallel_worker", "is_background_agent",
    "composer_mode", "status", "loop_count", "tool_name", "tool_call_id", "tool_use_id",
    "parent_tool_call_id", "generation_id",
)
_TOOL_INPUT_SCALARS = ("subagent_type", "model", "run_in_background", "resume", "readonly", "namespace", "toolName")


def log_payload_keys(root: Path, hook: str, payload: dict[str, Any]) -> None:
    """Append payload keys plus id/model/type values to state/hooks/payload-keys.jsonl."""
    try:
        row: dict[str, Any] = {"ts": utc_now(), "hook": hook, "keys": sorted(payload.keys())}
        for k in _PAYLOAD_SCALARS:
            v = payload.get(k)
            if v is not None and not isinstance(v, (dict, list)):
                row[k] = v
        ti = payload.get("tool_input")
        if isinstance(ti, dict):
            row["tool_input_keys"] = sorted(ti.keys())
            for k in _TOOL_INPUT_SCALARS:
                if k in ti and not isinstance(ti[k], (dict, list)):
                    row[f"tool_input.{k}"] = ti[k]
            args = ti.get("arguments")
            if isinstance(args, dict):
                row["tool_input.arguments_keys"] = sorted(args.keys())
                for k in _TOOL_INPUT_SCALARS:
                    if k in args and not isinstance(args[k], (dict, list)):
                        row[f"tool_input.arguments.{k}"] = args[k]
        ensure_state_dir(root)
        with (root / "state" / "hooks" / "payload-keys.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 - logging must never break a gate
        pass


def load_status(root: Path) -> dict[str, Any]:
    ensure_state_dir(root)
    path = root / "state" / "hooks" / "gate-status.json"
    if not path.is_file():
        return {"sessions": {}, "files": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"sessions": {}, "files": {}}


def save_status(root: Path, status: dict[str, Any]) -> None:
    ensure_state_dir(root)
    path = root / "state" / "hooks" / "gate-status.json"
    path.write_text(json.dumps(status, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def rel_to_root(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _match_any(rel: str, patterns: list[str]) -> bool:
    """Glob match with ``**`` support (pathlib; stdlib fnmatch does not treat ``**``)."""
    from pathlib import PurePosixPath

    rel = rel.replace("\\", "/").lstrip("./")
    name = PurePosixPath(rel).name
    path = PurePosixPath(rel)
    for pat in patterns:
        pat_n = pat.replace("\\", "/")
        try:
            if path.match(pat_n) or PurePosixPath(name).match(pat_n):
                return True
        except ValueError:
            pass
        # Basename-only patterns like *.html
        if "/" not in pat_n.rstrip("*") and fnmatch.fnmatch(name, pat_n):
            return True
        if pat_n.startswith("**/") and (
            path.match(pat_n[3:]) or fnmatch.fnmatch(name, pat_n[3:])
        ):
            return True
    return False


def is_shared_artifact(rel_path: str, config: dict[str, Any]) -> bool:
    root_prefix = (config.get("root") or "outputs").rstrip("/") + "/"
    # Normalize
    rel = rel_path.replace("\\", "/").lstrip("./")
    if not rel.startswith(root_prefix) and not rel.startswith("outputs/"):
        # Absolute-looking under outputs somewhere
        if "/outputs/" in f"/{rel}":
            idx = rel.find("outputs/")
            rel = rel[idx:]
        else:
            return False
    if not rel.startswith("outputs/"):
        return False
    under = rel[len("outputs/") :]
    includes = config.get("include_globs") or []
    excludes = config.get("exclude_globs") or []
    if excludes and _match_any(under, excludes):
        return False
    if not includes:
        return False
    return _match_any(under, includes)


# A fenced Jira paste block (Summary: near the opening fence). These files under
# outputs/roadmap-grooming/ are working drafts, not deliverables.
_TICKET_PASTE_RE = re.compile(
    r"```[^\n]*\n(?:[^\n]*\n){0,15}?Summary\s*:",
    re.I,
)


def is_roadmap_ticket_paste(rel_path: str, text: str) -> bool:
    """Ticket-draft paste blocks under outputs/roadmap-grooming/ are not claim-checked."""
    rel = rel_path.replace("\\", "/").lstrip("./")
    if "/outputs/" in f"/{rel}" and not rel.startswith("outputs/"):
        rel = rel[rel.find("outputs/") :]
    if not rel.startswith("outputs/roadmap-grooming/") or not rel.endswith(".md"):
        return False
    return _TICKET_PASTE_RE.search(text or "") is not None


def is_claim_checked(
    rel_path: str, config: dict[str, Any], root: Path | None = None
) -> bool:
    """outputs/**/*.md deliverables that get the claim-table check (see shared-artifacts.json).

    Ticket-draft paste blocks under outputs/roadmap-grooming/ are working drafts
    for the tracker and are not scanned.
    """
    cc = config.get("claim_check") or {}
    rel = rel_path.replace("\\", "/").lstrip("./")
    if "/outputs/" in f"/{rel}" and not rel.startswith("outputs/"):
        rel = rel[rel.find("outputs/") :]
    if not rel.startswith("outputs/") or not rel.endswith(".md"):
        return False
    under = rel[len("outputs/") :]
    excludes = cc.get("exclude_globs") or []
    if excludes and _match_any(under, excludes):
        return False
    if not _match_any(under, cc.get("include_globs") or []):
        return False
    if root is not None and rel.startswith("outputs/roadmap-grooming/"):
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if is_roadmap_ticket_paste(rel, text):
            return False
    return True


def ledger_path_for(artifact: Path, root: Path, config: dict[str, Any]) -> Path | None:
    rel = rel_to_root(artifact, root)
    overrides = config.get("ledger_by_artifact") or {}
    if rel in overrides:
        return root / overrides[rel]
    # Also try basename key
    if artifact.name in overrides:
        return root / overrides[artifact.name]
    suffix = (config.get("ledger_convention") or {}).get(
        "sibling_suffix", "-number-ledger.md"
    )
    return artifact.with_name(artifact.stem + suffix)


def artifact_has_numbers(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    # Strip style/script roughly for html
    if path.suffix.lower() in {".html", ".htm"}:
        text = re.sub(r"<script\b[^>]*>.*?</script>", " ", text, flags=re.I | re.S)
        text = re.sub(r"<style\b[^>]*>.*?</style>", " ", text, flags=re.I | re.S)
        text = re.sub(r"<[^>]+>", " ", text)
    for m in _NUM_RE.finditer(text):
        norm = m.group(1).replace(",", "")
        try:
            val = float(norm)
        except ValueError:
            continue
        if abs(val) >= _MIN_ABS or "." in norm:
            return True
    return False


def git_has_blob(root: Path, rel: str, ref: str = "HEAD") -> bool:
    proc = subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{ref}:{rel}"],
        capture_output=True,
        text=True,
    )
    return proc.returncode == 0


def design_baselines_root(root: Path) -> Path:
    return root / "state" / "hooks" / DESIGN_BASELINES_DIRNAME


def design_baseline_path(root: Path, artifact: Path) -> Path:
    """Baseline copy path: state/hooks/design-baselines/<rel-to-root>."""
    rel = rel_to_root(artifact, root)
    return design_baselines_root(root) / rel


def write_design_baseline(root: Path, artifact: Path) -> Path:
    """Copy the current artifact over its design baseline. Returns baseline path."""
    dest = design_baseline_path(root, artifact)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(artifact, dest)
    return dest


def run_design_check(root: Path, artifact: Path) -> tuple[str, str]:
    """Return (status, message). status in pass|fail|new|skipped|n/a.

    Prefer ``--git HEAD`` when the file exists in git; otherwise compare against
    the last-passing baseline under ``state/hooks/design-baselines/``.

    On pass (or new), update the baseline to the current file. On fail, leave it.
    ``skipped`` is legacy / unavailable — treat as fail for shared HTML gates.
    """
    if artifact.suffix.lower() not in {".html", ".htm"}:
        return "n/a", "design check only applies to HTML"
    script = root / DESIGN_SCRIPT
    if not script.is_file():
        return "fail", "design check not installed (scripts/check_design_preserved.py missing)"
    if not artifact.is_file():
        return "fail", f"artifact missing: {artifact}"

    rel = rel_to_root(artifact, root)
    baseline = design_baseline_path(root, artifact)

    if git_has_blob(root, rel):
        cmd = [sys.executable, str(script), str(artifact), "--git", "HEAD"]
        source = "git HEAD"
    elif baseline.is_file():
        cmd = [
            sys.executable,
            str(script),
            str(artifact),
            "--before",
            str(baseline),
        ]
        source = f"baseline {rel_to_root(baseline, root)}"
    else:
        # Brand-new shared HTML: no prior version to compare. First state becomes baseline.
        write_design_baseline(root, artifact)
        return "new", "no prior version (git or baseline); seeded baseline from current file"

    proc = subprocess.run(
        cmd,
        cwd=str(root),
        capture_output=True,
        text=True,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    out = out.strip() or f"exit {proc.returncode}"
    if proc.returncode == 0:
        write_design_baseline(root, artifact)
        msg = out.splitlines()[0] if out else "PASS"
        return "pass", f"{msg} (via {source})"
    if proc.returncode == 2:
        # Usage / missing prior — do not soft-skip; gate must fail closed.
        return "fail", f"design check unavailable ({source}): {out}"
    return "fail", out


def run_number_check(root: Path, artifact: Path, config: dict[str, Any]) -> tuple[str, str]:
    """Return (status, message). Fail closed if script missing."""
    if not artifact_has_numbers(artifact):
        return "skipped", "no report-like numbers detected in artifact"
    script = root / NUMBER_SCRIPT
    if not script.is_file():
        return "fail", "number check not installed"
    ledger = ledger_path_for(artifact, root, config)
    if ledger is None or not ledger.is_file():
        expected = (
            artifact.with_name(artifact.stem + "-number-ledger.md").name
            if ledger is None
            else ledger.name
        )
        return "fail", f"number ledger missing (expected {expected})"
    proc = subprocess.run(
        [sys.executable, str(script), "--ledger", str(ledger), str(artifact)],
        cwd=str(root),
        capture_output=True,
        text=True,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    out = out.strip() or f"exit {proc.returncode}"
    if proc.returncode == 0:
        return "pass", out.splitlines()[0] if out else "PASS"
    return "fail", out[:2000]


def is_voice_checked(rel: str) -> bool:
    """True when the path is team-facing prose that scripts/check_voice.py covers."""
    path = rel.replace("\\", "/").lstrip("./")
    suffix = Path(path).suffix.lower()
    if suffix not in {".md", ".html", ".htm", ".txt"}:
        return False
    return any(path.startswith(prefix) for prefix in VOICE_PREFIXES)


def run_voice_check(root: Path, artifact: Path) -> tuple[str, str]:
    """Return (status, message). Uses --patterns-only so the hook is deterministic.

    Status is ``phrase-pass`` when the phrase list clears (model judge not run),
    ``not-run`` when the model judge could not run, ``fail`` on pattern hits,
    and never plain ``pass`` for a patterns-only result. Design and number
    gates do not judge prose.
    """
    rel = rel_to_root(artifact, root)
    if not is_voice_checked(rel):
        return "n/a", "phrase check only for team-facing drafts"
    script = root / VOICE_SCRIPT
    if not script.is_file():
        return "fail", "voice check not installed (scripts/check_voice.py missing)"
    if not artifact.is_file():
        return "fail", f"artifact missing: {artifact}"
    proc = subprocess.run(
        [sys.executable, str(script), "--patterns-only", "--root", str(root), str(artifact)],
        cwd=str(root),
        capture_output=True,
        text=True,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    out = out.strip() or f"exit {proc.returncode}"
    first = out.splitlines()[0] if out else ""
    if proc.returncode != 0:
        return "fail", out[:2000]
    if first.startswith("phrase check passed"):
        return "phrase-pass", first
    if first.startswith("voice judge did not run"):
        return "not-run", first
    # Patterns-only must not record a full voice pass.
    return "phrase-pass", first or "phrase check passed (model voice judge not run)"


REVIEWER_TYPE = "draft-reviewer"
REVIEWER_FILE = "agents/draft-reviewer.md"
REVIEWS_KEY = "draft_reviews"
REVIEWED_IN_SESSION_KEY = "draft_reviewed_in_session"


def is_draft_review(payload: dict[str, Any]) -> bool:
    """The reviewer agent, or a general worker told to follow its file (chats that predate the agent)."""
    if payload.get("subagent_type") == REVIEWER_TYPE:
        return True
    return REVIEWER_FILE in (payload.get("task") or "")


def needs_draft_review(rel: str, root: Path | None = None) -> bool:
    """Output kinds a person reads (per .claude/output-kinds.json); sidecars and machine files are skipped."""
    if root is not None:
        return bool(gate_scope(root, rel)["review"])
    return is_voice_checked(rel) and "number-ledger" not in Path(rel).name


def mark_reviewed(root: Path, session_id: str | None, task: str = "") -> list[str]:
    """Record the reviewed drafts' current bytes.

    Only drafts the reviewer was given (their path appears in the task) are
    marked. A task that names none of the session's drafts marks them all.
    """
    if not session_id:
        return []
    status = load_status(root)
    arts = ((status.get("sessions") or {}).get(session_id) or {}).get("artifacts") or {}
    reviews = status.setdefault(REVIEWS_KEY, {})
    candidates = [rel for rel in arts if needs_draft_review(rel, root) and (root / rel).is_file()]
    named = [rel for rel in candidates if rel in (task or "")]
    in_session = status.setdefault(REVIEWED_IN_SESSION_KEY, {})
    marked = []
    for rel in named or candidates:
        reviews[rel] = file_hash(root / rel)
        in_session[f"{session_id}|{rel}"] = True
        marked.append(rel)
    save_status(root, status)
    return marked


def reviewed_in_session(root: Path, session_id: str | None, rel: str) -> bool:
    """True once a draft has had one review in this chat; edits that apply its findings do not re-trigger it."""
    if not session_id:
        return False
    return bool((load_status(root).get(REVIEWED_IN_SESSION_KEY) or {}).get(f"{session_id}|{rel}"))


def reviews_pending(root: Path, session_id: str | None) -> list[tuple[str, str]]:
    """(path, current hash) for drafts edited in the session since their last draft review."""
    if not session_id:
        return []
    status = load_status(root)
    arts = ((status.get("sessions") or {}).get(session_id) or {}).get("artifacts") or {}
    reviews = status.get(REVIEWS_KEY) or {}
    pending = []
    for rel in arts:
        path = root / rel
        if not path.is_file() or not needs_draft_review(rel, root):
            continue
        current = file_hash(path)
        if reviews.get(rel) != current:
            pending.append((rel, current))
    return pending


def failure_lines(failures: list[dict[str, Any]]) -> list[str]:
    """One line per failing file: path, kind, which checks fail, and their messages."""
    lines = []
    for f in failures:
        msgs = "; ".join(f.get("messages") or []) or "(no detail)"
        failing = [k for k in ("design", "number", "claims", "rules", "labels", "result", "kit")
                   if f.get(k) not in (None, "n/a", "pass", "new", "skipped")]
        kind = f" ({f['kind']})" if f.get("kind") else ""
        lines.append(f"- `{f.get('path')}`{kind}: {f.get('fail_reason')}; failing: "
                     f"{', '.join(failing) or 'see detail'}; {msgs}")
    return lines


def review_instructions(paths: list[str]) -> str:
    if not paths:
        return ""
    return (
        "Draft review: before the PM sees these drafts, dispatch the `draft-reviewer` subagent "
        "(if that type is not offered, a general subagent told to follow "
        "`.claude/agents/draft-reviewer.md`) once per file: " + ", ".join(f"`{p}`" for p in paths) + ". In the prompt, give "
        "the file path, the earlier version's path if you kept one, every instruction the PM "
        "gave about this draft in this chat (verbatim, oldest first), the template or workflow "
        "it follows, and the audience. Fix each finding that holds. In the reply, name any "
        "finding you did not apply and why.\n"
    )


GATE_FIX_STEPS = (
    "Fix each failing check, then continue. `design:` restore the page's design "
    "(`python3 scripts/check_design_preserved.py <path>`); only the PM's explicit ask accepts a redesign "
    "(`python3 scripts/accept_design_baseline.py <path>`). `number:` every number traces to "
    "`<artifact-stem>-number-ledger.md` (`python3 scripts/check_number_consistency.py --ledger <ledger> <artifact>`), "
    "and the ledger cites real results. `claims:` check each person or absence claim against the source and "
    "cite it in the sentence (or, on a sidecar kind, in the ledger or `.sources.md`); never a claim table. "
    "`rules:` a settled product rule (`reference/context/product-rules.json`) is broken; fix the line. "
    "`labels:` replace workspace labels with plain words. `result:` the saved file is an error, a setup log, "
    "or empty; rerun the query and do not cite it. `kit:` the public kit stays generic "
    "(`python3 scripts/check_kit_generic.py <path>`). A file's checks come from its kind: "
    "`python3 scripts/output_kinds.py classify <path>`.\n"
)


def run_kit_check(root: Path, path: Path) -> tuple[str, str]:
    """Public-kit files (reached through the live symlinks) must not name private context.

    Returns ("n/a", "") for files outside the kit or gitignored there.
    """
    kit = (root / ".claude").resolve().parent
    script_dir = kit / "scripts"
    if not (script_dir / "check_kit_generic.py").is_file():
        return "n/a", ""
    try:
        full = path.resolve()
        full.relative_to(kit.parent if (kit.parent / ".git").exists() else kit)
    except ValueError:
        return "n/a", ""
    if not full.is_file():
        return "n/a", ""
    if str(script_dir) not in sys.path:
        sys.path.insert(0, str(script_dir))
    try:
        import check_kit_generic as ckg  # type: ignore
    except Exception as exc:  # fail open
        return "n/a", f"kit check unavailable: {exc}"
    if subprocess.run(["git", "check-ignore", "-q", str(full)], cwd=str(ckg.REPO)).returncode == 0:
        return "n/a", ""
    hits = ckg.scan([full])
    if not hits:
        return "pass", ""
    return "fail", "; ".join(hits[:10]) + ". " + ckg.FIX


KINDS_TABLE = ".claude/output-kinds.json"
KINDS_MODULE = "scripts/output_kinds.py"
_TEXT_SUFFIXES = {".md", ".html", ".htm", ".txt"}


def _load_module(path: Path, name: str):
    if not path.is_file():
        return None
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    try:
        sys.modules[name] = module
        spec.loader.exec_module(module)
    except Exception:  # fail open to the folder scopes
        sys.modules.pop(name, None)
        return None
    return module


def output_kinds(root: Path):
    """scripts/output_kinds.py when the workspace has a kinds table, else None."""
    if not (root / KINDS_TABLE).is_file():
        return None
    return _load_module(root / KINDS_MODULE, "_pmw_output_kinds")


def gate_scope(root: Path, rel: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Which gates a file gets, from its output kind (.claude/output-kinds.json).

    Without a kinds table, falls back to the folder scopes in shared-artifacts.json.
    numbers is "required" (ledger must exist when the file has numbers),
    "if_ledger" (checked when a ledger exists) or "off"; claims is "inline",
    "sidecar" or "off".
    """
    config = config if config is not None else load_config(root)
    suffix = Path(rel).suffix.lower()
    scope: dict[str, Any] = {"kind": None, "warn": "", "design": False, "numbers": "off",
                             "claims": "off", "review": False, "rules": False,
                             "labels": False, "result": False, "web_search": False}
    module = output_kinds(root)
    if module is not None:
        kind = module.classify(root, rel)
        if kind is None:
            return scope
        numbers = kind.checks.get("numbers") or "off"
        scope.update(
            kind=kind.id,
            warn=kind.warn,
            design=kind.has("design_preserved") and suffix in {".html", ".htm"},
            numbers=("required" if numbers is True else numbers) if suffix in _TEXT_SUFFIXES else "off",
            claims=kind.claims if suffix == ".md" else "off",
            review=kind.has("review") and suffix in _TEXT_SUFFIXES,
            rules=kind.has("product_rules") and suffix in _TEXT_SUFFIXES,
            labels=kind.has("labels") and suffix in _TEXT_SUFFIXES,
            result=kind.has("result_real"),
            web_search=kind.has("web_search_axes") and suffix == ".md",
        )
    else:
        shared = is_shared_artifact(rel, config)
        scope.update(
            design=shared and suffix in {".html", ".htm"},
            numbers="required" if shared else "off",
            claims="inline" if is_claim_checked(rel, config) else "off",
            review=is_voice_checked(rel) and "number-ledger" not in Path(rel).name,
        )
    if scope["claims"] != "off":
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        if is_roadmap_ticket_paste(rel, text):
            scope["claims"] = "off"
    return scope


def gated(scope: dict[str, Any]) -> bool:
    return bool(scope["design"] or scope["numbers"] != "off" or scope["claims"] != "off"
                or scope["review"] or scope["rules"] or scope["labels"] or scope["result"]
                or scope.get("web_search"))


def run_rules_check(root: Path, artifact: Path) -> tuple[str, str]:
    """Standing product rules (reference/context/product-rules.json)."""
    module = output_kinds(root)
    if module is None:
        return "n/a", ""
    rules = module.load_rules(root)
    if not rules:
        return "n/a", "no product rules file"
    try:
        text = artifact.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return "fail", f"unreadable: {exc}"
    hits = module.product_rule_hits(text, rules)
    if not hits:
        return "pass", ""
    return "fail", "; ".join(f"line {h.line} ({h.rule}): {h.message} — \"{h.text}\"" for h in hits[:8])


def run_result_check(root: Path, artifact: Path) -> tuple[str, str]:
    """A saved query result that is an error, a setup log, or empty."""
    module = output_kinds(root)
    if module is None:
        return "n/a", ""
    problems = module.result_problems(artifact, named_ok=True)
    return ("fail", "; ".join(problems)) if problems else ("pass", "")


def run_web_search_check(root: Path, artifact: Path) -> tuple[str, str]:
    """A state/web-search/*.md capture must cover its axes and avoid vendor-doc-only Problem/User grounding."""
    module = output_kinds(root)
    if module is None or not hasattr(module, "web_search_problems"):
        return "n/a", ""
    problems = module.web_search_problems(artifact)
    return ("fail", "; ".join(problems)) if problems else ("pass", "")


def run_label_check(root: Path, artifact: Path) -> tuple[str, str]:
    """Workspace labels (register ids, workspace paths, provenance tags, internal aliases)."""
    claude_hooks = root / ".claude" / "hooks"
    # That checker imports its own `_common`; a hook folder's shim may already hold this library under that name.
    ours = sys.modules.pop("_common", None)
    sys.path.insert(0, str(claude_hooks))
    try:
        module = _load_module(claude_hooks / "check_external_artifact.py", "_pmw_external")
    finally:
        sys.path.remove(str(claude_hooks))
        sys.modules.pop("_common", None)
        if ours is not None:
            sys.modules["_common"] = ours
    if module is None:
        return "n/a", "label check unavailable"
    try:
        text = artifact.read_text(encoding="utf-8", errors="replace")
        phrases = module.blocking_phrases(module.load_aliases(root))
    except Exception:
        phrases = []
        try:
            text = artifact.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return "fail", f"unreadable: {exc}"
    hits = module.find_banned(text, phrases)
    if not hits:
        return "pass", ""
    return "fail", "workspace labels a reader would not know: " + ", ".join(hits[:12])


def sidecar_text(artifact: Path, root: Path, config: dict[str, Any]) -> str:
    """The number ledger and .sources.md next to a file, where its sources live."""
    parts = []
    for side in (ledger_path_for(artifact, root, config),
                 artifact.with_name(artifact.stem + ".sources.md"),
                 artifact.with_name("sources.md")):
        if side is not None and side.is_file():
            try:
                parts.append(side.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
    return "\n".join(parts)


def run_claims_check(root: Path, artifact: Path, mode: str, config: dict[str, Any]) -> tuple[str, str]:
    try:
        text = artifact.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return "fail", f"unreadable: {exc}"
    side = sidecar_text(artifact, root, config) if mode == "sidecar" else None
    verdict = claims_verdict(text, root, mode="file", sidecar=side)
    if verdict["ok"]:
        return ("pass" if verdict["flagged"] else "n/a"), ""
    # An assignee or owner the file got from Jira (an issue key on the same line) is sourced by that key. The check
    # was failing working files over "Assigned to X" lines copied from Jira, which is the Nov 7 loop.
    found = verdict["found"]
    keyed = [p for p in found.get("people", []) if _ISSUE_KEY_RE.search(_line_at(text, text.find(p)) if p in text else "")]
    if keyed and not found.get("absence") and not found.get("wrong_pm") and len(keyed) == len(found.get("people", [])):
        return "pass", ""
    where = "in the sentence, the number ledger, or the .sources.md sidecar" if mode == "sidecar" else "in the sentence"
    return "fail", f"{verdict['table']} (cite it {where}); found {verdict['found']}"


def record_gate(
    root: Path,
    payload: dict[str, Any],
    artifact: Path,
    design: str,
    number: str,
    messages: list[str],
    claims: str = "n/a",
    kit: str = "n/a",
    voice: str = "n/a",
    rules: str = "n/a",
    labels: str = "n/a",
    result: str = "n/a",
    web_search: str = "n/a",
    kind: str | None = None,
) -> dict[str, Any]:
    status = load_status(root)
    rel = rel_to_root(artifact, root)
    try:
        st = artifact.stat()
        mtime = int(st.st_mtime)
        digest = file_hash(artifact)
    except OSError:
        mtime = 0
        digest = ""
    session_id = (
        payload.get("conversation_id")
        or payload.get("session_id")
        or payload.get("parent_conversation_id")
        or "unknown"
    )
    # Design: pass / n/a / new are ok. skipped is a FAIL for shared HTML
    # (no prior version must be recorded as new, not skipped).
    # Number: skipped/n/a remain non-blocking for that dimension.
    # Voice: pass = model judge passed; phrase-pass = patterns-only cleared;
    # not-run = model judge unavailable (does not block save); n/a = out of
    # scope. fail blocks ready (heavy AI speak / contrast tics). Never treat
    # phrase-pass as a full voice pass.
    design_ok = design in {"pass", "n/a", "new"}
    number_ok = number in {"pass", "skipped", "n/a"}
    claims_ok = claims in {"pass", "n/a"}
    kit_ok = kit in {"pass", "n/a"}
    voice_ok = voice in {"pass", "n/a", "phrase-pass", "not-run"}
    extra_ok = all(s in {"pass", "n/a"} for s in (rules, labels, result, web_search))
    both_pass = design_ok and number_ok and claims_ok and kit_ok and voice_ok and extra_ok
    record = {
        "path": rel,
        "kind": kind,
        "mtime": mtime,
        "hash": digest,
        "design": design,
        "number": number,
        "claims": claims,
        "kit": kit,
        "voice": voice,
        "rules": rules,
        "labels": labels,
        "result": result,
        "web_search": web_search,
        "timestamp": utc_now(),
        "messages": messages,
        "session_id": session_id,
        "pass_hash": digest if both_pass else None,
        "ok": both_pass,
    }
    if not both_pass:
        record["pass_hash"] = None
    status.setdefault("sessions", {}).setdefault(session_id, {}).setdefault(
        "artifacts", {}
    )[rel] = record
    status.setdefault("files", {})[rel] = record
    save_status(root, status)
    return record


def recheck_file(root: Path, path: Path, session_id: str | None) -> dict[str, Any] | None:
    """Run the same gates afterFileEdit runs and record the result.

    Returns the new record, or None when the file is not gated.
    """
    return run_gates(root, path, {"conversation_id": session_id} if session_id else {})


def run_gates(root: Path, path: Path, payload: dict[str, Any]) -> dict[str, Any] | None:
    """Run every gate the file's output kind calls for and record the result.

    Returns the record, or None when the file is not gated.
    """
    config = load_config(root)
    rel = rel_to_root(path, root)
    scope = gate_scope(root, rel, config)
    kit_status, kit_msg = run_kit_check(root, path)
    if not gated(scope) and kit_status == "n/a":
        return None
    results: dict[str, tuple[str, str]] = {"kit": (kit_status, kit_msg)}
    results["design"] = run_design_check(root, path) if scope["design"] else ("n/a", "")
    if scope["numbers"] == "off":
        results["number"] = ("n/a", "")
    elif scope["numbers"] == "if_ledger" and not (ledger_path_for(path, root, config) or root / ".none").is_file():
        results["number"] = ("skipped", "no number ledger; this kind is checked only when one exists")
    else:
        results["number"] = run_number_check(root, path, config)
        module = output_kinds(root)
        ledger = ledger_path_for(path, root, config)
        bad = module.cited_bad_results(root, ledger) if module and ledger and ledger.is_file() else []
        if bad:
            results["number"] = ("fail", "the ledger cites saved files that are not results: " + "; ".join(bad[:5]))
    results["voice"] = run_voice_check(root, path) if scope["review"] else ("n/a", "")
    results["claims"] = run_claims_check(root, path, scope["claims"], config) if scope["claims"] != "off" else ("n/a", "")
    results["rules"] = run_rules_check(root, path) if scope["rules"] else ("n/a", "")
    results["labels"] = run_label_check(root, path) if scope["labels"] else ("n/a", "")
    results["result"] = run_result_check(root, path) if scope["result"] else ("n/a", "")
    results["web_search"] = run_web_search_check(root, path) if scope.get("web_search") else ("n/a", "")
    messages = [f"{name}: {msg}" for name, (status, msg) in results.items() if status == "fail"]
    messages += [f"{name}={status}: {msg}" for name, (status, msg) in results.items()
                 if status not in {"fail", "n/a", "pass"} and msg]
    if scope["warn"]:
        messages.append(f"kind: {scope['warn']}")
    return record_gate(
        root,
        payload,
        path,
        results["design"][0],
        results["number"][0],
        messages,
        claims=results["claims"][0],
        kit=kit_status,
        voice=results["voice"][0],
        rules=results["rules"][0],
        labels=results["labels"][0],
        result=results["result"][0],
        web_search=results["web_search"][0],
        kind=scope["kind"],
    )


def gate_failures_for_session(root: Path, session_id: str | None) -> list[dict[str, Any]]:
    status = load_status(root)
    failures: list[dict[str, Any]] = []
    seen: set[str] = set()
    latest = status.get("files") or {}

    def consider(rec: dict[str, Any]) -> None:
        path = rec.get("path") or ""
        if not path or path in seen:
            return
        seen.add(path)
        # Session entries are membership pointers; the newest check of the file wins.
        rec = latest.get(path, rec)
        abs_path = root / path
        reason = None
        if not abs_path.is_file():
            # Artifact gone; drop from consideration
            return
        try:
            current = file_hash(abs_path)
        except OSError:
            current = ""
        if not rec.get("ok"):
            reason = "gate missing or failing"
        elif rec.get("pass_hash") and current != rec.get("pass_hash"):
            reason = "hash changed since last passing check"
        elif current and current != rec.get("hash"):
            # Edited after last check without a new gate run
            reason = "hash changed since last check"
        if reason:
            # Re-run on the current bytes before sending the agent back. The edit
            # hook can land after stop, and a stored claims fail must not keep
            # firing once the file is no longer a claim-checked deliverable.
            fresh = recheck_file(root, abs_path, session_id or rec.get("session_id"))
            if fresh is None or fresh.get("ok"):
                return
            rec = fresh
            reason = "gate missing or failing"
            failures.append({**rec, "fail_reason": reason, "current_hash": current})

    if session_id and session_id in status.get("sessions", {}):
        arts = status["sessions"][session_id].get("artifacts") or {}
        for rec in arts.values():
            consider(rec)
    elif not session_id:
        # Fallback: all tracked files (when session id absent)
        for rec in (status.get("files") or {}).values():
            consider(rec)
    # Worker failures that could not be tied to a parent conversation.
    for rec in pending_failures(status):
        consider(rec)
    return failures


# ---------------------------------------------------------------------------
# Claim checks. A flagged claim passes when the sentence cites a source.
# A claim table is never the proof, and never something to write into a file or a reply.
# ---------------------------------------------------------------------------

PENDING_MAX_AGE_HOURS = 24

_ABSENCE_PATTERNS = [
    r"\bno (?:existing |linked |matching |open |jira )?(?:prds?|tickets?|epics?|stor(?:y|ies)|jira (?:tickets?|issues?|epics?))\b"
    r"(?!\s+(?:keys?|numbers?|ids?|prefix(?:es)?|titles?|pages?|links? (?:in|format))\b)",
    r"\b(?:needs?|needed|requires?) (?:a |an )?(?:new )?prd\b",
    r"\bprd (?:is )?(?:needed|missing|required)\b",
    r"\bmissing (?:a |the )?prd\b",
    r"\b(?:empty|blank) description\b",
    r"\bdescription (?:is )?(?:empty|blank)\b",
    r"\b(?:is|are|looks|marked|now|went|gone) stale\b",
    r"\bstale (?:tickets?|epics?|stor(?:y|ies)|prds?|pages?|docs?|status|issues?)\b",
]
_ABSENCE_RE = [re.compile(p, re.I) for p in _ABSENCE_PATTERNS]
# Documents may say there is no PRD, no ticket, or no epic. That is not a
# missing attachment. Absence checks run on replies and worker results only.

_NAME = r"@?([A-Z][a-z]+(?:[ ][A-Z][a-z]+)?)"
_ASSIGN_RE = re.compile(
    r"\b(?:[Aa]ssigned to|ASSIGNED TO|[Aa]ssignee\s*[:=]|[Oo]wner\s*[:=]|[Oo]wned by|DRI\s*[:=]|[Rr]eporter\s*[:=])\s*\**\s*"
    + _NAME
)
_PM_NAME_RE = re.compile(
    r"\b(?:the )?PM\s*(?:\(|:|=|is\s+)\s*\**\s*" + _NAME + r"(?=\**\s*(?:[),.;]|$))", re.M
)
_FILE_ASSIGN_RE = re.compile(r"\b(?:[Aa]ssigned to|ASSIGNED TO)\s*\**\s*" + _NAME)
_NOT_NAMES = {
    "The", "This", "That", "None", "Nobody", "Unassigned", "Tbd", "TBD", "Me", "You",
    "Pm", "PM", "Whom", "Whoever", "Someone", "Anyone", "Team", "Eng", "Engineering",
    "Design", "Product", "Jira", "Confluence", "Unknown", "Null", "Empty", "Same",
}

_CLAIM_HEADER_RE = re.compile(r"^\s*\|.*\bclaims?\b.*\|", re.I)
_EMPTY_SOURCE = {"", "-", "—", "–", "none", "n/a", "na", "tbd", "?", "[needs input]"}


def load_identity(root: Path | None = None) -> dict[str, Any]:
    """The user's identity: `.claude/identity.json` (the old home was the Cursor hook folder, still read)."""
    for base in dict.fromkeys((root or DEFAULT_ROOT, DEFAULT_ROOT)):
        path = next((p for p in (base / ".claude" / "identity.json",
                                 base / ".cursor" / "hooks" / "pm-identity.json") if p.is_file()), None)
        if path is not None:
            break
    else:
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _strip_code(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text or "", flags=re.S)
    return re.sub(r"`[^`\n]*`", " ", text)


# A phrase in quotation marks is being talked about, not claimed.
_QUOTED_RE = re.compile(r"\"[^\"\n]{1,200}\"|“[^”\n]{1,200}”")
# Draft fields, not a statement that a document is missing. A "PRD link:" line
# (including "PRD link: none" and a parenthetical "no PRD for …") is one field.
# A line that is only "no PRD" is the same kind of note. A sentence still counts.
_PRD_LINK_LINE_RE = re.compile(r"PRD link\s*:", re.I)
_BARE_NO_PRD_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*)?no\s+prds?(?:\*\*)?\s*[.]?\s*$",
    re.I,
)
_ISSUE_KEY_RE = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")
_KEY_WINDOW = 200
# Proof that a check happened. A ticket key on its own is not proof.
_SOURCE_MARK_RE = re.compile(
    r"\bJQL\b|[\w./~-]+\.(?:md|py|csv|html|tsx|ts|js|yaml|yml|json)\b|pages/\d{6,}",
    re.I,
)


def _strip_quotes(text: str) -> str:
    return _QUOTED_RE.sub(" ", text)


def _line_at(body: str, pos: int) -> str:
    lo = body.rfind("\n", 0, pos) + 1
    hi = body.find("\n", pos)
    hi = len(body) if hi == -1 else hi
    return body[lo:hi]


def _claim_window(body: str, start: int, end: int) -> str:
    """The claim's line plus the next two lines, bounded around the match."""
    lo = body.rfind("\n", 0, start) + 1
    hi = end
    for _ in range(3):
        nxt = body.find("\n", hi + 1)
        if nxt == -1:
            hi = len(body)
            break
        hi = nxt
    lo = max(lo, start - _KEY_WINDOW)
    hi = min(len(body), max(hi, end + _KEY_WINDOW))
    return body[lo:hi]


def _near_keys(body: str, start: int, end: int) -> set[str]:
    """Issue keys in the same line as the match, within a bounded window."""
    return set(_ISSUE_KEY_RE.findall(_claim_window(body, start, end)))


def _window_sourced(window: str) -> bool:
    return bool(_SOURCE_MARK_RE.search(window))


def find_claims(
    text: str,
    pm_first_name: str | None = None,
    mode: str = "message",
    sourced_keys: set[str] | None = None,
) -> dict[str, list[str]]:
    """Return {'absence': [...], 'people': [...], 'wrong_pm': [...]} snippets found.

    mode="message" (worker results) uses every pattern. mode="reply" (the
    coordinator's own replies) flags people and a wrong PM name, not absence:
    a reply that says "no PRD" is usually talking about the check or the PM's
    own decision, and worker absence claims are caught at subagentStop.
    mode="file" (outputs .md) flags "assigned to <not the PM>"
    and a wrong PM name. It does not flag "no PRD" or "no ticket": a document is
    allowed to say that.

    In message and reply mode, quoted phrases are ignored, and an absence claim
    is dropped when every issue key next to it was already cited with a source
    earlier in the same conversation (``sourced_keys``). A claim table is not a
    source.
    """
    body = _strip_code(text)
    file_mode = mode == "file"
    if not file_mode:
        body = _strip_quotes(body)
    out: dict[str, list[str]] = {"absence": [], "people": [], "wrong_pm": []}
    for rx in ([] if mode in ("file", "reply") else _ABSENCE_RE):
        for m in rx.finditer(body):
            line = _line_at(body, m.start())
            if _PRD_LINK_LINE_RE.search(line) or _BARE_NO_PRD_LINE_RE.match(line):
                continue
            if _window_sourced(_claim_window(body, m.start(), m.end())):
                continue
            if not file_mode and sourced_keys:
                keys = _near_keys(body, m.start(), m.end())
                if keys and keys <= sourced_keys:
                    continue
            out["absence"].append(m.group(0))
    for m in (_FILE_ASSIGN_RE if file_mode else _ASSIGN_RE).finditer(body):
        first = m.group(1).split()[0]
        if first in _NOT_NAMES or (file_mode and first == pm_first_name):
            continue
        if _window_sourced(_claim_window(body, m.start(), m.end())):
            continue
        out["people"].append(m.group(0).strip())
    for m in _PM_NAME_RE.finditer(body):
        name = m.group(1)
        first = name.split()[0]
        if first in _NOT_NAMES:
            continue
        if pm_first_name and first != pm_first_name:
            out["wrong_pm"].append(m.group(0).strip())
    for k in out:
        out[k] = list(dict.fromkeys(out[k]))[:8]
    return out


def has_sourced_claim_table(text: str) -> tuple[bool, str]:
    """A markdown table whose header has a Claim column and a Source/Evidence column,
    with at least one data row whose source cell is filled in."""
    lines = (text or "").splitlines()
    for i, line in enumerate(lines):
        if not _CLAIM_HEADER_RE.match(line):
            continue
        cells = [c.strip().lower() for c in line.strip().strip("|").split("|")]
        src_idx = next(
            (j for j, c in enumerate(cells) if re.search(r"\b(source|evidence)\b", c)),
            None,
        )
        if src_idx is None:
            continue
        rows = 0
        for row in lines[i + 1 :]:
            if not row.strip().startswith("|"):
                break
            if re.match(r"^\s*\|[\s:|-]+\|\s*$", row):
                continue
            rc = [c.strip() for c in row.strip().strip("|").split("|")]
            if src_idx < len(rc) and rc[src_idx].strip("* ").lower() not in _EMPTY_SOURCE:
                rows += 1
        if rows:
            return True, f"claim table with {rows} sourced row(s)"
        return False, "claim table present but no row has a source"
    return False, "no claim table (| Claim | Source | … |)"


def sourced_text_keys(text: str) -> set[str]:
    """Issue keys that sit next to a source marker (JQL, a file path, a page id)."""
    body = _strip_code(text or "")
    keys: set[str] = set()
    for m in _ISSUE_KEY_RE.finditer(body):
        if _window_sourced(_claim_window(body, m.start(), m.end())):
            keys.add(m.group(0))
    return keys


def sourced_table_keys(text: str) -> set[str]:
    """Issue keys cited with a source. A claim table does not count."""
    return sourced_text_keys(text)


def claims_verdict(
    text: str,
    root: Path | None = None,
    mode: str = "message",
    sourced_keys: set[str] | None = None,
    sidecar: str | None = None,
) -> dict[str, Any]:
    """``sidecar``: text of the file's ledger or .sources.md. A person or absence
    claim passes when the sidecar names it on a line that cites a source."""
    ident = load_identity(root)
    first = (ident.get("name") or "").split()[0] if ident.get("name") else None
    found = find_claims(text, first, mode, sourced_keys)
    if sidecar:
        sourced_lines = [line for line in sidecar.splitlines() if _window_sourced(line)]

        def in_sidecar(snippet: str) -> bool:
            names = re.findall(r"\b[A-Z][a-z]+(?: [A-Z][a-z]+)?\b", snippet)
            names = [n for n in names if n.split()[0] not in _NOT_NAMES and n not in {"Assigned", "ASSIGNED"}]
            probe = names[-1] if names else snippet.strip().lower()
            return any(probe.lower() in line.lower() for line in sourced_lines)

        found["people"] = [s for s in found["people"] if not in_sidecar(s)]
        found["absence"] = [s for s in found["absence"] if not in_sidecar(s)]
    flagged = bool(found["absence"] or found["people"] or found["wrong_pm"])
    if found["wrong_pm"]:
        ok = False
        note = "wrong PM name"
    elif not flagged:
        ok = True
        note = "no unsourced claim"
    else:
        ok = False
        note = "claim has no source in the text"
    return {"ok": ok, "flagged": flagged, "found": found, "table": note}


def claims_followup_text(verdict: dict[str, Any], root: Path | None = None, who: str = "worker") -> str:
    ident = load_identity(root)
    pm = ident.get("name") or "[NEEDS INPUT: PM name/email]"
    f = verdict["found"]
    bits = []
    if f["absence"]:
        bits.append("absence/staleness claims: " + "; ".join(f'"{s}"' for s in f["absence"]))
    if f["people"]:
        bits.append("person/assignment claims: " + "; ".join(f'"{s}"' for s in f["people"]))
    if f["wrong_pm"]:
        bits.append(
            f"you named someone other than {pm} as the PM: "
            + "; ".join(f'"{s}"' for s in f["wrong_pm"])
            + f". The PM is {pm}. Never infer a person from a username, path, or account name"
        )
    return (
        f"Claim check failed ({verdict['table']}). Found {'; '.join(bits)}.\n"
        "Re-check each claim against the source before this goes to the PM. For an absence claim, "
        "check the artifact's own links and Sources section, not one search. If the source does not "
        "hold, correct or remove the sentence. If it holds, cite the source in the sentence (a Jira "
        "key plus the JQL or issue fetch, a Confluence page id and version, or file:line). Do not add "
        "a claim table to a file, a reply, or a worker result. Never invent a person, owner, date, "
        "metric, status, or decision."
    )


def pending_failures(status: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    now = datetime.now(timezone.utc)
    for rec in (status.get("pending") or {}).values():
        try:
            ts = datetime.fromisoformat(rec.get("pending_since", ""))
        except ValueError:
            continue
        if (now - ts).total_seconds() <= PENDING_MAX_AGE_HOURS * 3600:
            out.append(rec)
    return out


def refile_for_parent(root: Path, parent_id: str | None, rel_paths: list[str]) -> list[str]:
    """Attach the latest gate record for each worker-modified file to the parent
    conversation (or the shared pending list when no parent id). Returns failing paths."""
    status = load_status(root)
    files = status.get("files") or {}
    failing = []
    for rel in rel_paths:
        rec = files.get(rel)
        if not rec:
            continue
        if parent_id:
            status.setdefault("sessions", {}).setdefault(parent_id, {}).setdefault(
                "artifacts", {}
            )[rel] = rec
        elif not rec.get("ok"):
            status.setdefault("pending", {})[rel] = {**rec, "pending_since": utc_now()}
        if not rec.get("ok"):
            failing.append(rel)
    save_status(root, status)
    return failing


def add_relay_failure(root: Path, session_id: str, entry: dict[str, Any]) -> None:
    status = load_status(root)
    sess = status.setdefault("sessions", {}).setdefault(session_id or "unknown", {})
    sess.setdefault("relay_failures", []).append({"ts": utc_now(), **entry})
    save_status(root, status)


def get_sourced_keys(root: Path, session_id: str | None) -> set[str]:
    status = load_status(root)
    sess = (status.get("sessions") or {}).get(session_id or "") or {}
    return set(sess.get("sourced_keys") or [])


def add_sourced_keys(root: Path, session_id: str | None, keys: set[str]) -> None:
    if not keys:
        return
    status = load_status(root)
    sess = status.setdefault("sessions", {}).setdefault(session_id or "unknown", {})
    sess["sourced_keys"] = sorted(set(sess.get("sourced_keys") or []) | keys)
    save_status(root, status)


def pop_relay_failures(root: Path, session_id: str | None) -> list[dict[str, Any]]:
    status = load_status(root)
    sess = (status.get("sessions") or {}).get(session_id or "") or {}
    items = sess.pop("relay_failures", []) if sess else []
    if items:
        save_status(root, status)
    return items


NOTES_KEY = "notes"
MAX_NOTES = 3


def add_note(root: Path, session_id: str | None, text: str) -> None:
    """Queue text for the agent. postToolUse hands it over as hidden context; it never becomes a chat message.

    A stop hook's followup_message is submitted as the next user message, so anything meant for the agent that
    goes out that way shows up in the PM's chat as if the PM had typed it."""
    if not text or not session_id:
        return
    status = load_status(root)
    sess = status.setdefault("sessions", {}).setdefault(session_id, {})
    notes = sess.setdefault(NOTES_KEY, [])
    if text not in notes:
        sess[NOTES_KEY] = (notes + [text])[-MAX_NOTES:]
    save_status(root, status)


def take_notes(root: Path, session_id: str | None) -> list[str]:
    """The queued notes for a conversation, removed so each is given once."""
    if not session_id:
        return []
    status = load_status(root)
    sess = (status.get("sessions") or {}).get(session_id) or {}
    notes = sess.pop(NOTES_KEY, []) if sess else []
    if notes:
        save_status(root, status)
    return [n for n in notes if isinstance(n, str)]


def normalize_rel(path_like: Any, root: Path) -> str | None:
    if isinstance(path_like, dict):
        path_like = path_like.get("path") or path_like.get("file_path")
    if not path_like:
        return None
    p = Path(str(path_like))
    if not p.is_absolute():
        p = root / p
    return rel_to_root(p, root)


def looks_like_shared_edit_task(task: str, config: dict[str, Any]) -> bool:
    """True when a Task prompt looks like it will edit a shared artifact / outputs file.

    Detector (documented in README): false denies preferred over silent skips.
    Read-only research must not match.

    Implementation notes:
    - Strip negated phrases (\"do not edit\") before scanning write verbs so
      \"Do not edit any files\" is not treated as a write.
    - Require a write verb (word-boundary) plus an outputs/ path or shared name.
    """
    t = task or ""
    lower = t.lower()

    read_only_markers = (
        "read-only",
        "readonly",
        "research only",
        "explore only",
        "summarize only",
        "no file writes",
        "without editing",
    )
    # Remove negated write instructions before verb scan
    cleaned = re.sub(
        r"\b(do\s+not|don't|dont)\s+"
        r"(edit|modify|change|write|update|rewrite|revise|overwrite|patch|fix|extend)"
        r"(\s+any)?(\s+files?)?",
        " ",
        lower,
    )
    cleaned = re.sub(r"\bwithout\s+editing\b", " ", cleaned)

    write_re = re.compile(
        r"\b(edit|update|rewrite|revise|modify|overwrite|patch|extend)\b|"
        r"\b(add to|in place|write to|write over)\b"
    )
    has_write = bool(write_re.search(cleaned))
    has_read_only = any(m in lower for m in read_only_markers) or bool(
        re.search(
            r"\b(do\s+not|don't|dont)\s+(edit|modify|change|write)\b",
            lower,
        )
    )

    has_outputs_path = bool(re.search(r"outputs/[^\s`\"']+", t, re.I))
    has_shared_name = bool(
        re.search(
            r"(\.html\b|slack-draft|jira-drafts|jira draft|confluence|\breadout\b|\bdeck\b)",
            lower,
        )
    )

    # Pure research / explicit no-writes → never block
    if has_read_only and not has_write:
        return False
    if has_write and (has_outputs_path or has_shared_name):
        return True
    return False


def prompt_has_design_header(task: str) -> bool:
    return DESIGN_HEADER_PHRASE in (task or "")


def prompt_has_number_gate(task: str) -> bool:
    t = task or ""
    return NUMBER_GATE_PHRASE in t or NUMBER_GATE_ALT in t


def summarize_mcp_write(tool_name: str, tool_input: Any) -> str:
    try:
        if isinstance(tool_input, str):
            data = json.loads(tool_input) if tool_input.strip() else {}
        elif isinstance(tool_input, dict):
            data = tool_input
        else:
            data = {"value": tool_input}
    except json.JSONDecodeError:
        data = {"raw": str(tool_input)[:500]}
    # Compact interesting keys
    keys = [
        "summary",
        "title",
        "issueKey",
        "issue_key",
        "cloudId",
        "projectKey",
        "project_key",
        "body",
        "comment",
        "content",
        "spaceId",
        "pageId",
        "channel",
        "channel_id",
        "text",
        "message",
        "name",
        "inputs",
    ]
    bits = [f"tool={tool_name}"]
    for k in keys:
        if k in data and data[k] not in (None, ""):
            val = data[k]
            s = json.dumps(val, ensure_ascii=False) if isinstance(val, (dict, list)) else str(val)
            if len(s) > 180:
                s = s[:177] + "..."
            bits.append(f"{k}={s}")
    if len(bits) == 1:
        bits.append(f"args={json.dumps(data, ensure_ascii=False)[:300]}")
    return "; ".join(bits)


def is_atlassian_write(tool_name: str) -> bool:
    return tool_name in ATLASSIAN_WRITE_TOOLS


def is_atlassian_read(tool_name: str) -> bool:
    if tool_name in ATLASSIAN_WRITE_TOOLS:
        return False
    if tool_name.startswith(ATLASSIAN_READ_PREFIXES):
        return True
    # executeRead exact
    return tool_name == "executeRead"


def is_slack_server(payload: dict[str, Any]) -> bool:
    name = (payload.get("mcp_server_name") or "").lower()
    url = (payload.get("url") or payload.get("mcp_server_url") or "").lower()
    cmd = (payload.get("command") or "").lower()
    return "slack" in name or "slack" in url or "slack" in cmd


def is_slack_write(tool_name: str) -> bool:
    lower = (tool_name or "").lower()
    if any(h in lower for h in SLACK_READ_HINTS):
        return False
    write_hints = (
        "send",
        "post",
        "create",
        "update",
        "delete",
        "upload",
        "write",
        "set",
        "add",
        "remove",
        "chat",
        "message",
        "publish",
        "reply",
    )
    return any(h in lower for h in write_hints)
