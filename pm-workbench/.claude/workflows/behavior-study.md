---
description: Behavior study - how people use a feature today, from usage events and a sample of session recordings, before development or as the baseline for a ship readout
argument-hint: [the feature or the question, e.g. "how do customers use the date filter"]
---

Execution mode: **standard** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Behavior study for: $ARGUMENTS

**Step 0 — preflight:** `python3 scripts/context_preflight.py --root <live> --topic "behavior-study $ARGUMENTS"`. Reuse an earlier study of the same feature before starting a new one: check `outputs/analyses/`, `state/data-queries/` (a saved recipe for it) and `registers/evidence.csv`. If a recipe exists, rerun it instead of rewriting the queries.

**Purpose.** Say what people do, not why. A behavior study counts real usage events, reads a small sample of recordings for the pattern the counts suggest, and writes findings that decide something. It is the step to run before building (what does the current feature do for people) and the baseline for after shipping (the same queries, run again on the new period). Never write a cause.

## Steps (one pass; stop at each gate)

1. **Question and decision.** Write the question in one sentence and name the decision it informs (for example "which date control does the dashboard redesign use"). If no decision hangs on it, say so and ask before spending queries. GATE: I confirm the question.
2. **Verify every event id before counting.** For each event the study will count, find real rows for it in the warehouse (a count over a short recent window is enough) and record the event id exactly as logged, the table, the column that holds the payload, and what the payload carries. An id taken from a code search or an old doc is a guess until rows show up. If an id has no rows, or two ids look like one action, say so in the study's limits and ask before counting. Apply the workspace's table-check rule in its data-pull notes.
3. **Pull counts through data-pull.** Use the workspace's data-pull skill when it has one (`.claude-live/skills/data-pull/SKILL.md`, read-only runner `scripts/distillery_query.py`): plan, test, run, with its gates, files under `state/data-queries/DQ-###`. Exclude internal traffic. State the window (default: the last 4 complete weeks), the unit (session on a page, person, store), and the denominator of every rate. Without a data-pull skill, write the queries and a data-request for a person to run, and wait. Never compute from memory.
4. **Find recordings that show the pattern.** The counts point at a pattern (for example "people change the range three or more times in one visit"). Find sessions with that pattern through the warehouse copy of the session events, pick about eight across the pages that matter, from more than one day when the data allows, and review each with a session reader (the `session-context` agent where the workspace has the session-replay plugin; its transcripts, not screenshots). Counts and recordings stay separate: a recording is evidence for the pattern, never a cross-check of a number.
5. **Write the findings** to `outputs/analyses/<YYYY-MM-DD>-<slug>.md`, in this order: findings, recommendation, by-page tables, recording evidence, methodology, limits. Open with the data window, the traffic filter and the line "These findings describe behavior, not cause." Findings are numbered, plain sentences with the number and its denominator; a pattern seen only in recordings is called a strong lead, not a measured rate. Methodology names the tables, the event ids (with the payload field used), the unit, how presets or labels were inferred, and every known gap. Limits say what the data cannot show (for example demand for something that does not exist yet). Recording evidence is a table: recording, page, what it shows, link (links need access to the replay tool; say so).
6. **Save the queries as a repeatable recipe.** Keep the exact queries, the verified event ids, the window rule and the filters under `state/data-queries/` (one folder `behavior-<slug>/` with a `recipe.md`, plus a registry row in `state/data-queries/registry.csv` with `recipe=behavior-<slug>` when that registry exists). The after-ship rerun uses these files unchanged.

## Three ways in

- **On its own.** Asks like "how do customers use X" or "what do people do on this page today".
- **Before development.** `discovery` and `explore-brief` offer this study when the question is how people use the current feature. Findings go to `registers/evidence.csv` (one row per finding, `evidence_type=direct` for observed usage, `source_app` the warehouse table, the sample size and window in `exact_observation`, the interpretation kept in `interpreted_problem`).
- **After shipping.** `launch-package` records any behavior study on the feature as the baseline (path and recipe name in the launch folder and the initiative row notes). At the `check_back` date `ship-signal` reruns the same recipe for the after period, so before and after use identical queries and the readout compares like with like. Example: a study of how people use a date range today is the baseline for the shared date control in a dashboard redesign.

## Hard rules

- Every number in the findings traces to a saved query result (`state/data-queries/...`); run `python3 scripts/check_number_consistency.py` on the findings before calling them ready.
- No causal wording. "People who did X also did Y" is a finding; "X made them do Y" is not.
- Aggregates only. No store-level or person-level rows in a saved result or in the findings.
- One question per study. A second question is a second study that reuses the verified event ids.

## RESULT

Name the question, the decision, the window, the findings file, the recipe path and the DQ ids, which event ids were verified and which were not, and the next step (offer `explore-brief` or `prd-package` when the findings change what to build; offer `ship-signal` as the after-ship rerun when the feature is about to change).
