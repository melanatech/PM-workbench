---
description: Learn from users, the market or the code - discovery, research plans and test packages, competitive scans, how a product flow works, code dives, pre-PRD explore briefs.
model: haiku
argument-hint: [discovery|research-plan|research-package|competitive-scan|learn-product-flow|code-dive|api-spike|explore-brief|behavior-study] [question or topic]
---

Input: $ARGUMENTS

Read `.claude/workflows/_protocol.md` and follow it with CLUSTER = `discover`. Do not run anything before you have read it.

## What this command covers

| Workflow | Use it for |
|---|---|
| `discovery` | Ask what the evidence says, add new inputs, see what changed, map opportunities |
| `research-plan` | Screening criteria, outreach approach and a guide for a feature or question (never names of people) |
| `research-package` | The full package for a prototype or concept test |
| `competitive-scan` | Dated captures diffed against the last run |
| `learn-product-flow` | Understand a flow end to end: UI walkthrough, doc comparison, metric map |
| `code-dive` | Understand a feature at code level from read-only clones |
| `api-spike` | Stub an API integration from its contract and say what is proven before an eng sprint is scoped |
| `explore-brief` | Pre-PRD product check-in brief: assemble INIT/COM context, frame the problem, then options |
| `behavior-study` | How people use a feature today, from verified usage events and a sample of session recordings; before development, or as the baseline for a ship readout |

## Choosing

**Plain language:** follow `.claude/workflows/_plain-language.md` — match → run; never improvise a lighter path.

- Evidence, themes, "what are users saying", pasted feedback: `discovery`.
- "Who should we talk to", "plan research for": `research-plan`. "Set up a test for": `research-package`.
- Competitors: `competitive-scan`.
- "How does X work" in the product: `learn-product-flow`; in the code: `code-dive`. Often both, in that order; run one and offer the other.
- "Can we integrate with X" / "stub the API" / "prove it works before eng scopes it": `api-spike` (often after `code-dive` has found the contract; never writes "feasible" without sandbox evidence).
- "How do customers use X" / "what do people actually do on this page" / a usage baseline before building or before a launch: `behavior-study` (counts and recordings describe behavior, never cause).
- Product brief / check-in brief / explore options / alternatives for INIT-|COM- / "alternatives before a PRD": `explore-brief`. **"Write a PRD" / "spec out"** stays `/build prd-package` — do not route those here.
