---
name: api-spike
description: >
  Use when the PM says stub out an API, prove the integration works before eng scopes it, API spike, feasibility spike, mock the API, or can we integrate with X before we plan a sprint. Runs /discover api-spike. Never call an integration feasible without sandbox evidence.
---

# api-spike

Plain-language entry for **`/discover api-spike`**.

1. Read `.claude/workflows/_plain-language.md` (do not improvise a lighter path).
2. Execute `.claude/workflows/api-spike.md` in full (same gates as the slash command). Prefer dispatching via the `/discover` router / `workflow-runner` when in a cluster session; otherwise run the workflow inline.
3. Keep every Step 0 / intake / reconciliation / subagent requirement in that file. A sandbox call is an outward call: it waits for the PM's approval and never uses production or a credential pasted in chat.

Forbidden: inventing an ad-hoc shortcut because the user did not type a slash command, and writing "feasible" for an integration below evidence level 3.
