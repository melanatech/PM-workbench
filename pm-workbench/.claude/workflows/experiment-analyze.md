---
description: "Analyze experiment results against the pre-registered design"
argument-hint: "[results export path] [experiment name]"
---

Read the results at the given path against `outputs/experiments/[name]/` (the plan summary's decision for each result and its metrics, plus the setup sheet; older runs have a card + analysis template).

**The platform's results are the official stats.** For every metric the experimentation platform tracks (named in `reference/context/workflow-notes.md` § experiment-package when the workspace has one), read the effect, confidence interval, significance, sample ratio warning, and alpha from the platform's scorecard or its export, and cite that source and its as-of date. Do not recompute a number the platform returned; when your own arithmetic disagrees with it, report the gap and keep the platform's number.

Hand-computed stats are a fallback only, for a metric the platform did not return a result for (for example a lagging metric measured on a separate dashboard, or a scorecard that has not produced a report yet). Use the method the plan names for that metric; if `scripts/` has an analysis script for this experiment, run it; otherwise compute significance, effect size, and confidence interval yourself. Label each fallback number with its source and "hand-computed, needs verification before executive use", and keep it apart from the platform's numbers in the memo.

In parallel, dispatch the pre-registered design + raw results to the `results-integrity-reviewer` subagent — it never sees your narrative, only the original design and the numbers, so it can independently flag goalpost-moving or post-hoc segment-fishing without being anchored by whatever conclusion you've already drafted.

**Monitoring check.** Before the memo, note whether the design's health metrics, guardrails, exposure balance, novelty window, support volume, and replay sample were actually read. A missing one is a gap, not a pass.

Decision memo, strictly separated: (1) observed results, (2) interpretation, (3) recommendation per the PRE-REGISTERED decision rules, (4) the integrity reviewer's verdict — if FLAGGED, lead with that, not bury it.

Ship / kill / iterate call with reasoning → `outputs/experiments/[name]/results-memo.md`. Present the recommendation and wait for my explicit confirmation before changing either register. Until confirmed, write only the results memo: do not add a row to `registers/decisions.csv`, update `registers/initiatives.csv`, or propose a Jira update. After confirmation, write the decision to `registers/decisions.csv` (If a new decision overrides an active one, put the old id (or ids, `;`-separated) in the new row's `supersedes` column instead of describing the reversal in text; never edit the old row. Do this only when the source states the override explicitly; when it is ambiguous, ask in the output instead of guessing.) and update the matching initiative's stage and `related_decisions` link to that decision row. Map outcomes exactly: **ship → `launched`; kill → `killed`; iterate → `iterating`**. If this initiative has a PRD, flag explicitly whether the PRD's original hypothesis held — that's a direct input to `/report strategy-refresh`'s next run. Propose the matching Jira update as a draft. If a readout slide is wanted, draft its content from the memo using `reference/templates/experiment-readout-slide-template.md`.
