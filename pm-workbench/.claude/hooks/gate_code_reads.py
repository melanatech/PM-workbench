#!/usr/bin/env python3
"""PreToolUse (Bash|Read|Grep|Glob): code reads go through the code index first, and the main chat never grep-loops.

The usage review kept finding the same failure: the PM said to read company code through the code-index MCP,
and the chat still ran dozens of grep, cat and gh api calls through Bash. The older repos guard watched only
Read, Grep and Glob, so Bash walked around it. This one watches all four.

Policy lives in the live workspace, reference/context/code-access.json. With no policy file the hook does nothing:

  {"mcp_prefix": "mcp__<server>__", "budget": 6,
   "repos": {"<dir under repos/>": {"mcp_repo_id": "<owner/name or null>", "index_as_of": "YYYY-MM-DD",
                                    "max_index_age_days": 30, "slug": "<owner/name>", "paths": ["<other path>"]}}}

For a call that reads one of those repos' code:
  * the repo has a fresh index entry: blocked, with the MCP tool to use instead;
  * otherwise it counts toward `budget` reads in the PM's current turn, and the next Bash, Grep or Glob read is
    blocked and sent to the code-repo-explorer subagent, which reads in its own context and returns findings.
    A single Read of a named file stays allowed.
Subagents are never gated. Every decision goes to state/hooks/hook-log.jsonl. An internal error fails open.
"""
import json
import os
import re
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.dirname(__file__))
from _common import block, payload, root  # noqa: E402

POLICY = os.path.join("reference", "context", "code-access.json")
LOG = os.path.join("state", "hooks", "hook-log.jsonl")
DEFAULT_BUDGET = 6
READ_VERBS = {"grep", "egrep", "fgrep", "rg", "ag", "cat", "sed", "awk", "head", "tail", "find", "ls", "wc",
              "less", "more", "xargs", "tree", "jq", "nl"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1[^\n]*\n.*?\n[ \t]*\2[ \t]*(?:\n|$)", re.S)
CHAIN = re.compile(r"\|\||&&|;|\n")
GH_CODE = re.compile(r"\bgh\s+api\b[^|;&]*?\brepos/([\w.-]+)/([\w.-]+)/(?:contents|git/trees|git/blobs)\b")


def load_policy(base):
    try:
        with open(os.path.join(base, POLICY), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("repos"), dict) else None


def _repo_in(text, repos):
    for key, cfg in repos.items():
        pats = [r"repos/%s(?![\w-])" % re.escape(key)] + [re.escape(p) for p in (cfg or {}).get("paths", [])]
        if any(re.search(p, text) for p in pats):
            return key
    return None


def _bash_reads(cmd, repos):
    """The repo a shell command reads files of, or None.

    Only a read verb that starts a pipeline stage counts, and only when it names the repo itself or follows a
    `cd` into it. A test run piped to `tail`, a heredoc whose body mentions `cat`, and `git log | head` are not
    code reads: the verb after a pipe reads that stage's output, not the repo's files."""
    cmd = HEREDOC.sub("\n", cmd)
    in_repo = None
    for chain in CHAIN.split(cmd):
        for i, stage in enumerate(chain.split("|")):
            words = stage.split()
            while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
                words = words[1:]
            if not words:
                continue
            name = os.path.basename(words[0])
            named = _repo_in(stage, repos)
            if name == "cd":
                in_repo = named
                continue
            if name in READ_VERBS:
                hit = named or (in_repo if i == 0 else None)
                if hit:
                    return hit
    return None


def code_read(tool, ti, repos):
    """The repo key this call reads the code of, or None."""
    if tool in ("Bash", "Shell"):
        cmd = str(ti.get("command") or "")
        m = GH_CODE.search(HEREDOC.sub("\n", cmd))
        if m:
            for key, cfg in repos.items():
                if m.group(2) == key or "%s/%s" % (m.group(1), m.group(2)) == (cfg or {}).get("slug"):
                    return key
            return m.group(2)
        return _bash_reads(cmd, repos)
    if tool in ("Read", "Grep", "Glob"):
        return _repo_in(" ".join(str(ti.get(k) or "") for k in ("file_path", "path", "target_directory")), repos)
    return None


def index_age_days(cfg, today):
    try:
        return (today - date.fromisoformat(str(cfg.get("index_as_of")))).days
    except (TypeError, ValueError):
        return None


def decide(key, tool, count, policy, today=None):
    """("allow" | "mcp" | "budget", message)."""
    today = today or date.today()
    cfg = (policy.get("repos") or {}).get(key) or {}
    prefix = policy.get("mcp_prefix") or ""
    rid = cfg.get("mcp_repo_id")
    stale = ""
    if rid and prefix:
        age = index_age_days(cfg, today)
        if age is not None and age <= cfg.get("max_index_age_days", 30):
            return "mcp", (
                "CODE GATE: %s is in the code index (as of %s). Read it through the index, not local files or gh api: "
                "%squery_graph to find where something lives, %sfind_usages and %sget_neighbors for callers and "
                "neighbors, %sfetch_file(repo_id=\"%s\", source_file=..., line_start=..., line_end=...) to read it. "
                "One query_graph and the fetch_file calls it points to replace a grep loop. If the index is down, "
                "say so and ask; do not fall back silently."
                % (key, cfg.get("index_as_of"), prefix, prefix, prefix, prefix, rid))
        stale = (" The index entry for %s is %s, so it cannot be trusted for current code."
                 % (key, "%d days old" % age if age is not None else "undated"))
    budget = int(policy.get("budget") or DEFAULT_BUDGET)
    if count >= budget and tool != "Read":
        return "budget", (
            "CODE GATE: %d code-read calls already this turn. Stop reading in the main chat. Dispatch the "
            "code-repo-explorer subagent with the exact question and the files already known: it reads the clone in "
            "its own context and returns findings only. A single Read of one named file is still allowed.%s "
            "If no usable local clone exists for %s, tell the PM and propose a re-index or a shallow clone; do not "
            "page through gh api." % (count, stale, key))
    return "allow", ""


def turn_count(path, repos):
    n = 0
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("isSidechain"):
                    continue
                role = ev.get("type") or ev.get("role")
                content = (ev.get("message") or {}).get("content")
                if role == "user":
                    is_result = isinstance(content, list) and any(
                        isinstance(c, dict) and c.get("type") == "tool_result" for c in content)
                    typed = isinstance(content, str) or (isinstance(content, list) and any(
                        isinstance(c, dict) and c.get("type") == "text" for c in content))
                    if typed and not is_result:
                        joined = content if isinstance(content, str) else " ".join(
                            c.get("text") or "" for c in content if isinstance(c, dict) and c.get("type") == "text"
                        )
                        if "<available_subagent_types>" not in joined or "<user_query>" in joined:
                            n = 0
                elif role == "assistant" and isinstance(content, list):
                    for c in content:
                        if isinstance(c, dict) and c.get("type") == "tool_use" and \
                                code_read(c.get("name", ""), c.get("input") or {}, repos):
                            n += 1
    except OSError:
        pass
    return n


def log(base, **row):
    try:
        os.makedirs(os.path.join(base, "state", "hooks"), exist_ok=True)
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "hook": "gate_code_reads", **row}
        with open(os.path.join(base, LOG), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass


def main():
    data = payload()
    tp = data.get("transcript_path") or ""
    parent_conv = data.get("parent_conversation_id") or ""
    conv = data.get("conversation_id") or ""
    if (
        data.get("agent_id")
        or data.get("agent_type")
        or data.get("subagent_id")
        or data.get("parent_agent_id")
        or data.get("subagent_type")
        or (parent_conv and parent_conv != conv)
        or "/subagents/" in tp
    ):
        return
    base = root()
    policy = load_policy(base)
    if not policy:
        return
    tool = data.get("tool_name") or ""
    key = code_read(tool, data.get("tool_input") or {}, policy["repos"])
    if key is None:
        return
    count = turn_count(tp, policy["repos"]) if tp else 0
    kind, msg = decide(key, tool, count, policy)
    log(base, tool=tool, repo=key, decision=kind, count=count)
    if kind != "allow":
        block(msg)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # fail open
        sys.stderr.write("[workbench hook] gate_code_reads skipped: %s\n" % exc)
    sys.exit(0)
