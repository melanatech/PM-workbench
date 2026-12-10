---
name: behavior-study
description: >
  Use when the PM asks how customers or people use a feature or page today, what do users actually do
  in X, usage patterns, how often people change a setting, which options people pick, or wants a
  behavior baseline before development or before a launch. Also when ship-signal needs the before
  period rerun. Runs /discover behavior-study: verified event ids, counts through data-pull, a
  sample of session recordings, findings that describe behavior and never cause.
---

# behavior-study

Plain-language entry for **`/discover behavior-study`**.

1. Read `.claude/workflows/_plain-language.md` (do not improvise a lighter path).
2. Execute `.claude/workflows/behavior-study.md` in full (same gates as the slash command). Prefer dispatching via the `/discover` router / `workflow-runner` when in a cluster session; otherwise run the workflow inline.
3. Keep every step: question and decision, event ids verified against real rows, counts through the data-pull skill, recordings reviewed separately from the counts, findings in the fixed order, queries saved as a recipe.

Forbidden: counting an event id nobody has seen rows for, writing a cause, or putting a recording in as a cross-check of a number.
