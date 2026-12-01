# Fan-out — typed routing after a capture

Read by `/capture meeting-closeout`, `/capture process-inbox`, `/discover discovery`,
`/discover competitive-scan`, `/sync ripple-check`, and `/sync context-reconcile`.
`context-reconcile` is the backfill. Forward captures still fan out in the same run.

**Source triage first.** Before tagging claims, classify each source with
`.claude/workflows/_source-triage.md` and append a `state/source-index.csv` row
(`scripts/source_index.py`). Triage decides promote / index / hold / ignore /
duplicate. Only **promote** outcomes go through the claim table below.

Registers are an index. Tag each extracted item with a type, then read and write
only the surfaces that type maps to. The map is `scripts/fanout_route.py`
(this table must match it):

```sh
python3 scripts/fanout_route.py --types decision,evidence
```

| Type | Surfaces | Write when |
|---|---|---|
| decision | 1, 3, 5 | A decision. 3 when an initiative is named (every INIT touched). 5 only if this week's priorities moved |
| commitment | 1 | A PM-scoped promise. When the PM **owns** the promise (owner `me` or the PM's own name), also run the mechanical twin to-do below — not a silent freeform todo add, and not surface 9 |
| risk | 1, 5 | A risk. 5 only if it is top-of-mind this week |
| evidence | 2, 3, 7 | A discovery signal about users/product. 7 when the source is research. Not for internal directions (use exploratory-thinking hold) |
| metric | 12 | A pre-calculated number with an as-of date. Never recompute |
| competitor | 3, 8 | Competitor behavior, including from a meeting or a research doc |
| term | 11 | A standing acronym or internal name (ARR, SLA, a team codename). Ordinary phrases stay in learning |
| durable-product-fact | 3, 6 | How the product works. Area file plus `learning/entities/` when a named entity is claimed |
| assumption | 4 | An assumption, open question, or unresolved conflict |
| follow-up | 9, 10 | Mine. 9 is a proposal, never a silent todo add. 10 only when this workflow is already drafting a ticket |
| analysis | 13 | A durable analysis under `outputs/` or `learning/` |
| external-grounding | 14 | `state/web-search/` per `_web-search.md` (not competitor dumps) |
| strategy-frame | 3, 4, 5, 6, 12, 15 | Company OKRs, planning Q&A, board/DOP decks. Dated frame in `learning/` (objectives, KRs, implications, inferences labeled); map `related_okr` on INIT rows they plausibly drive (mark hypothesis when the doc names no initiative); log dated metrics; name `/report strategy-refresh` as next consumer. **Surface 5 is proposal only (Tier 3)** — never write `current-priorities.md` directly. Do not skip as "business-level." |
| semantic-definition | 3, 4, 6, 13, 15 | Product/report term, metric, or enumerated value with an agreed meaning (not a glossary acronym). Update learning entities / definition artifacts; note conflicts in assumptions; index the analysis. Acronyms stay `term` → 11 |
| stakeholder-stance | 15 | Preference or position from a named stakeholder. Write the dated, sourced stance to `reference/context/people.md` via `_source-triage.md`; index the source |
| visual | 16 | An image that was vision-read or indexed (screenshot, PDF page, walkthrough step, design). One-line catalog row only — not evidence |

Surfaces: 1 registers (decisions, commitments, risks) · 2 `registers/evidence.csv` · 3 `registers/initiatives.csv` · 4 `reference/context/assumptions-and-open-questions.md` · 5 `reference/context/current-priorities.md` · 6 `learning/` · 7 `reference/user-research/` · 8 `state/competitive/` and `outputs/monthly/competitive-log.md` · 9 `outputs/todo-proposals/` · 10 `drafts/` · 11 `reference/context/glossary.md` · 12 `state/okr-history.csv` · 13 `state/analysis-index.csv` · 14 `state/web-search/` · 15 `state/source-index.csv` · 16 `state/image-catalog.csv`.

**Surface budget.** Do not add a fan-out surface unless a type has nowhere to go. Output staleness extends surface 13 (it is not a new surface). Entity links are written by `jira-reconcile`, not by this checklist. Surface 15 is the triage index; every classified source lands there via `_source-triage.md`. Surface 16 is the visual catalog (one line per image + related INIT-/EV- ids); no embeddings.

## Mechanical writes

No model reasoning for these. Call the script.

- **Metric** → one `state/okr-history.csv` row per series (displayed value, as-of, timeframe, filters, displayed delta). `scripts/log_metrics.py` is still a stub: append with Python's `csv` module and say the automated check did not run.
- **Analysis** → `python3 scripts/analysis_index.py append --root <live> --topic-key "…" --path <rel> --kind <kind> --as-of YYYY-MM-DD --one-line "…" --primary-sources "…" --initiative-ids "…" --source-workflow <name>`. Idempotent by path. After the deliverable itself is updated, `append --refresh` clears `stale_since`.
- **Staleness** → when a new fact shares an `initiative_ids` token or a `primary_sources` token with an indexed row: `python3 scripts/analysis_index.py mark-stale --root <live> --initiative-ids "…" --primary-sources "…" --since YYYY-MM-DD --reason "…" --except-path <the new output>`. Sets `stale_since` and `stale_reason`. Does not rewrite the PRD, brief, strategy, or roadmap. The earliest `stale_since` is kept.
- **Source triage** → `python3 scripts/source_index.py append --root <live> --path <rel> --source-role … --temporal-status … --origin … --outcome … --reason "…" --entities "…" --summary "…"`. Then `match` / `promote` / `find-duplicate` as `_source-triage.md` requires.
- **Visual** → `python3 scripts/image_catalog.py append --root <live> --path <image> --kind screenshot|pdf-page|walkthrough-step|design|diagram|other --one-line "…" --related-ids "INIT-…,EV-…" --parent-path <doc> [--vision-path <stem>.vision.md]`. Idempotent by path. Lookup: `match --entities` / `--related-ids` or `list`.
- **Commitment the PM owns** → after the COM- row exists: `python3 scripts/todo_register.py ensure-from-commitment --com COM-nnn --description "…" [--due YYYY-MM-DD] [--source …]`. Idempotent: creates a `origin=commitment` to-do with `links=COM-nnn`, or no-ops if an open to-do already links that COM. Prefer COM `owner=me` for PM-owned promises. **Do not** twin when someone else owns the promise (chase stays a follow-up / propose candidate).

## End block

List only surfaces written. No N/A list.

```
Surfaces updated: [paths / INIT-/EV-/DEC- ids]
Cross-initiative: [INIT-a, INIT-b — one line each on what was appended]
```

If a finding should change strategy or the weekly narrative and those docs are not rewritten on this capture: append one dated bullet under assumptions or the INIT notes, and name `/report strategy-refresh` or `/report weekly-update` as the next consumer.

**Cite only IDs that exist.** Write the row, then cite it. Otherwise write `proposed: COM row needed — <description>` with no ID.

## Rule 23 — chat answer is not the durable file

Digests, register rows, and learning notes are lossy on purpose (rule 15). An ad-hoc reply often re-reads a richer source and adds justification the digest never held. **Forbidden:** "it's all captured in `outputs/…`" / "same as the summary" after a richer chat answer, unless you claim-checked (every material claim in the reply appears in that file) or you wrote that content into the file this turn. When the reply surfaces material facts missing from digests, registers, or learning, say the gap and either append (Tier 1, dated source) or list what would be written. Topic overlap is not claim coverage.

## Rule 24 — user-injected context after freeform chat

**The scenario this rule exists for:** mid-chat, including outside `/capture` / `/quick-close`, the PM literally says to remember something ("remember this," "remember that," "don't forget," or they tell you to write it into pm-brain). The rule is at the top of `reference/context/pm-brain.md`. Write a short dated line, in their words, where it belongs: how the PM thinks (judgment, principles, bets, taste) in `reference/context/pm-brain.md`; a product fact or decision in `reference/context/settled-facts.md`; a process rule in `reference/context/workflow-notes.md`. Update every current-state register row that still states the old fact. One line: "Updated RISK-010, COM-010, TODO-022: …". Replace the stale wording. Record the previous wording and date in the existing note, or the supersession column CONNECTIONS.md already names; use a superseded status when the register has one. Do not delete rows or add a column. History registers append a new row that supersedes the old one; do not rewrite history. Later drafts cite the current wording only, and do not copy text marked superseded.

**Otherwise do not write to pm-brain.** A correction, a decision, a scope, a date, a taste note, a page rule, or something the agent said is not a remember-ask, even if the next session might re-ask it. Do not ask the PM whether to remember it. The answer stays in that work's artifact. "Yes, those four are bugs — file them" is sign-off on work (`outputs/todo-proposals/`, `drafts/`). Route that claim through the type table above (`follow-up`, `durable-product-fact`, DEC/COM/RISK). Session-start catch-up adds a brain line only when their own turn literally says to remember it. It does not reconstruct an answer or a decision into the brain.

About 750 words is a fine size. Word count is not a reason to condense. Condense when a line is a chat answer or a one-off decision, or when it duplicates a file that already holds it. Mark a superseded line `(replaced <date>)`.

A sentence the PM just said is a resolution (rule 8), not a conflict. Tier 3 stays for a date, scope, owner, or commitment the model would be inventing, and for anything sent or any customer contact. **Ambiguous:** ask one short question naming the candidate surface. **Conversational only:** stay silent on write-back. Source the write as `chat:[date]` or the thread topic plus any archive path named. That write is a register or learning surface. pm-brain is not that write unless the PM literally said to remember it. `/sync ripple-check` is the full cross-check; it is not required for one obvious fact. `/sync context-reconcile` reuses `scripts/chat_harvest.py` for facts that were said in chat and never written back. It does not add a pm-brain line unless their turn literally says to remember it. When the PM parks a question ("not yet", "just notes"), mark it `parked YYYY-MM-DD` in assumptions and do not re-ask unless a new source touches it.

## Anti-patterns

- Writing only DEC-/COM-/RISK-/EV- rows and calling the capture done
- Citing IDs that were never written
- Listing every surface as N/A
- Walking all 15 surfaces for an item whose type names two
- Rewriting a stale PRD, brief, strategy, or roadmap from the staleness flag (offer a refresh; do not auto-revise)
- Skimming a long source "because of context constraints" instead of dispatching the heavy-read agent and then applying this table
- Skipping a company OKR or strategy doc as "business-level"
- Logging internal directions as evidence rows
- Writing `current-priorities.md` from a strategy-frame without Tier 3 confirmation
- Writing to `pm-brain.md` when the PM did not literally say to remember it. Rule 24 has no other trigger
