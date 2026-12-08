#!/usr/bin/env python3
"""Stop hook: after every reply, show what that turn cost, by model, including its subagents.

Reads the chat's transcript and the subagent transcripts beside it, keeps the last record of each API
response (a response is logged on several lines), prices tokens at list price, and prints one line the PM
sees right away so a runaway turn is caught in the turn, not on the bill. Estimate only: the gateway's real
billing can differ. Never blocks, never raises.
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

# $ per million tokens: input, output, cache read, cache write (write = 1.25x input where not published)
PRICES = {"opus": (4.0, 20.0, 0.20, 5.0), "sonnet": (2.0, 10.0, 0.10, 2.5), "haiku": (0.10, 0.50, 0.01, 0.125)}
BIG = 120 * 1024 * 1024


def tier(model):
    m = (model or "").lower()
    for t in PRICES:
        if t in m:
            return t
    if "luna" in m:
        return "haiku"
    if "astra" in m:
        return "opus"
    if any(k in m for k in ("terra", "sol", "argon", "carbon", "codex", "wonder")):
        return "sonnet"
    return ""


def usage_cost(model, usage):
    p = PRICES[model]
    return (usage.get("input_tokens", 0) * p[0] + usage.get("output_tokens", 0) * p[1]
            + usage.get("cache_read_input_tokens", 0) * p[2] + usage.get("cache_creation_input_tokens", 0) * p[3]) / 1e6


def scan(path, since=None):
    """({tier: dollars}, api calls, Agent calls) for responses stamped at or after `since`."""
    seen, agents = {}, 0
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"usage"' not in line and '"Agent"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") != "assistant":
                    continue
                stamp = row.get("timestamp") or ""
                if since and stamp < since:
                    continue
                msg = row.get("message") or {}
                for block in msg.get("content") or []:
                    if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in ("Agent", "Task"):
                        agents += 1
                usage, model = msg.get("usage"), tier(msg.get("model"))
                if usage and model:
                    seen[msg.get("id") or row.get("uuid")] = (model, usage_cost(model, usage))
    except OSError:
        pass
    out = {}
    for model, cost in seen.values():
        out[model] = out.get(model, 0.0) + cost
    return out, len(seen), agents


def last_prompt_time(path):
    stamp = ""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"type":"user"' not in line.replace(" ", ""):
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                content = (row.get("message") or {}).get("content")
                if isinstance(content, list):
                    if not any(isinstance(b, dict) and b.get("type") == "text" for b in content):
                        continue  # a tool result, not something the PM typed
                if row.get("isSidechain"):
                    continue
                stamp = row.get("timestamp") or stamp
    except OSError:
        pass
    return stamp


def merge(total, part):
    for model, cost in part.items():
        total[model] = total.get(model, 0.0) + cost


def money(x):
    return f"${x:,.2f}"


def main():
    try:
        data = json.load(sys.stdin)
    except ValueError:
        sys.exit(0)
    try:
        transcript = data.get("transcript_path") or ""
        if not transcript or not os.path.isfile(transcript):
            sys.exit(0)
        since = last_prompt_time(transcript)
        subs = sorted(Path(transcript[:-6] + "/subagents").glob("agent-*.jsonl")) if transcript.endswith(".jsonl") else []
        turn, calls, agent_calls = scan(transcript, since)
        sub_calls = 0
        for path in subs:
            part, n, _ = scan(str(path), since)
            merge(turn, part)
            sub_calls += n
        if not calls and (data.get("input_tokens") or data.get("output_tokens") or data.get("cache_read_tokens")):
            m = tier(data.get("model") or "sonnet") or "sonnet"
            turn[m] = usage_cost(
                m,
                {
                    "input_tokens": int(data.get("input_tokens") or 0),
                    "output_tokens": int(data.get("output_tokens") or 0),
                    "cache_read_input_tokens": int(data.get("cache_read_tokens") or 0),
                    "cache_creation_input_tokens": int(data.get("cache_write_tokens") or 0),
                },
            )
            calls = max(int(data.get("loop_count") or 1), 1)
        session, small = {}, os.path.getsize(transcript) < BIG
        if small:
            merge(session, scan(transcript)[0])
            for path in subs:
                if path.stat().st_size < BIG:
                    merge(session, scan(str(path))[0])
            if not session and turn:
                merge(session, turn)
        if not calls:
            sys.exit(0)
        total = sum(turn.values())
        split = " · ".join(f"{m} {money(c)}" for m, c in sorted(turn.items(), key=lambda kv: -kv[1]) if c >= 0.005)
        parts = [f"This turn ≈ {money(total)}" + (f" ({split})" if split else ""),
                 f"{calls} model calls" + (f", {sub_calls} in {agent_calls} subagent run(s)" if sub_calls else "")]
        if small:
            parts.append(f"session ≈ {money(sum(session.values()))}")
        line = " · ".join(parts) + " (list-price estimate)"
        if turn.get("opus", 0) >= 1.0 and turn.get("opus", 0) >= total * 0.5:
            line += " ⚠ Opus is over half of this turn"
        try:
            roots = data.get("workspace_roots")
            fallback_cwd = roots[0] if isinstance(roots, list) and roots else "."
            base = Path(os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or fallback_cwd)
            folder = base / "state" / "hooks"
            folder.mkdir(parents=True, exist_ok=True)
            row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "session": data.get("session_id") or data.get("conversation_id"),
                   "turn_usd": round(total, 4), "by_model": {m: round(c, 4) for m, c in turn.items()}, "calls": calls,
                   "subagent_calls": sub_calls}
            with (folder / "turn-cost.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        except OSError:
            pass
        print(json.dumps({"systemMessage": line}))
    except Exception as exc:
        sys.stderr.write(f"[workbench hook] turn_cost skipped: {exc}\n")
    sys.exit(0)


if __name__ == "__main__":
    main()
