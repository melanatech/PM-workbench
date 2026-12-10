---
description: Experiment plan that leads with learning, plus the platform setup sheet
model: opus
argument-hint: [what we want to test / opportunity id]
---

Execution mode: **standard** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Experiment package for: $ARGUMENTS

**Step 0 — read before designing.**
- `python3 scripts/context_preflight.py --root <live> --topic "$ARGUMENTS"`. Reuse prior experiment designs, briefs, PRDs and discovery on the opportunity; do not blank-slate.
- Read in full the experimentation platform's docs and the plan template named in `reference/context/workflow-notes.md` § experiment-package (when the workspace has them), and the feature's brief or PRD and roadmap idea. The platform docs say what the platform already does; the plan uses those settings instead of doing the work by hand.

## Uncertainty triage — run this BEFORE designing anything

Most things called "experiments" don't need an experiment, and none of the cheap
cases need more than one or two reviewers. The five-reviewer panel runs only in Deep, the same as PRDs and prototypes. Classify first:

1. **Usability / "will they understand it" question** → this is *research*, not an
   experiment. Route to `/discover research-plan`. Stop.
2. **Instrumentation or operational validation** ("does the event fire", "does the
   job retry") → this is a *QA / monitoring plan*, not an experiment. Produce a
   short verification checklist. Stop.
3. **Low-risk directional test** (small, reversible, no major commitment rides on
   it) → *one reviewer*: `causal-reviewer`, or the one whose lens fits the main risk. No panel.
4. **High-stakes causal decision** (a real, hard-to-reverse bet depends on the
   result) → *two reviewers in Standard* (`causal-reviewer` + `instrumentation-reviewer`, or the pair that matches the main risk). Offer Deep for the full five-reviewer panel.

Only case 4 earns more than one reviewer, and only Deep earns the full panel. State which case this is and why in one line.

## The plan leads with learning

**Required input.** A described treatment (what changes for whom), not only an outcome wish. If the treatment isn't stated, ask before designing anything.

Write in this order, in plain words:
1. **Hypothesis**, in the org sentence format when the template gives one.
2. **What we learn**: the question the result answers, and what we would believe afterwards whichever way it comes out.
3. **Decision for each result**: Win, Inconclusive, Loss or guardrail breach, each with its decision and what changes on the roadmap.
4. **Decision metric and guardrails**: one decision metric, with its unit, numerator, denominator and window; up to the platform's guardrail limit. A metric with no definition computable today is not in the plan.
5. **Who is in it and what they see**: assignment unit, who counts (trigger or eligibility), control, treatment, what stays the same in both arms, and how overlapping changes on the same surface are handled (end before launch, run in both arms, or balanced by randomization).
6. **Split and duration**, from the platform's duration calculator.

Gaps and constraints come after, and stay short. Use `[NEEDS INPUT: … — who can answer]` only for a fact that would change the recommendation; a fact that only fills a portal field stays a placeholder on the setup sheet.

**The platform does the platform work.** Assignment, sample ratio checks, scorecards and significance are platform settings (test type, scorecard, decision and guardrail metrics, alpha, duration calculation). Specify them as settings; do not hand-compute them. A metric the platform cannot track (for example a lagging revenue metric) is informative unless the decision needs it; then name where it is measured and the significance method. When two org guides disagree on a setting, report the conflict; do not pick silently.

**Simplest test first.** One decision metric, one treatment, the platform's standard A/B test type. A complex design (several arms, several hypotheses, pre-post, power scenarios by hand) only when I ask for it or the simple one cannot answer the question; say which. Methodology notes are in `reference/methodology/experimentation/`.

## Review

Dispatch reviewers by name: in Cursor, the Task tool with `subagent_type` set to the agent name (the `.cursor/agents/` mirror pins each reviewer's model); in Claude Code, the agents in `.claude/agents/`. Each sees only the design, not each other's opinions or who wrote it.

- Cases 1 and 2: no experiment, so no reviewers.
- Case 3: one reviewer.
- Case 4 in Standard (the default): two reviewers in parallel, `causal-reviewer` + `instrumentation-reviewer`, or the pair whose lenses fit the primary risk (say which and why). Never more than two in Standard.
- Case 4 in Deep: all five in parallel (`causal-reviewer`, `instrumentation-reviewer`, `ux-harm-reviewer`, `business-value-reviewer`, `ops-feasibility-reviewer`). Deep runs only after the usage estimate is printed and the user says yes (`.claude/workflows/_protocol.md` § Execution modes). Offer it at the end of a Standard case-4 run, or run it when the user asks for the full panel.

Label verdicts "AI pre-review — not validated by stakeholders." If any FAIL, the plan isn't ready: show the plan with the failing reviewer and why, and stop. Don't revise and resubmit automatically. PASS WITH CONDITIONS: fold each condition into the plan or list it under open inputs.

## Output

Two parts in `outputs/experiments/[name]/`, shaped by the workspace's plan template (`reference/templates/experiment-plan-template.md` when present):

1. **One-page plan summary** (`experiment-plan.md`): the six items above, triage and review, links, open inputs.
2. **Platform setup sheet** (`<platform>-setup.md`, or the template's named file): every portal field ready to enter, the events the metrics need, launch and ramp steps, and pre-launch verification. Values come from the summary; the sheet adds no new numbers.

Anything else goes in the template's appendix, only when needed. Update `registers/initiatives.csv`: stage=experiment, experiment_path, last_updated, on the same row as the PRD or prototype if one exists.

Facts only I or engineering can supply (app label, bucketing type, traffic type and bucketing id, owner usernames, experiment ticket key, scorecard template) stay `[NEEDS INPUT: …]`; never guess them. Creating or saving anything in the platform's portal is a Tier 3 write: with browser access and my approval, pre-fill from the setup sheet in the Test environment, stop before Save, leave traffic allocation at 0%, and never start Prod. After an approved write, re-read the portal and check it against the sheet. Without browser access, hand the sheet over for manual entry.

Post-ship measurement of a release uses `/report ship-signal` (verdicts `MOVED`/`FLAT`/`INCONCLUSIVE`/`DATA GAP`); results of a run use `/build experiment-analyze`. Do not reinvent either here.
