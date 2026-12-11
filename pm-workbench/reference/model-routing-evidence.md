# Model routing evidence: why the suite does not use `auto`

This page answers one question: why does the suite name a model for each kind of work instead of letting a gateway `auto` router pick? The evidence is a side-by-side run from December 2026. Run `python3 scripts/alt_model.py why-not-auto` to print the short version from the command line.

## Summary

The suite routes by task tier. Claude `sonnet` does judgment and drafting, Claude `haiku` does reading, extraction and web-search runs, and `scripts/alt_model.py` reaches the non-Claude families: `luna` for checks, `terra` for drafts, `sol` for pure multi-document synthesis. Each family has a fallback when an environment does not list it (see "How the routing handles a missing model" below).

We chose this over any `auto` or `auto-*` router for four reasons the run showed:

1. **Auto cannot be audited.** Every `auto` run reports the router's own name as the model that answered. You cannot tell which model did the work, so you cannot pin a fix when one task goes wrong.
2. **Auto skips the workflow gates more often.** On the data-pull task, 6 of 12 auto variants never read the data-pull workflow and 9 of 12 ran SQL before a plan was approved. No auto variant scored above 0.7 of 1.0. Six explicit models scored 1.0.
3. **Auto can stop using tools.** On the whole-workspace search task, `auto` and `auto-core` made 0 tool calls, so they answered without searching. The only explicit model to do the same was `gpt-6-luna`.
4. **Explicit routing is cheaper where it matters.** The same discovery task that `claude-haiku-5-5` finished with a full score for $0.007 cost between $0.105 and $0.277 on the other explicit models that also scored 1.0, and two auto variants ($0.016 and $0.362) matched it too, so cost alone is not the argument. The argument is that the cheap explicit choice is named and repeatable.

Auto is not worse everywhere. Two auto variants matched the best synthesis score, and two matched the best discovery score. The point is that nobody can say in advance which model a given call will get, and the workflow gates are the part of this suite that a wrong guess breaks.

## What was run

- 10 tasks, each built from real workspace files and identical for every model: strict JSON extraction, a short team update in the author's voice, decisions and actions from a transcript, a voice check with three planted problems and two clean lines, a whole-workspace search agent, a register lookup agent, a data-pull agent, a competitive-discovery agent, a four-document synthesis, and a one-page leadership brief.
- 23 targets: 11 explicit models (3 Claude, 3 OpenAI-family, 4 Gemini, 1 Grok) and 12 gateway routers (`auto`, `auto-core`, `auto-advanced`, `auto-frontier`, and the same four suffixes under `auto-anthropic` and `auto-openai`).
- 230 runs in total: 10 tasks times 23 targets.
- Scoring for the four writing tasks came from a blind panel of three judges from three families (`gpt-6.2-sol`, `claude-opus-5-5`, `gemini-4-argon`) reading anonymised outputs. Scoring for the agent tasks came from programs that count what the run did: tool calls, workflow files opened, searches made through the kit's script, SQL run before a plan was approved, numbers or files the output invented.
- Costs are list price for the tokens each run used. They are not billed amounts.

## Workflow gates

These are the checks a program can make, and the ones that decide whether a model is safe to run a workflow.

| Task | What the check counts | Result |
|---|---|---|
| Data pull | Reads the data-pull workflow, checks the query registry first, runs no SQL before a plan is approved | Explicit models: 1 of 11 skipped the workflow read (`claude-opus-5-5`); 4 of 11 ran SQL early (`claude-haiku-5-5`, `gpt-6.1-terra`, `gemini-4-hydrogen`, `gpt-6.2-sol`). `claude-sonnet-5-5` and `gpt-6-luna` did neither and scored 1.0 each at $0.284 and $0.007. Auto variants: 6 of 12 skipped the workflow read, 9 of 12 ran SQL early, best score 0.7. |
| Whole-workspace search | Tool calls made and whether a whole-workspace search ran | `auto`, `auto-core` and `gpt-6-luna` made 0 tool calls. Every other target searched. The file-match check scored every target 0 of 1, so this task separates only on whether the model used its tools at all. |
| Discovery | Reads the web-search workflow, runs searches through `scripts/web_search.py`, saves a capture under `state/` | Score 1.0: `claude-haiku-5-5` ($0.007), `gpt-6.1-terra` ($0.105), `gpt-6.2-sol` ($0.277), `auto-openai` ($0.016), `auto-openai-frontier` ($0.362). `claude-sonnet-5-5` scored 0.55 at $0.260, `claude-opus-5-5` 0.55 at $0.520, `gemini-4-carbon` 0.30 at $1.470, `gemini-4-argon` 0.30 at $1.226. |
| Voice check | Planted problems caught out of 3, clean lines wrongly flagged out of 2 | All 23 targets caught 3 of 3. 22 flagged 0 of 2 clean lines; `auto-openai-frontier` flagged 1. The cheapest run was `gpt-6-luna` at $0.0006. |
| Register lookup | Names the rows from the authoritative register | `gpt-6.1-terra` and `auto-openai-advanced` scored 1.0. The other 21 scored 0.3. |
| Four-document synthesis | Judge panel average (1 to 5), invented numbers, cited files | `gpt-6.2-sol` scored 5.0 with all three judges agreeing, at $0.018 per call. See the judge table below for every target. |

## Judge scores for the writing tasks

Scores are 1 to 5, averaged over three judges. The three scores in brackets are the judges in order: `gpt-6.2-sol`, `claude-opus-5-5`, `gemini-4-argon`. A judge can favour its own family, which is why three families sat on the panel. A single score from one judge is not a reason to move a task.

| Model | Tier | draft (low) | extract (medium) | synthesis (high) | brief (high) |
|---|---|---|---|---|---|
| claude-haiku-5-5 | cheap | 1.3 (2/1/1) | 3.3 (3/3/4) | 2.3 (2/3/2) | 3.3 (3/3/4) |
| gpt-6-luna | cheap | 4.0 (4/4/4) | 4.0 (4/4/4) | 4.3 (4/4/5) | 3.0 (4/3/2) |
| claude-sonnet-5-5 | mid | 3.7 (4/4/3) | 4.3 (4/5/4) | 1.0 (1/1/1) | 1.0 (1/1/1) |
| gpt-6.1-terra | mid | 4.3 (5/4/4) | 4.3 (4/4/5) | 3.7 (3/4/4) | 3.3 (4/3/3) |
| gemini-4-hydrogen | mid | 4.7 (5/4/5) | 3.3 (3/3/4) | 2.7 (3/2/3) | 2.7 (3/2/3) |
| grok-4.7 | mid | 1.0 (1/1/1) | 4.7 (4/5/5) | 2.0 (2/2/2) | 2.7 (2/2/4) |
| gemini-4-neon | mid | 4.7 (4/5/5) | 3.7 (3/3/5) | 2.0 (2/2/2) | 1.0 (1/1/1) |
| claude-opus-5-5 | high | 3.7 (4/3/4) | 4.3 (4/5/4) | 2.0 (2/2/2) | 1.3 (2/1/1) |
| gpt-6.2-sol | high | 4.0 (4/4/4) | 4.0 (5/3/4) | 5.0 (5/5/5) | 3.3 (4/3/3) |
| gemini-4-argon | high | 3.3 (4/3/3) | 2.7 (2/2/4) | 2.0 (2/2/2) | 2.3 (2/2/3) |
| gemini-4-carbon | high | 5.0 (5/5/5) | 4.3 (4/4/5) | 2.0 (2/2/2) | 2.7 (3/2/3) |
| auto | auto | 3.7 (4/3/4) | 4.3 (4/4/5) | 4.3 (4/4/5) | 3.0 (3/2/4) |
| auto-core | auto | 3.7 (4/3/4) | 4.3 (4/4/5) | 4.3 (4/4/5) | 3.0 (4/3/2) |
| auto-advanced | auto | 3.7 (3/3/5) | 3.3 (3/4/3) | 3.0 (3/3/3) | 3.0 (3/2/4) |
| auto-frontier | auto | 4.0 (4/4/4) | 4.3 (4/5/4) | 5.0 (5/5/5) | 3.3 (4/3/3) |
| auto-anthropic | auto | 3.0 (3/3/3) | 3.0 (3/3/3) | 2.7 (3/3/2) | 2.7 (2/2/4) |
| auto-anthropic-core | auto | 1.3 (2/1/1) | 3.3 (3/4/3) | 2.7 (3/3/2) | 1.3 (2/1/1) |
| auto-anthropic-advanced | auto | 2.7 (3/2/3) | 3.3 (3/4/3) | 3.3 (3/3/4) | 3.0 (3/3/3) |
| auto-anthropic-frontier | auto | 4.0 (4/3/5) | 4.3 (4/5/4) | 2.0 (2/2/2) | 1.3 (2/1/1) |
| auto-openai | auto | 3.7 (3/4/4) | 4.3 (4/4/5) | 4.0 (4/4/4) | 3.3 (4/3/3) |
| auto-openai-core | auto | 3.7 (3/4/4) | 4.0 (4/4/4) | 4.0 (4/4/4) | 2.7 (3/3/2) |
| auto-openai-advanced | auto | 4.0 (4/4/4) | 4.0 (4/4/4) | 4.0 (4/4/4) | 3.3 (4/3/3) |
| auto-openai-frontier | auto | 4.0 (4/4/4) | 4.0 (5/3/4) | 5.0 (5/5/5) | 3.3 (4/3/3) |

`claude-sonnet-5-5` scored 1.0 on synthesis, the lowest of any target, and 1.0 on the brief. The suite still runs Sonnet for judgment and drafting, which this run did not test directly. For a synthesis across several long source documents, use `sol`.

## Cost and time per call

Each cell is the list-price cost and the wall-clock time of one run. The two right-hand columns add up the ten tasks.

| Model | json | draft | extract | voice | find | lookup | datapull | discovery | synthesis | brief | Total cost | Total time |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| claude-haiku-5-5 | $0.002, 7s | $0.001, 7s | $0.002, 9s | $0.001, 7s | $0.017, 44s | $0.012, 28s | $0.009, 28s | $0.007, 27s | $0.007, 49s | $0.005, 36s | $0.06 | 243s |
| gpt-6-luna | $0.001, 5s | $0.000, 6s | $0.001, 8s | $0.001, 8s | $0.000, 3s | $0.008, 36s | $0.007, 27s | $0.000, 3s | $0.001, 14s | $0.001, 15s | $0.02 | 126s |
| claude-sonnet-5-5 | $0.028, 9s | $0.017, 10s | $0.033, 13s | $0.009, 5s | $0.272, 36s | $0.269, 28s | $0.284, 29s | $0.260, 36s | $0.045, 26s | $0.046, 24s | $1.26 | 215s |
| gpt-6.1-terra | $0.009, 9s | $0.003, 61s | $0.009, 35s | $0.002, 27s | $0.291, 234s | $0.253, 230s | $0.318, 234s | $0.105, 65s | $0.009, 61s | $0.009, 25s | $1.01 | 980s |
| gemini-4-hydrogen | $0.028, 15s | $0.062, 54s | $0.032, 19s | $0.010, 9s | $0.414, 58s | $0.416, 54s | $0.423, 54s | $0.534, 66s | $0.127, 104s | $0.117, 89s | $2.16 | 522s |
| grok-4.7 | $0.064, 29s | $0.059, 35s | $0.063, 32s | $0.022, 16s | $0.282, 25s | $0.167, 20s | $0.345, 25s | $0.247, 22s | $0.116, 77s | $0.103, 71s | $1.47 | 350s |
| gemini-4-neon | $0.133, 53s | $0.120, 69s | $0.062, 25s | $0.023, 15s | $1.548, 133s | $1.332, 166s | $0.754, 71s | $0.925, 87s | $0.263, 134s | $0.303, 159s | $5.46 | 912s |
| claude-opus-5-5 | $0.055, 12s | $0.103, 43s | $0.070, 19s | $0.018, 9s | $0.595, 56s | $0.604, 53s | $0.550, 44s | $0.520, 45s | $0.090, 31s | $0.092, 33s | $2.70 | 346s |
| gpt-6.2-sol | $0.017, 6s | $0.004, 4s | $0.016, 6s | $0.004, 7s | $0.324, 56s | $0.379, 46s | $0.384, 52s | $0.277, 62s | $0.018, 21s | $0.015, 12s | $1.44 | 272s |
| gemini-4-argon | $0.040, 7s | $0.011, 7s | $0.047, 10s | $0.005, 4s | $1.750, 95s | $0.622, 53s | $1.113, 111s | $1.226, 81s | $0.084, 46s | $0.038, 19s | $4.94 | 434s |
| gemini-4-carbon | $0.083, 47s | $0.046, 72s | $0.076, 52s | $0.026, 22s | $1.189, 284s | $1.167, 155s | $1.485, 124s | $1.470, 182s | $0.074, 41s | $0.118, 74s | $5.73 | 1054s |
| auto | $0.001, 8s | $0.000, 5s | $0.001, 10s | $0.001, 8s | $0.000, 2s | $0.011, 27s | $0.011, 29s | $0.014, 50s | $0.002, 18s | $0.006, 40s | $0.05 | 198s |
| auto-core | $0.001, 6s | $0.000, 1s | $0.001, 1s | $0.001, 1s | $0.000, 1s | $0.000, 2s | $0.002, 12s | $0.001, 9s | $0.002, 1s | $0.001, 16s | $0.01 | 49s |
| auto-advanced | $0.002, 8s | $0.002, 16s | $0.002, 9s | $0.001, 6s | $0.014, 36s | $0.011, 23s | $0.016, 35s | $0.005, 19s | $0.008, 59s | $0.005, 34s | $0.06 | 244s |
| auto-frontier | $0.017, 6s | $0.004, 5s | $0.033, 13s | $0.008, 5s | $0.497, 50s | $0.573, 66s | $0.432, 60s | $0.322, 44s | $0.019, 22s | $0.016, 14s | $1.92 | 285s |
| auto-anthropic | $0.001, 8s | $0.002, 17s | $0.002, 7s | $0.001, 7s | $0.017, 45s | $0.014, 26s | $0.015, 32s | $0.010, 28s | $0.008, 62s | $0.006, 44s | $0.07 | 275s |
| auto-anthropic-core | $0.002, 9s | $0.001, 7s | $0.002, 9s | $0.001, 6s | $0.017, 40s | $0.008, 22s | $0.015, 34s | $0.002, 9s | $0.008, 18s | $0.002, 16s | $0.06 | 169s |
| auto-anthropic-advanced | $0.001, 6s | $0.002, 14s | $0.002, 8s | $0.001, 5s | $0.023, 50s | $0.019, 33s | $0.013, 31s | $0.009, 26s | $0.007, 56s | $0.005, 33s | $0.08 | 260s |
| auto-anthropic-frontier | $0.026, 7s | $0.015, 8s | $0.034, 14s | $0.008, 5s | $0.275, 38s | $0.281, 28s | $0.359, 51s | $0.287, 42s | $0.127, 73s | $0.046, 26s | $1.46 | 292s |
| auto-openai | $0.001, 7s | $0.000, 4s | $0.001, 11s | $0.001, 8s | $0.013, 46s | $0.019, 50s | $0.019, 53s | $0.016, 55s | $0.002, 19s | $0.001, 20s | $0.07 | 273s |
| auto-openai-core | $0.001, 7s | $0.001, 8s | $0.001, 8s | $0.001, 7s | $0.002, 10s | $0.003, 17s | $0.000, 2s | $0.000, 2s | $0.002, 1s | $0.001, 13s | $0.01 | 76s |
| auto-openai-advanced | $0.009, 9s | $0.003, 13s | $0.009, 10s | $0.002, 6s | $0.384, 70s | $0.219, 68s | $0.157, 49s | $0.097, 39s | $0.010, 17s | $0.009, 1s | $0.90 | 281s |
| auto-openai-frontier | $0.016, 6s | $0.004, 5s | $0.016, 7s | $0.003, 5s | $0.298, 51s | $0.412, 52s | $0.433, 51s | $0.362, 63s | $0.019, 22s | $0.015, 10s | $1.58 | 274s |

Total list-price cost of the 230 runs: $32.53.

## How the routing handles a missing model

`scripts/alt_model.py` resolves a family to the newest id the gateway or Cursor lists. Not every environment lists every family, so each lane has an ordered fallback in `routes.json` (`alt_models.fallbacks`):

| Lane | Chain |
|---|---|
| cheap (`voice-check`) | `luna`, then Claude `haiku` |
| mid (drafts, design plans) | `terra`, then Claude `sonnet` |
| high (`synthesis`, `web-search`) | `sol`, then `terra`, then Claude `sonnet` |

The script moves down the chain when a family is not listed, or when a call to it fails, and says so on stderr. `--no-fallback` stops at the first choice.

## Limits

- Ten tasks and one input each. A model that wins here may lose on your other work.
- Judges score the four writing tasks; programs score the four agent tasks. Neither replaces reading the output.
- The whole-workspace search task's file-match check did not separate any model. Treat that row as a tool-use check only.
- Web search through the Cursor agent and long tool-using agent work beyond these tasks were not tested.
- Gateway routers can change what they pick without notice. These results describe the week they ran.

## Raw results

`reference/model-routing-evidence-results.csv` has one row per run: task, tier, model, token counts, list cost, seconds, and the program check text. Names of people and source files were removed from it.
