---
description: Apply a roadmap change across every surface it lives on - Jira board, Slack update, tracking spreadsheet, leadership deck - handling multiple features in one pass
argument-hint: [what changed, plain language - can cover several features at once]
---

Execution mode: **standard** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Context dependencies: soft: product-areas | hard: none

Roadmap changes: $ARGUMENTS

**Step 0 — preflight:** `python3 scripts/context_preflight.py --root <live> --topic "roadmap $ARGUMENTS"`. Cite prior roadmap/strategy digests before rewriting product facts across surfaces.

The roadmap lives in more than one place, and a change that lands in only one of them is how versions drift. One input, every surface reconciled:

**Counts (any "N of M done", ticket count or progress number on a roadmap surface).** Before computing one, write the counting rule in the reply in one line, then compute every row with that same rule. The rule lives in `reference/context/roadmap-count-rule.md` in the live workspace; if that file is missing, ask for the rule once and do not infer it. Never count the tickets a page or cell lists: a Links cell that lists only open tickets gives an open-ticket count, not a total. Stop and report, without writing, when N is larger than the Done tickets the search returns, or M is smaller than the tickets the row lists.

1. **Parse per feature.** The input may cover several initiatives at once ("scorecards slips a sprint; export reliability enters Next"). Split into one change set per initiative, each cross-referenced against its `registers/initiatives.csv` row and linked decisions — never blur two features' changes together.
2. **Propose, per surface, per feature:**
   - Jira: the specific ticket/epic field changes (dates, status, rank)
   - The roadmap spreadsheet: the exact row edits, matching its existing columns
   - Slack `#product-updates` draft: a short human announcement of what moved and why (draft only)
   - The leadership deck: the replacement bullet(s) for the roadmap slide, matching the deck's existing phrasing style
3. **Present one grouped diff across all surfaces** for batched review; date/priority/scope changes still called out individually. On approval: apply what's applicable (Jira via the established path), hand over paste-ready text for the surfaces only you can touch (spreadsheet, deck), and verify applied changes by re-reading them.
4. Log the change to `registers/decisions.csv` if it reflects a decision (with source; If a new decision overrides an active one, put the old id (or ids, `;`-separated) in the new row's `supersedes` column instead of describing the reversal in text; never edit the old row. Do this only when the source states the override explicitly; when it is ambiguous, ask in the output instead of guessing.), and update each affected initiative's row.

**Grouping fields (default rule; to change it, edit here or say "change this rule to...").** Before saying an item is on the roadmap, or that a proposed create or update will show on the roadmap view, check that its tracker item sets the grouping fields the roadmap view uses, theme and team. An item missing either does not appear on a view that groups by them. The actual field names and option values live in `reference/context/workflow-notes.md` § roadmap-update. If that section is missing, ask for the field names once and do not infer them.

**Required input:** the change and its reason. If the reason is missing ("scorecards slips" — why?), ask — a roadmap change without a stated reason becomes an unanswerable question in three weeks.

**First run:** ask where the roadmap spreadsheet and deck live (links → `reference/links.csv`) and which Slack channel carries roadmap updates.


## Durable cross-surface change record

A roadmap change touches surfaces that can end up partially updated (Jira applied,
spreadsheet not). Before applying anything, write `reference/change-manifests/[date]-roadmap.md`
with one row per surface per feature and its state, and keep it updated as you go:

| surface | feature | intended change | state |
|---|---|---|---|
| Jira | ... | ... | applied ✓ / pending / FAILED |
| roadmap spreadsheet | ... | ... | drafted — needs your paste |
| Slack #product-updates | ... | ... | drafted — needs your send |
| leadership deck | ... | ... | drafted — needs your paste |

The transaction is only "complete" when every required surface reads `applied` or
you've explicitly accepted a `drafted` handoff. If any surface is `FAILED`, say so
loudly and do not report the roadmap as updated. This manifest is the single
durable record governing the whole cross-surface change.


When surfaces disagree, resolve by the **Roadmap surface authority** table in `SOURCE-POLICY.md` — Slack and slides never outrank Jira status or approved scope.
