---
description: Stub an API integration from its contract and say what is proven before an engineering sprint is scoped
argument-hint: [integration and the product flow it serves, e.g. "carrier tracking lookup for the fulfillment flow"]
---

Execution mode: **standard** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Context dependencies: soft: systems-map, product-areas | hard: none

API spike for: $ARGUMENTS

**What this is for.** Before engineering scopes a sprint, find out which parts of an integration are established and which are guesses. It builds a throwaway stub from the integration's contract, runs the product flow against it, optionally makes one approved call to a sandbox, and ends in a verdict that can only say what the evidence supports. It does not estimate effort, pick dates, or replace the engineering lead's feasibility read. All state lives in `outputs/spikes/<slug>/`, driven by `scripts/api_spike.py`.

**Evidence levels (per endpoint; the verdict is the weakest critical one).**

| Level | Name | Means |
|---|---|---|
| 0 | assumed | The shape is a guess. A stub built from it proves nothing: it only agrees with itself. |
| 1 | documented | The shape came from code or docs, with a reference. Nothing has run. |
| 2 | stub-verified | The product flow passes against a stub built from a documented contract. The flow works with that shape. It does not show the API behaves that way. |
| 3 | sandbox-confirmed | A real sandbox call returned the contract's status and shape. Not a load, quota, auth-at-scale, or production claim. |

Never write "feasible", "works", "will work", or "low risk" for an integration below level 3, and at level 3 still say the engineering lead owns the call. Use the script's wording for the level, verbatim. Do not soften "assumed", and do not round a level up because a stub run looked clean.

**Step 0 — preflight and required input.**
- `python3 scripts/context_preflight.py --root <live> --topic "$ARGUMENTS"`. Reuse a prior spike, code-dive, or `reference/product-knowledge/architecture.md` entry for this API before reading anything else. Do not open `repos/` until preflight sets `allow_repos` (re-run with `--allow-repos` if needed). A prior `outputs/spikes/<slug>/contract.json` is the starting point: copy it, edit the copy, and re-run verify. Evidence is tied to a hash of the contract, so evidence for the older contract stops counting by itself.
- **Do not conjure a contract from a name.** If $ARGUMENTS is only an API or vendor name, ask before drafting, in one batch: (1) which side calls which (we call it, or it calls us); (2) the product flow it serves, in one or two sentences, and the fields that flow needs back; (3) the decision this spike informs (the sprint question you are trying to answer); (4) where the contract can be read: code-dive findings, an OpenAPI or docs page, a sample payload, a repo path. Without (4), the contract is assumed end to end and the run says so.

**Step 1 — source the contract, workspace first.** Read in this order, stopping when the question is answered: existing code-dive findings and `learning/`; `reference/product-knowledge/architecture.md`; docs and wiki via `internal-docs-reader`; `repos/` via `code-repo-explorer` only when preflight allows it and the earlier sources do not settle the shape. For a public third-party API, official docs through `.claude/workflows/_web-search.md`. Anything you cannot trace to one of those is `assumed`. Do not fill a response shape from model knowledge; if you must record a guess, mark it `assumed` and tag the prose `[external::training]`.

**Step 2 — scaffold and fill.** `python3 scripts/api_spike.py init --spike-dir outputs/spikes/<slug> --api "<name>"`, then fill `contract.json` and `scenarios.json` (the init output explains each field).
- Each endpoint's `source` is `{"kind": "documented", "ref": "<path, URL, or repo@commit:file>"}` or `assumed`. `documented` without a ref counts as assumed. The `auth` block takes a source too.
- Credentials: `auth.kind` is `bearer`, `header` (also set `auth.header`), or `none`. Anything else the API needs on every call (a store or tenant id header, say) goes in `required_headers` as `{"name": …, "env_var": …}`; the stub enforces it and a probe reads it from that environment variable.
- If the request side is documented but the response rows are not, set `response.source` to `assumed`. The endpoint then stays at level 1 however clean the stub run is, because the stub would be serving an invented example. A response schema with no properties (or an array with no items) is treated the same way.
- `critical` marks the calls the flow cannot work without. Mark non-critical ones `false` so a nice-to-have does not hold the verdict down.
- Response `example` values are invented. Never paste real customer or merchant data into a contract, an example, or a body file.
- Scenarios are the product flow, not a test suite for the API: the happy path, each field the flow needs (`expect_fields`), and the failure states a sprint would have to design for (auth failure, not found, rate limit, timeout or 5xx, validation error, empty and large results, partial failure). Take failures from the contract's `errors`; one that exists only because you assumed it is labelled that way.

**Step 3 — verify against the stub.** (Level 2 needs a documented source, a documented response shape with real fields, and every scenario step passing. Editing `contract.json` or `scenarios.json` afterwards voids the run.) `python3 scripts/api_spike.py verify --spike-dir outputs/spikes/<slug>`. It starts a loopback-only stub from the contract, runs every scenario against it, and writes `evidence/verify.json`.
- A scenario that fails because the documented response lacks a field the flow needs is the main finding of the whole spike: the API as documented cannot serve the flow. Report it. Do not edit the scenario or the contract to make it pass. Fix the contract only when it contradicts its own cited source, and say what changed.
- If the PM wants a prototype to use it: `python3 scripts/api_spike.py serve --spike-dir …` runs the stub on `127.0.0.1` and `X-Stub-Inject: <status>` forces a documented error. Wire it into `prototypes/<feature>/` only when the PM asks, and edit that prototype in place (CLAUDE.md hard line; `check_design_preserved.py` still applies).

**Step 4 — one pre-review, Standard.** Dispatch `eng-feasibility-reviewer` once, on the contract and scenarios (it reads files only). Ask what a sprint would still have to answer that the contract does not: pagination, idempotency, retries, versioning, auth lifecycle, webhooks versus polling, data volume, who owns the other side. Its output is labelled "AI pre-review — not validated by any engineering lead" and feeds the questions list in Step 6. Deep adds the other reviewers only on request.

**Step 5 — optional sandbox probe (outward call; needs approval).** Without a probe, the verdict tops out at level 2. A probe is the only way past it, and it is an external call with a credential, so it is Tier 3: the run returns it as PROPOSALS and does not make it until the PM says yes.
- Propose each call exactly: method, path, which sandbox host, whether it reads or writes, and which endpoint it would move to level 3. Read-only first. Prefer one call per critical endpoint.
- The PM names the sandbox base URL (or it is already in `contract.json` as `base_url_sandbox`). Never guess a host, never use production, never use real customer data. The script refuses plain `http` off localhost, any host whose name looks like production (`prod`, `prd`, `production`, `live`; `--not-production` overrides it after you check), and any remote host not confirmed as a sandbox: put it in `base_url_sandbox` in `contract.json` or pass `--sandbox-host <host>`. It never follows a redirect, so a 3xx is recorded as a mismatch. A call to localhost or the spike's own stub never counts as sandbox evidence.
- The credential is an environment variable the PM exports in the shell that started Claude Code, named in `auth.env_var`. Never ask for the value in chat, never write it to a file, never print it. If it is not set, return QUESTIONS naming the variable.
- A write call (`POST`, `PUT`, `PATCH`, `DELETE`) needs the PM to approve that exact call by name, then `--allow-write`. If the sandbox's write semantics are unknown, ask first. Do not probe a state-changing call "to see what happens".
- Run with `python3 scripts/api_spike.py probe --spike-dir … --endpoint <id> --path-param key=value`. Evidence stores status, header names, and the response shape (keys and types), never values. The newest call to an endpoint decides: a later mismatch undoes an earlier match, and a mismatch is a finding too. An endpoint reaches level 3 only if it was already at level 2. On approval in the second dispatch, run the approved calls, then re-run `verdict` and verify it against the record.
- **Unattended runs never probe.** Stop at the stub level and say so.

**Step 6 — verdict.** `python3 scripts/api_spike.py verdict --spike-dir outputs/spikes/<slug>` and write `outputs/spikes/<slug>/<date>-<slug>-spike-verdict.md` from it (reader: the PM, then the engineering lead). Sections, in this order, each only if it has content:
1. **Verdict:** the level and the script's sentence for it, verbatim, first.
2. **What the flow needs vs. what the contract provides:** the fields and calls, and where they do not line up.
3. **Per endpoint:** method, path, critical or not, level, and the source reference.
4. **Not proven:** the script's list, plus anything the reviewer raised. This is the honest scope of the unknowns.
5. **Questions for the engineering lead:** the real feasibility read is theirs. Frame these as questions, not as the AI's conclusions.

No effort estimates, no dates, no "should be easy". Run the voice check and `draft-reviewer` on the verdict before the PM sees it (`_protocol.md` § Voice check). Every number in the verdict (levels, status codes, counts) comes from the script output or the evidence files; the verdict is not a number-ledger artifact.

**Step 7 — index and hand off.** `python3 scripts/analysis_index.py --root <live> append --topic-key "<api>|<flow>" --path outputs/spikes/<slug>/<date>-<slug>-spike-verdict.md --kind api-spike --as-of <today> --one-line "<level and the one finding that matters>" --primary-sources "<contract source refs>" --source-workflow api-spike`, adding `--initiative-ids` when an INIT row exists. No register rows are written here. A decision the verdict leads to goes through the normal capture path when the PM makes it. The Not-proven list is the starting point for the engineering question list in `/build prd-package`, which finds it through preflight.

**If the PM asks "so is it feasible?":** answer with the level in words, name what would move it up one level, and say who owns the final read.

Pairs with `/discover code-dive` (contract source) and `/build prototype-build` (a stub-backed prototype).
