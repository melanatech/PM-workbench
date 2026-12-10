---
description: Advance one stage of the Ship→Signal release measurement loop (notes → metrics → data request → readout → report)
---

Execution mode: **fast** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Ship→Signal for: $ARGUMENTS

**Step 0 — preflight:** `python3 scripts/context_preflight.py --root <live> --topic "ship-signal $ARGUMENTS"`. Reuse prior release notes / instrumentation analyses before inventing measurement plans.

**Purpose.** Typed post-ship measurement loop. One stage per pass. Never invent warehouse queries. Plan the queries, test them, run them through the workspace's data-pull skill when it has one (otherwise emit a data-request and HALT for a person to fulfil it), then read the saved results. Verdicts are pre-registered and non-causal for pre/post.

**Artifact root (live):** `outputs/releases/<release-id>/`. Create the folder when starting a release. Templates: `reference/templates/ship-signal/`. Methodology: `reference/methodology/experimentation/`.

**How a release gets here.** The release id is `<initiative id in lower case>-<ship date>` (for example `init-001-2026-11-16`); one release is one initiative with one primary ticket. Three starts, all plain text:
- **Detected.** `scripts/ship_detect.py` runs daily (`scripts/run_scheduled.py ship-detect`), reads Jira and GitHub only, and the session-start notice names a likely ship (a Done ticket or epic, a linked PR merged to the default branch, and the repo's deploy signal). Say "confirm ship INIT-nnn": run `python3 scripts/ship_detect.py confirm INIT-nnn`, which sets `stage=launched`, writes `ship_date` and a `check_back` date (ship date plus 4 weeks) in `registers/initiatives.csv`, then start this workflow's first stage. "Dismiss ship INIT-nnn" runs `... dismiss INIT-nnn`. Nothing is written to Jira.
- **Check-back.** `launch-package` writes `check_back` into the launch folder and the initiative row. The `ship-signal-due` scheduled job starts the first stage on that date and stops at the first gate; the notice says so.
- **Asked.** "Run ship-signal for INIT-nnn."

**Ship date.** Use `ship_date` from the initiative row. A feature behind a flag can be deployed for weeks while off, so the detector's date is "code live, ramp date unknown" until someone says it ramped. A plain sentence such as "INIT-nnn is at 100% today", in chat or in meeting notes, is logged with `python3 scripts/ship_detect.py ramp INIT-nnn --percent 100 [--date YYYY-MM-DD]` (entries go to `ramp_log`; the 100% date becomes `ship_date`). Never take a ramp date from anywhere but a source or a sentence from the user.

**First question, before stage 1:** "Was there randomized allocation, or an experiment id from the experimentation tool?" Look it up first (§ Look up before you ask) and ask the PM only if no source answers. If yes, this is an experiment, not a before/after: route to `experiment-package` before launch and `experiment-analyze` after, and read the official scorecard; do not recompute it here. If no (a ramp, an unconditional rollout, no control group), continue below.

## Look up before you ask

Before the first stage writes `[NEEDS INPUT]` on any field, look for the answer in the sources that can hold it. Do this once, at the start of the first stage, and write what you found with its source. Ask the PM only for a fact none of these sources contain, and say in the draft which sources you checked.

| Field | Where to look first |
|---|---|
| Primary ticket or epic | The initiative's rows in `state/entity-links.csv`; the Jira epic or parent of each shipped ticket (the Jira tool, read-only); the epic that holds the most shipped tickets. An epic is a valid primary ticket because shipped work is grouped under epics. If more than one fits, list them with one line of evidence each and recommend one; the PM decides, and the field stays open until she does. |
| Rollout type (flag, ramp, unconditional) | Ticket and epic text, PR titles and bodies, the Confluence PRD or launch page linked from the initiative row, and the feature-flag reads in the product code (a flag named in the landing or route code). |
| Ramp start and the date it reached 100% | `ramp_log` on the initiative row first. Then the PR merge or deploy dates, the Jira comments and status changes, and the launch page. A source date can propose a date. Only the PM or a source that states the percentage sets the 100% date, and it is logged with `scripts/ship_detect.py ramp`. |
| Randomized allocation or experiment id (the first question) | Ticket text for words like holdout, control, treatment, bucketing or assignment; an experiment ticket under the same epic; the exposure event in the code. Report what the sources say and quote the ticket. Whether the readout is an experiment or a before/after is the PM's call. |
| Access path (route or menu) | The product code: route tables, navigation and menu labels, and the message catalog for the labels a merchant sees (the repos listed in `reference/context/ship-sources.json`, or the product repo under `repos/`). Cite the file and line, name the merchant-facing entry, and list any others with the reason you chose one. |

Sources to check, in this order: the registers and `state/` files, Jira (the shipped tickets, their parents, comments), Confluence (the PRD, launch and rollout pages linked from the initiative row), the merged PRs, and the product code. Use the Jira and Confluence tools when the workspace has them. If a source cannot be read here, say so in the draft and give the PM a paste-ready prompt for the tool that can read it (`_operator-rules.md` § Companion agents).

`[NEEDS INPUT]` is only for a fact none of these sources contain, or for a choice that is the PM's. Each one names the sources checked. Never fill a field with a guess to avoid the marker. Everything the PM has already answered (in this chat or in the registers) is carried forward and not asked again.

## State table (match top to bottom; first match wins)

| Observed state | Next action |
|---|---|
| no release dir / empty | Ask for release-id (or use $ARGUMENTS); create dir; run **Look up before you ask**; draft `shipped-changes.md` from the initiative row (`ship_date`, `ramp_log`), the Jira ticket, the merged PRs, git notes / pasted changelog / inbox, and any behavior study on the feature (baseline) — GATE: human confirms notes before metrics |
| `shipped-changes.md` present, no `metric-proposals.md` | GATE: confirm notes → draft `metric-proposals.md` + `data-request.md` (status: open). The default window is the 30 days before the ship date, then everything after it. Use matched-length windows only when the metric proposal says why. If a behavior study exists for the feature, the same recipe is rerun for the after period (`.claude/workflows/behavior-study.md`) so both periods use identical queries. |
| proposals present, any data-request still `open`, the workspace has a data-pull skill (`.claude-live/skills/data-pull/SKILL.md`) | **Hand off:** run the data-pull workflow for each open request (plan, test, run, files under `state/data-queries/DQ-###`, every approval gate stays); copy the accepted run into `data/dr-n.csv`, set the request `fulfilled` with the DQ id. If the workspace also has a dashboard handoff note (`.claude-live/workflows/ship-signal-distillery.md`), write the dashboard config and the paste-ready prompt it describes. |
| proposals present, any data-request still `open`, no data-pull skill | **HALT:** list open requests; point at fulfillment (drop CSV/export under `outputs/releases/<id>/data/` and set request status `fulfilled`). Do not invent numbers. |
| requests fulfilled, no `baseline.md` | GATE → write `baseline.md` from cited `data/*` files only |
| `baseline.md` present, no `readout.md` | **Recompute before render:** every headline number is recomputed from the saved query output (`data/` or the DQ run file) by a second code path, a different script or query shape than the one that produced it; any mismatch blocks the readout until explained. Then write `readout.md` with per-metric `**VERDICT: MOVED|FLAT|INCONCLUSIVE|DATA GAP**`, pre-registered direction line, causal note. Say "before and after, not proof the change caused it". Run `python3 scripts/check_number_consistency.py` on it before calling it ready. |
| `readout.md` present, no `report.md` | GATE: human read readout → write `report.md` (summarize only — **no new analysis**) |
| all present | Report loop complete; one-line verdict per metric |

**Hard rules**
- Never skip a GATE. Never run two stages in one pass.
- State = file existence + `status:` fields — not chat memory.
- Missing export or a failed query → `**VERDICT: DATA GAP**` (or leave request open and HALT). Do not fabricate metrics from training data.
- A data-pull run does not remove a gate: plan, test and run each wait for their approval.
- Experiment design for INCONCLUSIVE → offer `/build experiment-package` (do not reimplement that workflow here).
- Cite every number as `(data/<file>)`.

## Verdict vocabulary (readout)

Exact line form (alone on its line):

```
**VERDICT: MOVED**
**VERDICT: FLAT**
**VERDICT: INCONCLUSIVE**
**VERDICT: DATA GAP**
```

Plus: `Pre-registered direction: …` and `Causal note: …` per `reference/templates/ship-signal/readout.md`.

## Release readout method

Before a readout, reuse existing dashboards and analyses for this release if the workspace already has them. Then the readout covers, when the data exists:

- return after first use (later weeks against a pre-change cohort)
- a conversion funnel with step rates and drop-off
- engagement per person and per session, as a distribution (median and upper percentiles), not only a mean
- support contacts before and after
- device split
- a qualitative replay sample
- the number-consistency gate, the design check, and (when the mode runs it) the external-readiness reviewer with the number ledger

Do not claim a treatment-versus-control result until an exposure event exists. Label descriptive movement as descriptive.

Charts in a readout, when one is asked for, use `assets/charts/` and `reference/templates/chart-usage.md`. Do not load that library in a user-facing prototype.

## RESULT

Name release-id, which state row matched, what was written (paths), open GATEs/HALTs, Surfaces if any fan-out to INIT-/learning. Link artifacts under `outputs/releases/…`.
