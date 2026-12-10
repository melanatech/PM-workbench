---
description: "How I am using the workbench and what it means for my productivity: what I worked on, how I work, what is working, where things go wrong and why, what the kit fixed and did not, cost, and what to change next. Counts are an appendix."
model: sonnet
---

Execution mode: **standard**. One Sonnet pass writes the review; one `draft-reviewer` pass checks it. No more passes.

This is a usage review, not a counter. It answers: **how I am using the workbench, what that means for my productivity, and what to change next.** The shape follows Claude Code's `/insights` report, which the PM found useful, with three additions `/insights` cannot make: chats from your other editors, the workbench's own run log and registers, and a check of each friction against what the kit already fixed.

## Steps

1. Build the data pack: `python3 scripts/usage_review_data.py --root <live> --since <date of the previous review, or 30 days ago> --until <now, to the minute> --out state/usage-review/<date>-pack.md`. The cutoff freezes the numbers, so the chat writing the review does not change them. It counts and lists: chats you worked in and their cost, scheduled runs, chats from your other editors, the per-session judgments `/insights` wrote (`~/.claude/usage-data/facets/`), your correcting messages, BLOCKED and failed runs, kit changes, and the previous review. Use only its numbers. Count nothing yourself. It also has an "Other tools" section from `state/usage-inputs/*.md`: counts another tool wrote for **all projects on this machine**, not only this workspace. Report them separately, never added to or compared with the workspace counts above, and never call a year-to-date figure monthly. Then run `python3 scripts/report_shape_check.py state/usage-review/<date>-pack.md` (it finds the previous pack itself). A section or count that fell more than 25% from the last pack is a prompt to check whether a source stopped loading before you write that the work fell; say which it was.
2. Sessions the pack marks "not judged" that are among the five most expensive: read their transcripts (`~/.claude/projects/<workspace>/<id>.jsonl`) and judge them the same way the facets do (goal, outcome, friction by type, friction detail). Dispatch that reading to a Sonnet subagent with a compact transcript; do not guess.
3. Read the previous review in full, and every post-mortem written since. Read both editors' own insights reports when they exist, in full: Claude Code's `/insights` report (`~/.claude/usage-data/report-*.html`, newest) and Codex's monthly session-insights report (the path the pack's Codex section names, `report.json` and `report.html`). Their suggestions are candidates for the review's Suggestions; say which ones the kit already covers. If the newest `/insights` report is older than the review window, ask the PM to run `/insights` first (it uses their Claude session and cannot run headless).
4. Read the kit's current guards for each friction you are about to name (hooks in `.claude/hooks/`, the workflow it happened in, `_protocol.md`). For each friction, state: fixed (name the guard and the date), partly fixed (what still gets through), or not fixed.
5. Write `outputs/usage/<date>-review.md` with these sections, in order:
   - **At a glance**: four short paragraphs: what's working, what's hindering you (the assistant's side and the setup's side), quick wins, and one bigger change worth planning.
   - **What you worked on**: 4-6 areas, each with its sessions, what got delivered, and the friction it hit.
   - **How you use the workbench**: the working pattern in plain words (operator vs. editor, delegation, model use, where time goes), grounded in the pack's counts. Cover each editor the pack shows chats for.
   - **What's working**: 2-4 things, each with a concrete example.
   - **Where things go wrong**: 3-5 themes. Each has two real examples from transcripts or facets, the cost or time it took when the pack shows it, and its kit status from step 4.
   - **What changed since the last review**: what the last review said to fix, what was built, and whether the friction moved. Association, not causation.
   - **Cost**: spend by model and by job, the most expensive sessions and why, against the previous review. Never divide spend by files, rows or decisions.
   - **Suggestions**: ranked. Do not suggest anything the PM has rejected; read `reference/context/workflow-notes.md` under workbench-health for that list. Default rule (to change it, edit here or say "change this rule to..."): do not suggest a length limit per kind of output, and do not suggest splitting long jobs into shorter chats. Iteration needs the context, and the idle-session hook already handles stale chats. For each: the change, why (the friction it removes, with evidence), the smallest version, and whether it is a rule, a hook, a workflow change or a habit. Separate what the kit should change from what the PM could do differently.
   - **What we cannot claim**: the gaps in the data (unjudged sessions, transcripts deleted after 30 days, list-price estimates).
   - **Appendix: counts**: the output of `python3 scripts/workbench_health.py`.
6. Monthly (the first review of a month), also write the impact story, `outputs/usage/<date>-impact-story.md`, with its number ledger: what the month produced (Jira created and updated, decisions, commitments, evidence, drafts delivered, kit changes), what it cost (spend by model, your active time), the trade between them, which changes should show up next month and how the next review checks, and what cannot be claimed. Its sections: Executive summary, So what, What it produced, The trade, What changed in the workbench and what that should change next month, What we cannot claim, Sources. Never divide spend by an output count. Link it from the review.
   **Monthly check (the first review of a month).** This folds in the monthly-review workflow, which is no longer a separate scheduled job; the workflow file stays so it can be asked for by name. Add to the review a short section, "Monthly check", from `.claude/workflows/monthly-review.md` steps 2, 3 and 6: the dropped-balls and decision-quality rows from `python3 scripts/workbench_metrics.py --snapshot` (numbers only from the script; an `n/a` is a missing source), and what is stale or no longer valid (decisions with no owner or source, commitments past due). Then run `python3 scripts/kit_change_impact.py` (the weekly health script already runs it on the first run of a month and prints `wrote outputs/monthly/<date>-kit-change-impact.md`) and put its verdicts in the review next to "What changed since the last review". A TOO FEW TURNS or OVERLAPPED verdict is not a result; say so. Verdicts show correlation, not cause. The manual-notes questions in monthly-review step 5 are asked once, in the reply, not written as `[NEEDS INPUT]` in a scheduled run.
7. Write a post-mortem for each job that failed in the window (Postmortem, below). One file per job.
8. Dispatch `draft-reviewer` once on the review and once on the impact story. Fix what holds. Then tell the PM in at most 150 words: the three findings that matter most and the link.

Write for the PM. Plain words, no workbench ids or register names in the review's prose. Every claim cites a session id, a file, or a pack line.

## Register rotation

The weekly `workbench-health` script job (`scripts/workbench_health.py --rotate-if-needed`) also tidies the registers. When a register has 20 or more old, finished rows, or any when it passes 1000 rows or 500 KB, it moves those rows to `archive/registers/<name>-<year>-H<1|2>.csv` and writes `state/rotation/<date>-rotation.md` saying what moved. Open and current rows never move, and no run moves more than 40% of a register. Read the newest note in the review's "What changed" section when something moved, and say nothing when the script printed "Nothing moved". To run it by hand: `python3 scripts/rotate_registers.py --dry-run`.

## When it runs

Weekly, Fridays (`install_schedules.sh --with-measurement` installs `usage-review`). The first review of a month also carries the monthly check (step 6), so there is no separate monthly-review job. The session notice says when the last review is more than 9 days old, so a stopped schedule cannot go unnoticed again.

## Usage story (the long monthly version)

Once a month, or when I ask "what's my usage story", write `outputs/usage/[date]-story.md`. It answers: **what changed in how I work, what it produced, and what to do next.** It is not a cost report.

1. Refresh the usage rows: `python3 scripts/session_usage.py --root <live> --backfill`.
2. Run `python3 scripts/usage_story.py data --root <live>`. Use only its numbers for work mix, workflows, corrections, and outcomes.
3. Read the correction turns it lists and group them into 4–6 themes, such as missed source, template drift, or misread metric. Quote short fragments internally only.
4. Line the changes up against dated kit changes in [state/kit-changes.csv](state/kit-changes.csv). Say which changes have no after period yet.
5. **Cost, two copies.** The story in the live workspace may use the AI cost dashboard row in [reference/links.csv](reference/links.csv): displayed spend and tokens, and the date range on the page. Those figures and that URL stay in the live workspace. They are not committed to this kit. A usage story, example, or test committed to this repo uses the labeled price-table estimate and says it is an estimate. Do not commit dashboard spend, the dashboard URL, or a person-scoped link. If the live workspace has no dashboard row, ask me, and write `[NEEDS INPUT: dashboard export]` in that live story only.
6. Write the story in this order, using these headings: `Executive summary` (5–6 plain sentences), `So what` (3–4 actions), `What changed in how I use AI`, `Where the effort went: corrections`, `What it produced`, `What the kit changed in response`, `Cost`, `What we cannot claim yet`, `Next run should check`, `Sources`.
7. Run `python3 scripts/usage_story.py check --root <live> outputs/usage/[date]-story.md`. Fix every problem it reports before publishing.
8. Publish with `scripts/publish.py --formats html,docx` only if I ask.

Rules for the story:

- Lead with the change and what it means, not the method.
- Never divide total spend by files, decisions, rows, or any other output count. Most spend is not tied to one output.
- Compare weeks only with their active-day counts stated. A partial week is labeled as partial.
- Subagent results returning to the session are not my corrections. The script already separates them.
- Association, not causation, for anything lined up against a kit change.
- Do not add a separate workflow for this.

## Postmortem

In the same pass, when the health read or the usage story shows a failed job (a run I said went badly, a job I abandoned or redid, or a correction theme that kept one job from landing), write `outputs/monthly/[date]-[slug]-postmortem.md` for that job. One file per failed job. I do not draft it. It answers: **what the job was, why it failed, and what to change next.** A fictional example of the output is [fixtures/postmortem/sample-postmortem.md](fixtures/postmortem/sample-postmortem.md).

1. Use the numbers and correction turns from `usage_story.py data` that belong to the failed job. Read that job's transcripts and the artifacts it wrote. Count nothing yourself.
2. State the job and its pass bar from my asks before judging the run.
3. Write it in this order, using these headings: `Executive verdict`, `Intended job and success criteria`, `Lean progression`, `Artifact lineage and quality retention`, `What went well`, `What went wrong`, `Root causes`, `Lessons`, `Prioritized improvements (propose only)`, `Proposed next test`, `Sources and limitations`, `Review gate (calibration)`. When an earlier postmortem covers the same job, add `How the last postmortem's improvements fared` before the improvements.
4. Each root cause cites its evidence: a transcript turn, a correction theme, or an artifact path. Mark which causes I raised and which came only from the audit.
5. Run `python3 scripts/usage_story.py check-postmortem --root <live> outputs/monthly/[date]-[slug]-postmortem.md`. Fix every problem it reports.

Rules for the postmortem:

- Association, not causation, for anything lined up against a kit change, unless a transcript turn or an artifact shows the cause.
- Improvements are proposals. Change nothing in the kit, and append nothing to `logs/review-notes.csv`, until I approve.
- A postmortem that carries numbers and is shared needs a number ledger.
- Quiet month: if no job failed, say "no postmortem this month" in the reply (and in the story's `Next run should check` when there is a story). Do not invent one.
- A postmortem about real work stays in the live workspace. Only a fictional example goes in this kit.
