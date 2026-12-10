#!/usr/bin/env python3
"""Data pack for the workbench usage review: everything the review needs in one file, counted by script. Stdlib only.

The review (`.claude/workflows/workbench-health.md`, Usage review) reads this pack and writes the analysis. This
script never judges; it gathers and counts so the model does not estimate its own usage.

Sources, each labelled in the pack:
  - Claude Code session judgments in ~/.claude/usage-data/facets/ (written by /insights: goal, outcome, friction
    counts and detail, satisfaction, summary). Sessions without a facet are listed as not yet judged.
  - Claude Code transcripts for this workspace: the PM's own turns (headless runs excluded), so the review can quote
    corrections and read what each session was for.
  - Cursor agent transcripts for this workspace, when present: the PM's turns, same rule.
  - logs/run-log.csv and logs/scheduled-runs.csv: workflow runs, BLOCKED runs, failed scheduled jobs.
  - List-price cost by day and model from the transcripts (each API response counted once).
  - state/kit-changes.csv and the kit git log in the window: what changed, to line up against the friction.
  - The previous review in outputs/usage/ and its date, so the review can say what moved since.
  - The newest Codex session-insights report (~/.codex/usage-data/session-insights/<YYYY-MM>/report.json) when one
    exists: its summary, outcomes, friction and suggestions, plus a count of Codex sessions in this workspace.

  python3 scripts/usage_review_data.py --root ~/pm-live --since 2026-11-02 --out state/usage-review/2026-12-01-pack.md
"""
from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import glob
import json
import os
import re
import subprocess
from pathlib import Path

PRICES = {  # $/MTok: input, output, cache read, cache write; list prices
    "haiku-5": (0.10, 0.50, 0.01, 0.125), "haiku-4": (1.0, 5.0, 0.10, 1.25),
    "sonnet-5-5": (2.0, 10.0, 0.10, 2.5), "sonnet-5": (2.0, 10.0, 0.20, 2.5), "sonnet-4": (3.0, 15.0, 0.30, 3.75),
    "opus-5-5": (4.0, 20.0, 0.20, 5.0), "opus": (5.0, 25.0, 0.50, 6.25), "fable": (8.0, 40.0, 0.20, 10.0),
}
SKIP = ("<task-notification", "<command-", "<local-command", "Caveat:", "[Request interrupted", "Stop hook feedback",
        "# Session register", "<system-reminder", "[STANDING RULES", "Base directory for this skill", "Execution mode:",
        "Input:", "Read `.claude/workflows/_protocol.md`", "This session is being continued",
        "Judge this team-facing draft", "Does this new prompt continue one of these earlier sessions", "<ide_",
        "This is an unattended scheduled run", "Run the workbench command", "[WORKBENCH DISPATCH", "Shared-artifact gate",
        "<available_subagent_types>", "Draft review: before the PM sees", "<timestamp>",
        "GATE STILL FAILING", "Output gate failed", "LINK CHECK FAILED", "CONTEXT GROUNDING FAILED")


def price(model: str):
    m = (model or "").lower()
    for key, p in PRICES.items():
        if key in m:
            return p
    return None


def tier(model: str) -> str:
    m = (model or "").lower()
    return next((t for t in ("opus", "sonnet", "haiku", "fable") if t in m), "other")


def slug(root: Path) -> str:
    return str(root).strip(os.sep).replace(os.sep, "-")


def ts(value: str):
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
    except (ValueError, AttributeError):
        return None


def user_text(row: dict) -> str:
    content = (row.get("message") or {}).get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        if any(isinstance(c, dict) and c.get("type") == "tool_result" for c in content):
            return ""
        return " ".join(c.get("text", "") for c in content if isinstance(c, dict) and c.get("type") == "text")
    return ""


def claude_sessions(root: Path, home: Path, since: dt.datetime, until: dt.datetime | None = None):
    base = home / ".claude" / "projects" / ("-" + slug(root))
    for path in sorted(base.glob("*.jsonl")):
        turns, cost, by_model, started, ended, agents, headless = [], 0.0, collections.Counter(), None, None, 0, True
        seen = {}
        try:
            for line in open(path, encoding="utf-8", errors="replace"):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                when = ts(row.get("timestamp") or "")
                if until and when and when >= until:
                    continue
                if row.get("type") == "user" and not row.get("isSidechain") and not row.get("isMeta"):
                    if row.get("entrypoint") != "sdk-cli":
                        headless = False
                        text = user_text(row).strip()
                        if text and not text.startswith(SKIP):
                            turns.append((when, text))
                if row.get("type") == "assistant":
                    msg = row.get("message") or {}
                    for block in msg.get("content") or []:
                        if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name") in ("Agent", "Task"):
                            agents += 1
                    if msg.get("usage") and price(msg.get("model")):
                        seen[msg.get("id") or row.get("uuid")] = (msg["model"], msg["usage"])
                if when:
                    started = started or when
                    ended = when
        except OSError:
            continue
        sub = path.with_suffix("") / "subagents"
        for sp in sorted(sub.glob("agent-*.jsonl")) if sub.is_dir() else []:
            for line in open(sp, encoding="utf-8", errors="replace"):
                if '"usage"' not in line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                msg = row.get("message") or {}
                sw = ts(row.get("timestamp") or "")
                if until and sw and sw >= until:
                    continue
                if row.get("type") == "assistant" and msg.get("usage") and price(msg.get("model")):
                    seen["sub:" + str(msg.get("id") or row.get("uuid"))] = (msg["model"], msg["usage"])
        for model, u in seen.values():
            p = price(model)
            c = (u.get("input_tokens", 0) * p[0] + u.get("output_tokens", 0) * p[1] + u.get("cache_read_input_tokens", 0) * p[2]
                 + u.get("cache_creation_input_tokens", 0) * p[3]) / 1e6
            cost += c
            by_model[tier(model)] += c
        if not started or ended < since:
            continue
        yield {"id": path.stem, "started": started, "ended": ended, "turns": turns, "cost": cost, "by_model": by_model,
               "agents": agents, "headless": headless}


def cursor_sessions(root: Path, home: Path, since: dt.datetime):
    base = home / ".cursor" / "projects" / slug(root) / "agent-transcripts"
    files = sorted(glob.glob(str(base / "*.jsonl")) + glob.glob(str(base / "*" / "*.jsonl")))
    for path in files:
        if "/subagents/" in path:
            continue
        turns = []
        for line in open(path, encoding="utf-8", errors="replace"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("role") != "user":
                continue
            content = (row.get("message") or {}).get("content") or row.get("content")
            text = content if isinstance(content, str) else " ".join(
                c.get("text", "") for c in (content or []) if isinstance(c, dict))
            match = re.search(r"<user_query>(.*?)</user_query>", text, re.S)
            text = (match.group(1) if match else text).strip()
            if text and not text.startswith(SKIP) and not text.startswith(("Perform any necessary", "Briefly inform")):
                turns.append(text)
        if not turns:
            continue
        started = dt.datetime.fromtimestamp(os.stat(path).st_mtime)
        if started >= since:
            yield {"id": Path(path).stem, "started": started, "turns": turns}


def facets(home: Path) -> dict:
    out = {}
    for path in glob.glob(str(home / ".claude" / "usage-data" / "facets" / "*.json")):
        try:
            data = json.loads(Path(path).read_text())
            out[data.get("session_id") or Path(path).stem] = data
        except (OSError, ValueError):
            continue
    return out


def read_csv(path: Path) -> list[dict]:
    try:
        return list(csv.DictReader(open(path, encoding="utf-8", errors="replace")))
    except OSError:
        return []


def kit_log(kit: Path | None, since: dt.datetime) -> list[str]:
    if not kit or not (kit / ".git").exists() and not (kit.parent / ".git").exists():
        return []
    try:
        out = subprocess.run(["git", "-C", str(kit), "log", f"--since={since:%Y-%m-%d}", "--pretty=%ad %s", "--date=short"],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line for line in out.splitlines() if line.strip()]


def codex_section(root: Path, home: Path, since: dt.datetime) -> list[str]:
    """Codex runs its own monthly insights report; this brings its findings into the review and counts Codex sessions."""
    reports = sorted((home / ".codex" / "usage-data" / "session-insights").glob("*/report.json"))
    lines = ["## Codex", ""]
    sessions, typed = 0, 0
    for path in (home / ".codex" / "sessions").rglob("*.jsonl") if (home / ".codex" / "sessions").is_dir() else []:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                meta = (json.loads(fh.readline()).get("payload") or {})
                if not str(meta.get("cwd", "")).startswith(str(root)) or (meta.get("timestamp") or "")[:10] < f"{since:%Y-%m-%d}":
                    continue
                sessions += 1
                for line in fh:
                    row = json.loads(line)
                    pl = row.get("payload") or {}
                    if row.get("type") == "response_item" and pl.get("role") == "user":
                        text = " ".join(c.get("text", "") for c in pl.get("content") or [] if isinstance(c, dict)).strip()
                        if text and not text.startswith(SKIP + ("<environment_context", "<user_instructions", "# AGENTS", "<permissions")):
                            typed += 1
                            break
        except (OSError, ValueError):
            continue
    lines.append(f"- Codex sessions in this workspace: {sessions}; with a message you typed: {typed}. The rest are background "
                 "jobs (session register, scheduled runs) routed to Codex.")
    if not reports:
        lines += ["- No Codex session-insights report found under ~/.codex/usage-data/session-insights/.", ""]
        return lines
    rep = reports[-1]
    # Keep a copy in the workspace so the review can link it and the PM can open it from here.
    stamp = rep.parent.name
    for name, sub in (("report.html", "outputs/usage"), ("report.json", "state/usage-review")):
        src = rep.parent / name
        dst = root / sub / f"{stamp}-codex-insights{Path(name).suffix}"
        try:
            if src.exists() and (not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime):
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(src.read_bytes())
        except OSError:
            pass
    try:
        data = json.loads(rep.read_text())
    except (OSError, ValueError):
        return lines + [f"- Could not read {rep}.", ""]
    meta, summ, ins = data.get("metadata") or {}, data.get("summary") or {}, data.get("insights") or {}
    lines += [f"- Latest Codex insights report: {rep} (generated {str(meta.get('generatedAt', ''))[:10]}, "
              f"{meta.get('threadCount', 0)} threads, covers {((meta.get('dateRange') or {}).get('start'))} to "
              f"{((meta.get('dateRange') or {}).get('end'))}). It judges every Codex project, not only this workspace.",
              f"- {summ.get('totalUserMessages', 0)} of your messages, {summ.get('totalToolCalls', 0)} tool calls, "
              f"{summ.get('totalFailures', 0)} failures, {summ.get('totalActiveHours', 0)} active hours."]
    glance = ins.get("at_a_glance") or {}
    for key, label in (("whats_working", "Working"), ("whats_hindering", "Hindering"), ("quick_wins", "Quick wins")):
        if glance.get(key):
            lines.append(f"- {label}: {glance[key][:600]}")
    for cat in (ins.get("friction_analysis") or {}).get("categories") or []:
        lines.append(f"- Friction, {cat.get('category')}: {cat.get('description', '')[:300]}")
    for f in data.get("facets") or []:
        lines.append(f"- Thread \"{f.get('title', '')[:80]}\" ({f.get('cwd', '')}): {f.get('outcome')}; "
                     f"unfinished: {(f.get('unfinished_work') or 'none')[:200]}")
    sugg = ins.get("suggestions") or {}
    for item in (sugg.get("agents_md_additions") or []) + (sugg.get("usage_patterns") or []):
        lines.append(f"- Suggestion: {(item.get('addition') or item.get('title') or '')[:200]} "
                     f"({(item.get('why') or item.get('suggestion') or '')[:160]})")
    lines.append("")
    return lines


OTHER_TOOLS_MAX_LINES = 80


def other_tools_section(root: Path) -> list[str]:
    """Counts another tool wrote to state/usage-inputs/*.md (a monthly job, see reference/context/monthly-jobs.example.json).

    Those files cover every project on this machine; every other count in this pack is this workspace only. The
    section says so, so the review never adds or compares the two as if they were the same population. A file is
    shown as written, capped at OTHER_TOOLS_MAX_LINES lines; the review decides what to use.
    """
    folder = root / "state" / "usage-inputs"
    files = sorted(folder.glob("*.md")) if folder.is_dir() else []
    lines = ["## Other tools", ""]
    if not files:
        return lines + ["- None. state/usage-inputs/ has no files.", ""]
    lines += ["Counts below come from other tools' own logs and cover **all projects on this machine**, not only this "
              "workspace. Do not add them to the counts above or compare them as the same population. Where a file "
              "says a figure is year to date, do not call it monthly.", ""]
    for path in files:
        body = path.read_text(encoding="utf-8", errors="replace").splitlines()
        lines += [f"### {path.name}", ""] + body[:OTHER_TOOLS_MAX_LINES]
        if len(body) > OTHER_TOOLS_MAX_LINES:
            lines.append(f"- ({len(body) - OTHER_TOOLS_MAX_LINES} more lines not shown; open {path.relative_to(root).as_posix()})")
        lines.append("")
    return lines


def money(x: float) -> str:
    return f"${x:,.0f}" if x >= 10 else f"${x:,.2f}"


def build(root: Path, home: Path, since: dt.datetime, kit: Path | None, until: dt.datetime | None = None) -> str:
    now = until or dt.datetime.now()
    claude = list(claude_sessions(root, home, since, until))
    people = [s for s in claude if not s["headless"] and s["turns"]]
    jobs = [s for s in claude if s["headless"]]
    judged = facets(home)
    cursor = list(cursor_sessions(root, home, since))
    lines = [f"# Usage review data pack: {since:%Y-%m-%d} to {now:%Y-%m-%d}", "",
             "Counted by scripts/usage_review_data.py. Dollar figures are list-price estimates from token counts, "
             "not what the gateway billed. Each API response is counted once.", ""]

    total = sum(s["cost"] for s in claude)
    by_model = collections.Counter()
    for s in claude:
        by_model.update(s["by_model"])
    lines += ["## Volume and cost", "",
              f"- Claude Code chats you worked in: {len(people)}, with {sum(len(s['turns']) for s in people)} of your messages "
              f"and {sum(s['agents'] for s in people)} subagent dispatches.",
              f"- Scheduled and headless runs: {len(jobs)}.",
              f"- Cursor agent chats: {len(cursor)}, with {sum(len(s['turns']) for s in cursor)} of your messages.",
              f"- Estimated Claude Code spend: {money(total)} (" + ", ".join(f"{k} {money(v)}" for k, v in by_model.most_common()) + ").",
              f"- Chats you worked in cost {money(sum(s['cost'] for s in people))}; scheduled and headless runs cost "
              f"{money(sum(s['cost'] for s in jobs))}.", ""]

    days = collections.Counter()
    for s in claude:
        days[s["started"].strftime("%Y-%m-%d")] += s["cost"]
    top_days = days.most_common(5)
    lines += ["Most expensive days (by chat start date): " + ", ".join(f"{d} {money(c)}" for d, c in top_days), ""]

    lines += ["## Chats you worked in, most expensive first", "",
              "| Chat | Dates | Your messages | Subagents | Est. cost | Outcome (from /insights) | Friction (from /insights) |",
              "|---|---|---|---|---|---|---|"]
    for s in sorted(people, key=lambda x: -x["cost"])[:25]:
        f = judged.get(s["id"]) or {}
        fr = ", ".join(f"{k} {v}" for k, v in (f.get("friction_counts") or {}).items()) or ("none" if f else "not judged")
        lines.append(f"| {s['id'][:8]} | {s['started']:%m-%d}–{s['ended']:%m-%d} | {len(s['turns'])} | {s['agents']} | "
                     f"{money(s['cost'])} | {f.get('outcome', 'not judged')} | {fr} |")
    lines.append("")

    judged_here = [judged[s["id"]] for s in people if s["id"] in judged]
    lines += ["## Session judgments from /insights", "",
              f"{len(judged_here)} of {len(people)} chats have a judgment. Run `/insights` to judge the rest; it writes "
              "~/.claude/usage-data/facets/.", ""]
    totals = collections.Counter(); outcomes = collections.Counter(); sat = collections.Counter()
    for f in judged_here:
        totals.update(f.get("friction_counts") or {})
        outcomes[f.get("outcome")] += 1
        sat.update(f.get("user_satisfaction_counts") or {})
    if judged_here:
        lines += ["- Outcomes: " + ", ".join(f"{k} {v}" for k, v in outcomes.most_common()),
                  "- Friction: " + ", ".join(f"{k} {v}" for k, v in totals.most_common()),
                  "- Satisfaction signals: " + ", ".join(f"{k} {v}" for k, v in sat.most_common()), ""]
        for s in people:
            f = judged.get(s["id"])
            if f and (f.get("friction_detail") or "").strip():
                lines.append(f"- **{s['id'][:8]}** ({f.get('outcome')}): goal: {f.get('underlying_goal', '')[:220]} "
                             f"Friction: {f['friction_detail'][:500]}")
        lines.append("")

    lines += ["## Your messages that correct or redirect (for themes; internal only)", "",
              "Selected by a loose pattern, then read by the review. Quote short fragments only."]
    rx = re.compile(r"(\bno\b[,. ]|not what|why (did|would|are|is)|wrong|again|still|i (said|asked|told)|stop|didn'?t|"
                    r"doesn'?t|too (long|wordy|technical)|wasting|instead|you (forgot|missed|skipped)|->)", re.I)
    for s in sorted(people + cursor, key=lambda x: x["started"]):
        hits = [t for t in (t for _, t in s["turns"]) if rx.search(t)] if s in people else [t for t in s["turns"] if rx.search(t)]
        for t in hits[:6]:
            lines.append(f"- {s['started']:%m-%d} {'CC' if s in people else 'Cursor'} {s['id'][:8]}: {t[:300].replace(chr(10), ' ')}")
    lines.append("")

    runs = [r for r in read_csv(root / "logs" / "run-log.csv") if (r.get("timestamp") or "") >= since.isoformat()]
    blocked = [r for r in runs if "BLOCKED" in (r.get("note") or "") or (r.get("success") or "").lower() == "blocked"]
    sched = [r for r in read_csv(root / "logs" / "scheduled-runs.csv") if (r.get("date") or "") >= f"{since:%Y-%m-%d}"]
    failed = [r for r in sched if r.get("status") == "failed"]
    causes = collections.Counter(re.sub(r"\d", "#", (r.get("note") or "")[:90]) for r in blocked)
    lines += ["## Runs, blocked runs, failed jobs", "",
              f"- Run-log rows: {len(runs)}; BLOCKED: {len(blocked)}; scheduled runs: {len(sched)}; failed scheduled runs: {len(failed)}.",
              "- Most repeated BLOCKED causes:"] + [f"  - {n}x {c}" for c, n in causes.most_common(6)] + [""]

    changes = read_csv(root / "state" / "kit-changes.csv")
    recent = [c for c in changes if (c.get("date") or "") >= f"{since:%Y-%m-%d}"]
    lines += ["## Kit changes in the window", ""]
    lines += [f"- {c.get('date')} {c.get('change') or c.get('summary') or list(c.values())[1]}" for c in recent[:30]]
    lines += [f"- git {line}" for line in kit_log(kit, since)[:40]]
    if not recent and not kit_log(kit, since):
        lines.append("- None recorded. state/kit-changes.csv has no rows in the window and no kit git log was found.")
    lines.append("")

    lines += codex_section(root, home, since)
    lines += other_tools_section(root)

    previous = sorted((root / "outputs" / "usage").glob("*-review.md")) + sorted((root / "outputs" / "usage").glob("*-story.md"))
    lines += ["## Previous review", "",
              f"- {previous[-1].relative_to(root)}" if previous else "- None found in outputs/usage/.", ""]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.getcwd(), help="live workspace (default: the working directory)")
    ap.add_argument("--home", default=os.path.expanduser("~"))
    ap.add_argument("--since", help="YYYY-MM-DD (default: 30 days ago)")
    ap.add_argument("--until", help="YYYY-MM-DDTHH:MM cutoff, so a finished review's numbers stop moving")
    ap.add_argument("--kit", help="kit repo path for the git log (default: the scripts folder's real location)")
    ap.add_argument("--out", help="write the pack here instead of printing it")
    args = ap.parse_args(argv)
    root = Path(args.root).expanduser()
    since = dt.datetime.fromisoformat(args.since) if args.since else dt.datetime.now() - dt.timedelta(days=30)
    kit = Path(args.kit) if args.kit else Path(os.path.realpath(__file__)).parents[1]
    until = dt.datetime.fromisoformat(args.until) if args.until else None
    pack = build(root, Path(args.home), since, kit, until)
    if args.out:
        out = Path(args.out) if Path(args.out).is_absolute() else root / args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(pack, encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(pack)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
