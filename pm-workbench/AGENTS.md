# AGENTS.md — subagent index

## Standing rules for any agent harness (OpenCode, Cline, T3 Code, and others)

Read `CLAUDE.md` and `.claude/CLAUDE.local.md` at the start of every task. Harnesses other than Claude Code do not expand the `@reference/context/pm-brain.md` import in CLAUDE.md: read `reference/context/pm-brain.md` yourself before writing anything another human will read (a doc, brief, draft, message, deck, or page), and before the first draft, not after. `reference/context/settled-facts.md` is read at review by the reviewer agents, not before drafting. Who the PM is comes from `.claude/CLAUDE.local.md`. Never infer a person's name from a username, path, or account name.

- Do only what was asked. Anything else that looks needed goes in the reply as a proposal, not as a change.
- Anything rendered gets screenshots at three widths, looked at, before it is called done. `node .claude/skills/prototype-build/qa/qa-prototype.mjs <path>` takes them (1400, 900 and 390 pixels); `.claude/hooks/check_visual_qa.py` blocks the stop until the fresh screenshots were opened.
- Do what was asked in its entirety. Do not use your own judgment to ignore something the user said or context they provided, and never present a document that ignored context in the workspace or the chat. To change this rule, edit here or say "change this rule to...".
- Never skip a hook or a rule, and do not decide for yourself that one does not apply.
- Before working, name the class of problem and outline the plan in a sentence or two, so the fix covers the class and not only the named example. Before writing drafts, plans, PRDs, pages or tickets, write the job card (`state/job-card.md`) and the draft outline first.
- A PRD follows the PRD shape your team accepted. It is not a restatement of meetings, chat threads or ticket comments; that context shapes the solution.
- Verify before saying done: run the check, read its result, and say which checks did not run. Check a worker's absence claims (no ticket, no PRD, stale) and every named person against the source yourself, and cite the source in the sentence.
- When the PM pushes back on framing, altitude, quality, or direction, do not generate another full draft in the same loop. Stop rewriting, diagnose what is missing (wrong altitude, relying on secondary summaries instead of primary sources, or missing live context outside the workspace), ask 1–3 pointed framing questions, and provide ready-to-paste companion-agent prompts (`.claude/workflows/_operator-rules.md` § Companion agents) for any live chat thread, shared deck, or external doc not in the workspace before drafting again.
- When you revise a human-facing deliverable, take facts from the source reading (the trace, internal notes, extracts, and plan), never from the previous draft. A stale draft is not a source. Carry every instruction the PM gave on it, merged into one list.
- For a workbench job, read the routed workflow (`.claude/workflows/_plain-language.md` → `.claude/workflows/<name>.md`) before acting.
- Data and SQL asks go to `.claude-live/skills/data-pull/SKILL.md` first, which names the read-only query script. Never use a web UI or a browser for a data pull. Put your product area's synonyms (`reference/context/search-keywords.md`) in every catalog and knowledge search, alongside the topic's own words. To change this rule, edit here or say "change this rule to...".
- The hard lines in `CLAUDE.md` (nothing sent, nothing written to Jira, Slack, or Confluence without approval) are followed silently. Do not restate them, and do not end a reply by saying nothing was sent or written. Mention it only when an action was blocked on approval or the PM asks.
- Subagents, `draft-reviewer`, and the hooks in `.cursor/hooks` and `.claude/hooks` exist only in Cursor and Claude Code. Where another harness cannot dispatch a reviewer, do a careful pass against the PM's instructions yourself and say once that no independent reviewer ran.
- Product-checkout implementation or preview workflows (when configured for this workspace) live in `.claude/CLAUDE.local.md`; open that checkout's own `AGENTS.md` and workflow docs before editing or dispatching there.

Subagents are one-directional: dispatch, isolated work, a result comes back. They are not a multi-agent team that assigns work to each other. Use one when a step needs isolation (an unbiased verdict, or a heavy read that should not stay in the main session). Runner behavior, pauses, and execution modes live in `.claude/workflows/_protocol.md`. Standing rules live in `.claude/workflows/_operator-rules.md` — do not restate them here.

| Mechanism | Where | What it is |
|---|---|---|
| **Command** | `.claude/commands/*.md` | What you type. Six thin routers (`/capture`, `/brief`, `/sync`, `/discover`, `/build`, `/report`) plus `/quick-close` and `/todo`. |
| **Workflow** | `.claude/workflows/*.md` | The step text. A router reads one; `workflow-runner` carries it out. |
| **Skill** | `.claude/skills/*/SKILL.md` | Same job, auto-invoked from plain language (see SKILLS.md). `source-scout` finds whether a question could be answered before anyone marks it blocked. It is a skill, not a subagent. |
| **Subagent** | `.claude/agents/*.md` | A separate context window, spawned mid-task. |

| Agent | Kind | Used by |
|---|---|---|
| `workflow-runner` | Runner | The six cluster commands, on the model in `routes.json`. Returns RESULT, PROPOSALS, or QUESTIONS. `inline` skips it. |
| `causal-reviewer`, `instrumentation-reviewer`, `ux-harm-reviewer`, `business-value-reviewer`, `ops-feasibility-reviewer` | Blind review | `/build experiment-package` (each sees only the design). Standard runs 1–2 (`causal-reviewer` + `instrumentation-reviewer`, or the pair matching the main risk); the full five run only in Deep. |
| `results-integrity-reviewer` | Blind review | `/build experiment-analyze` (pre-registered design + raw results only) |
| `eng-feasibility-reviewer`, `design-ux-reviewer`, `data-instrumentation-reviewer`, `business-revenue-reviewer`, `customer-facing-reviewer` | Review, not a hard gate | `/build prd-package`, `/build prototype-build` (Standard runs 1–2 of the five; the full five run only in Deep), and `/discover api-spike` (one pass on the contract). FAIL/CONDITION becomes an anticipated objection. |
| `prd-prototype-reconciler` | Cross-artifact | End of prd-package and prototype-build when the other artifact exists; also `/build prd-prototype-sync`. Reports drift; does not pick a winner. |
| `prd-context-gatherer` | Heavy read | `/discover explore-brief` and `/build prd-package` (check-in brief vs full PRD). Do not invent a second gatherer. |
| `launch-drift-detector` | Heavy read | `/build launch-package` |
| `discovery-source-reader` | Heavy read | `/discover discovery`; also the discovery phase in `/report roadmap-build` and strategy-refresh from scratch. Not a second gatherer. |
| `competitive-capture-agent` | Heavy read | `/discover competitive-scan` (`scripts/web_search.py` first; writes `state/competitive/`). Reused by roadmap-build and strategy-refresh from scratch when no fresh capture exists. |
| `return-window-scanner` | Heavy read | `/brief return-brief` |
| `strategy-synthesizer` | Heavy read | `/report strategy-refresh` (refresh path; not the from-scratch discovery phase) |
| `strategy-red-team-reviewer` | Blind review | `/report strategy-refresh` and `/report roadmap-build` (Standard: one pass). Sees the draft and its cited sources only. Findings become Anticipated objections. Optional single pass on `/report weekly-update` when the PM asks; not the Fast default. |
| `draft-reviewer` | Review, required | Every changed human-facing draft before the PM sees it (`_protocol.md` § Voice check); the Cursor stop hook asks for it. Gets the PM's instructions for the draft verbatim, the template, the audience, and the earlier version. Checks instruction-following as principles across the whole draft, unasked changes, template guidance, and first-pass readability. |
| `final-reviewer` | Final review (Opus) | Once per finished deliverable another person will read, after `draft-reviewer` findings are fixed and the PM's revisions are done (`_protocol.md` § Voice check). Reads the whole set: consistency across files, every instruction applied everywhere, nothing missing or added. Not per draft, not in Fast. |
| `scripts/alt_model.py` | Script | Resolves a non-Claude model family (luna cheap, terra mid, sol high, astra top) to the newest id the gateway or Cursor lists, and sends one prompt to it. Each task takes the cheapest tier that does it: voice check on luna; generic writing, drafts for other readers, prototype design plans on terra; brainstorms on Claude Sonnet (`_protocol.md` § Model routing). `search` runs deep web research on the high tier through Cursor's agent CLI, only when called, with browser, shell, sub-task and MCP tool calls ending the run. `sync-codex` sets Codex's default model to the newest of its family. |
| `external-readiness-reviewer` | Blind review | Publish step in Standard or Deep (`.claude/workflows/_protocol.md`). Sees the rendered file, audience line, and (when provided) the number ledger + source readout for cross-artifact number contradictions. Fast may skip the reviewer; the Publish number-consistency gate and `scripts/check_number_consistency.py` are required in every mode. |
| `code-repo-explorer` | Heavy read | `/discover code-dive`; reused by `/build prototype-build` |
| `todo-worker` | Heavy read | `/todo propose` and `/todo work` (read-only). Returns `[NEEDS INPUT: …]`; the main session asks. |
| `internal-docs-reader` | Heavy read | Alongside another agent for research, wiki, and shared-drive docs: discovery, prd-package, explore-brief, research-plan, strategy-refresh, competitive-scan, research-package, learn-product-flow. Checks `reference/user-research/` first. |

**Plain (no subagent):** `meeting-closeout`, `weekly-update`, `okr-refresh`, `process-inbox`, `rotate-registers`, and `/todo` add/update/done/drop/list. `jira-reconcile` and `learn-product-flow` stay plain overall and dispatch `internal-docs-reader` for one sub-step.

Context pressure is a dispatch signal (`_protocol.md` execution modes). Do not thin a deliverable because the session feels full.

## Task classes — every worker call names one

A call whose model the kit does not decide (no agent file that pins a model, not a routed `workflow-runner`) puts `Task class: <class>` in its prompt. `routes.json` `task_classes` maps the class to its top tier. The model may match or sit below that tier, never above it.

| Class | Tier | Use it for |
|---|---|---|
| `read` | haiku | Reading files or pages and reporting what is in them. |
| `extract` | haiku | Pulling fields, rows or quotes out of a source. |
| `format` | haiku | Reshaping text or tables without changing the content. |
| `bulk-edit` | haiku | The same mechanical edit across many files. |
| `lookup` | haiku | Finding one fact or one location. |
| `code-edit` | sonnet | Writing or changing code, hooks, scripts, config. |
| `test-fix` | sonnet | Running tests and fixing what fails. |
| `draft` | sonnet | Writing a human-facing draft. |
| `review` | sonnet | Checking a draft or a change against its brief. |
| `judgment` | sonnet | A recommendation that weighs tradeoffs. |
| `research` | sonnet | Reading several sources for a cited answer. |
| `architecture` | opus | Structure that many parts depend on. Needs `Opus reason:`. |
| `novel-design` | opus | A design with no precedent in the workspace. Needs `Opus reason:`. |
| `deep-synthesis` | opus | Synthesis across many large sources. Needs `Opus reason:`. |
| `final-review` | opus | The last read of a finished deliverable. Needs `Opus reason:`. |

A missing or unknown class is blocked, and the message lists these classes. A model below the class tier is allowed and logged.

## Dispatch header — paste into every worker prompt that touches an existing artifact

Workers do not see the chat. Any dispatch (router, Task, or ad-hoc) that adds to, updates, or extends an existing file pastes this block verbatim and does not word the ask as "write a new one" or "build the new page":

> Edit `<path>` in place. Keep its design, CSS, markup structure, layout, components, and copy voice; change only the content asked for. A new design, template, or rebuild needs the PM's explicit ask; if the structure cannot hold the new content, stop and return the question. For HTML, run `python3 scripts/check_design_preserved.py <path> --git HEAD` (or `--before <old copy>`) before saving over, committing, or pushing; a FAIL means restore the previous design.

## Keeping this fast — context/token guardrails

**Operator mode only.** Partner mode (`.claude/skills/partner/SKILL.md`) reads its chosen sources in full, in the main session.

- Register files (`registers/*.csv`) grow every week. Default to reading **only recent or relevant rows** (last 60–90 days, or filtered by id or metric) unless the ask is for full history (operator rule 13).
- If a register or state file is large enough that a full read would be wasteful, say so and suggest `/sync rotate-registers`.
- In a long session, `/compact` or `/clear` is available. This workspace has no automatic retrieval over growing files.
- Heavy reads in **operator** work (many discovery sources, a leave window, a code repo, multi-page decks) **dispatch the matching subagent above** so the main session gets a brief, not a skim. Bounded sources (max 12) choose which files; each chosen file still gets a full pass. Do **not** use a heavy-read subagent for partner-mode synthesis — strategy, vision, roadmap, and narrative are written from the source text read in full in the main session, never from a subagent brief.
