---
description: Draft the weekly leadership update from maintained state, not memory; on a recurring-format week (named in workflow-notes) also draft that update
---

Execution mode: **fast** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Context dependencies: soft: current-priorities, audiences, writing-style | hard: none

## Gather plan

Sequence Step 0 first (preflight, then the live Jira refresh), because the draft is interpreted against that reconciliation. After Step 0, batch the independent local reads in one turn. If this session already read a file, pass the distilled brief onward instead of re-reading the raw file. Re-reading the same file for a different task is fine; prompt caching makes that cheap. No session cache.

First (sequential):

- `python3 scripts/context_preflight.py --root <live> --topic "weekly update"`
- current Jira status via the bookmarked view or Atlassian MCP (name the access path)

Then batch:

- `registers/initiatives.csv`
- `reference/context/current-priorities.md`
- latest `outputs/weekly/*-jira-reconcile.md`
- `registers/commitments.csv`
- the active decisions (`python3 scripts/register_view.py active decisions`; superseded rows are hidden) and `registers/risks.csv`
- latest `outputs/weekly/*-discovery.md`
- latest `/report okr-refresh` output and `state/okr-history.csv` (displayed values only)
- last week's update in `outputs/weekly/`
- `reference/links.csv` rows L-021, L-022, L-023, then those Confluence pages via the Atlassian MCP

**Step 0 — preflight + reconcile** (per CLAUDE.md rules 2, 3, 26): `python3 scripts/context_preflight.py --root <live> --topic "weekly update"` (reuse prior weekly/strategy digests that still apply). Then refresh current Jira status via the bookmarked view; check whether local decisions/commitments are older than what Jira/Confluence now shows; list conflicts and material gaps. For a missing fact that could change an outcome, trend, priority, or leadership ask, ask a focused, batched question and wait before drafting (for example: "I have current Jira, decisions, and risks; I'm missing this week's OKR values and Tuesday's leadership notes. Please provide them, or explicitly confirm that you want a provisional update with those sections incomplete."). Do not generate the update in the same turn as that question. Only proceed with a partial draft if I explicitly choose it; mark the whole update **PROVISIONAL** and put `[NEEDS INPUT: ...]` at every affected claim or section. Keep assumptions separate from sourced facts and never infer missing metrics or outcomes.

Then read maintained state — this update is generated, not recalled:
- `registers/initiatives.csv` — what's in flight and at what stage, for the "what's moving" framing
- `reference/context/current-priorities.md` — frame the update against my stated priorities, and flag if the week's actual activity diverged from them (that divergence is itself worth a line to leadership)
- Latest `outputs/weekly/*-jira-reconcile.md` (what moved, what's stale)
- `registers/commitments.csv` — due, completed, or missed since last update
- the active decisions (`python3 scripts/register_view.py active decisions`; superseded rows are hidden) and `registers/risks.csv` — new or changed entries (a decision changed this week is a new row whose `supersedes` names the old one; report the new wording only)
- Latest `outputs/weekly/*-discovery.md`
- Latest OKR narrative from `/report okr-refresh` outputs
- Last week's update in `outputs/weekly/` (style + continuity reference)
- Status trackers on the wiki (the `reference/links.csv` rows listed in `reference/context/workflow-notes.md` § weekly-update): read them via the Atlassian MCP for the latest notes, and say which version you read. They feed the update; they are not authoritative. Jira wins on dates and status, and any disagreement is reported as a conflict.

Structure — leading with change, never repeating background (shape: `reference/templates/leadership-update-template.md`):
1. **What changed since last update**
2. Outcomes achieved, with evidence (metric or link)
3. Decisions made
4. Upcoming commitments
5. Risks and mitigation
6. **Specific leadership asks**

Then two checks against last week's update: strip any repeated background, and **flag any commitment mentioned last week that this draft doesn't address** — silently dropped promises are exactly what this system exists to prevent.

Produce an email version and a wiki-format version. Save to `outputs/weekly/[date]-leadership-update.md`. Run `python3 scripts/report_shape_check.py outputs/weekly/[date]-leadership-update.md` (it finds last week's update itself, or pass `--previous`). It flags a section or count that fell more than 25% from last week: a consistent but thinner update. Say in one line what it flagged and whether the drop is real (less happened) or dropped content. Run the voice check (`_protocol.md` § Voice check) on that file before the PM sees it. If browser drafting is available and I approve interactively, pre-fill the email draft or wiki page — and stop before send/publish.

**Recurring-format weeks.** If `reference/context/workflow-notes.md` § weekly-update names a recurring status format (for example a biweekly KR update), follow it: its cadence, template, output path, and live page live there. A starter template with five sections (OKR status, plan and progress, problems, support for other goals, team health) is `reference/templates/status-update-template.md`; to change the format, edit that file or say "change the status update format to...". Keep every section of that template, in order; when the PM asks for shorter, cut words inside sections, never a section. Draft it alongside the leadership update, not instead of it, with the same Step 0 reconciliation, and say at the top whether this is one of those weeks. Build it from maintained state only: KR values from `state/okr-history.csv` with the as-of date (CLAUDE.md rule 5), never recomputed; work and dates from `registers/initiatives.csv` and the latest Jira reconcile (Jira wins); problems from `registers/risks.csv` and `registers/commitments.csv`. Sections no register holds (team health, support for other teams) keep their heading and whatever a source gives; for each missing fact, put a ready-to-paste companion-agent prompt in the reply (`_operator-rules.md` § Companion agents), not a `[NEEDS INPUT]` in the file. Use `[NEEDS INPUT]` only for a fact no source and no companion agent could supply. Status colors are "proposed" with the evidence; the PM confirms them. Read the live page the notes name; do not ask the PM to export it. This workflow still stops at the saved draft: do not publish, post, or pre-fill the wiki or chat.

**If living context is blank** (`current-priorities.md`): note it rather than silently generating unframed output — a one-line "no stated priorities this week" is honest; fabricated framing is not.

**Optional red team.** Not the default, and not run in Fast. When the PM asks for one pass, dispatch `strategy-red-team-reviewer` once on the draft plus the sources it cites. Put findings in an Anticipated objections section. Do not silently rewrite the draft.

**Publish.** Defaults: `audience: internal`, `formats: [md, slack]`. Follow Audience and formats and Publish in `.claude/workflows/_protocol.md`. The file in `outputs/weekly/` stays the internal source. `python3 scripts/publish.py` writes neutralized copies under `outputs/external/`. This workflow is Fast, so skip the Publish-step `external-readiness-reviewer`; the draft review in `_protocol.md` § Voice check still applies. The Slack file is a local mrkdwn draft. Sending it is Tier 3 and waits for an explicit yes. Do not call a chat send API from this step.
