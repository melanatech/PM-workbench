---
description: Your discovery workbench - ask what the evidence says, add new inputs, see what changed, or map the opportunity space
argument-hint: [a question, notes to add, "what's new", or "map opportunities"]
---

Execution mode: **fast** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Request: $ARGUMENTS

**Step 0 — preflight:** `python3 scripts/context_preflight.py --root <live> --topic "$ARGUMENTS"`. Reuse indexed discovery/evidence analyses before re-reading all sources blank-slate. Index new durable findings via `analysis_index.py append` (`kind=discovery`). Preflight also lists uploaded files and research from `state/research-catalog.csv`: read each hit's description and add the relevant ones to the source set. Before saying a topic has no evidence, run `python3 scripts/research_catalog.py search --root <live> --query "…"` with the question's own words (Workspace search rule, `_operator-rules.md`).

This is a continuous-discovery tool, not a one-shot report. Discovery is the ongoing work of deciding what to build, grounded in evidence — so this command has four modes, inferred from what I ask (or I can say which):

**Metrics, segments, and session replays.** When an analysis includes FullStory, name which the PM asked for. Metrics and segments are counts, rates, and cohorts; building one is that job. Session replay is watching the sessions. Watching them is not a cross-check of a metric, and it is not a reason to build a metric or a segment. If the PM asks for both, keep the results separate. "Don't only cross-check" means review the sessions.

**1. Answer a question from the whole evidence base.** "What do we know about export reliability?" / "Is there evidence managers want per-location views?" — search ALL of `registers/evidence.csv`, `reference/user-research/`, past interview notes, and support/discovery captures, not just recent files. If `reference/context/workflow-notes.md` (local) has a § discovery section, follow it: it names the workspace's question bank, data lanes, accepted tables, and which data-query workflow runs warehouse pulls. Mark each lane (warehouse, session replay, support text, blocked) before answering. Do not mark a lane blocked only because an earlier readout skipped it. When the PM supplies queries or tables from another agent, check every named table (existence and key columns) before marking a lane blocked, and record found or not found where the notes say. Still no OKR or invented metric. Source scout is `.claude/workflows/source-scout.md`. Answer with the evidence, each point sourced and dated, distinguishing direct customer evidence from stakeholder opinion, and volume from strength (three mentions of one theme from one account is not three independent signals). If the evidence is thin or one-sided, say so — that gap is itself a finding.

**2. Ingest new input.** Paste an interview transcript, a support thread, field notes, a survey export, or point at a file. I extract distinct items into `registers/evidence.csv` (exact wording preserved separately from interpretation), tag them, and flag any that confirm or contradict an existing belief. Include stakeholder-proposed enhancements as **inferred** rows (`confidence=low`); do not drop them. Per continuous-discovery practice, single-interview synthesis comes first ("what did this one person say"), kept distinct from cross-interview synthesis, so minority signals aren't averaged away. Inferred rows are not counted as customer evidence when answering mode 1.

**3. Surface what changed.** "What's new since last week?" — scan inputs newer than the last review and report the delta: new themes, themes gaining or losing evidence, and newly contradicted assumptions. This is one mode, not the whole command.

**4. Map the opportunity space.** "Map opportunities around the Monday review" — cluster evidence into an opportunity structure (the customer needs/pain points/desires under a target outcome), showing which are well-evidenced vs. thin, and where an opportunity has no solution in flight (or a solution has no opportunity behind it). Never invent opportunities the evidence doesn't support.

Across every mode: cross-check against `registers/initiatives.csv` and name when a finding touches something already being built. Name your sources and access paths. Recommend a next step only when the evidence warrants one — sometimes the honest output is "we don't know enough yet; here's the question to go answer."

**Offer a behavior study.** When the question is how people use the current feature or page ("what do customers do with X today"), and the evidence base has no usage counts for it, offer `.claude/workflows/behavior-study.md` (`/discover behavior-study`): verified event ids, counts through data-pull, a sample of recordings. Its findings come back here as `direct` evidence rows. Offer it; do not run it unasked.

**Fan-out after ingest or a material answer (required).** Read `.claude/workflows/_fan-out.md`. Mode 2 (ingest) and any mode that surfaces a contradicted assumption or cross-initiative theme must update assumptions/learning/priorities/competitive/INIT notes as they apply — not only `evidence.csv`. End with the Surfaces updated block.

## Synthesis checklist (modes 1, 3, and 4)

Modes **1 (answer), 3 (delta), and 4 (opportunity map)** must structure synthesis with the checklist below. Mode **2 (ingest)** stays single-interview first; after rows are written, note whether any new row strengthens an existing theme (link `proposed` until reviewed) — do not skip minority signals by averaging into a cross-interview blur.

**Channel mix named.** State which channel classes were in the read set this run, mapped to workbench paths:

| Channel class | Typical workbench sources |
|---|---|
| Proactive | Interviews, `reference/user-research/`, planned research notes |
| Reactive | Support/clips in `archive/` or inbox discovery, ticket exports |
| Passive | Behavior analytics (only if configured in CLAUDE.md) |
| Community | Slack/Teams/community paste or clips |
| Competitive | `outputs/monthly/competitive-log.md`, `state/competitive/` |

If a class was empty, say so (a gap) — do not invent coverage. Do not run sentiment/NLP scoring or invent dashboards.

**Theme cards.** For each theme in the answer, delta, or opportunity map:

- Name + one-line problem statement
- Supporting evidence IDs / paths with dates
- Evidence class mix (counts of `direct` vs `reported` vs `inferred` — **inferred never counted as customer proof**)
- Independent-account count (not message count)
- Strength vs volume callout (volume ≠ strength still applies)
- One representative verbatim when available (redact identifiers per rule 15)
- Edge case or minority signal kept separate (do not average away)
- INIT- touch if any

**Mode 3 (delta):** themes gaining / losing / newly contradicted, using the same card fields where possible.

**Mode 4 (opportunity map):** keep well-evidenced vs thin, and opportunity-without-solution / solution-without-opportunity; use theme cards as the cluster units. Never invent opportunities the evidence does not support.

## Relationship durability & known biases

- **Suggested links stay suggestions.** When I connect an observation to a theme,
  a feature, or another piece of evidence, that link is tagged `proposed` until
  you review it. Only `confirmed` links are treated as fact by other workflows.
  This prevents a guessed connection from silently hardening into the record.
- **Evidence decays.** A complaint from 8 months ago weighs less than the same
  complaint last week; I surface age and don't treat old evidence as current.
- **Volume ≠ strength.** Ten messages in one internal Slack thread is one loud
  channel, not ten signals. Internal discussion is weighted below direct customer
  evidence, and stakeholder retelling ("a customer told me…") is tagged as
  secondhand, distinct from the customer's own words.
- **Watch for:** duplicate observations, alias drift (same customer/feature under
  two names), missed evidence, segment bias, and conflicts between what people say
  and what behavior data shows — I flag these rather than smoothing them over.
