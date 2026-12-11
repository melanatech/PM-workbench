# Router protocol — how /capture, /brief, /sync, /discover, /build and /report run a workflow

Standing rules: `.claude/workflows/_operator-rules.md` (operator mode). The numbered rules cited throughout this file live there, not in CLAUDE.md. Companion agents are named in `.claude/CLAUDE.local.md`; the ready-to-paste prompt rule is `_operator-rules.md` § Companion agents.

This file is read by the six cluster commands. It is not a command. The workflow files beside it (`.claude/workflows/<name>.md`) are the original command texts, moved unchanged; `routes.json` lists which cluster owns which workflow and which model it runs on. `prototype-build` is the one workflow that lives as a skill (`.claude/skills/prototype-build/SKILL.md`).

A router has no logic of its own. It picks a workflow, runs the safety steps below, hands the work to the `workflow-runner` subagent on the right model, and relays what comes back. Gates, readiness checks, and approval tiers stay inside the workflow text and in CLAUDE.md. Execution modes are below. Model choice is `.claude/workflows/routes.json`. The router can add a pause but never remove one.

## 0. Pause switch

If `state/PAUSE` exists, stop before doing anything: say "Paused: `state/PAUSE` exists. Delete that file to resume." and append nothing to any register. This applies to every run, attended or not, so a pause really means nothing moves. A run started by a schedule also logs `BLOCKED: paused` to `logs/run-log.csv`.

## 1. Pick the workflow

Do this silently. Do not print "checking routes.json", "reading the protocol", or any other plumbing line — those belong in the model's private thinking, not in chat.

1. Read `.claude/workflows/routes.json` and take the entry for your cluster.
2. If the first word of the input (leading `/` ignored) is one of the cluster's workflow names, that is the workflow and the rest of the input is its arguments. An old command name typed as a slash command inside a request ("run /prd-package on bulk export") means the same thing.
3. Otherwise use the selection rules in the router file **and** `.claude/workflows/_plain-language.md`. Plain language that matches a Choosing / Command-menu phrase **is** a workflow pick — dispatch it; do not improvise a lighter path outside the workflow.
4. If more than one workflow fits, or none does, ask one short question that names the options. Never guess between workflows that write different things.
5. A workflow name that belongs to another cluster: tell me which command owns it (`/build prd-package`, say) and stop.
6. If the input contains the word `inline`, run in inline mode (step 4) instead of dispatching.

## 2. Before running

- Read the workflow file for its execution mode (look for `Execution mode:` near the top; Fast, Standard, or Deep) and its required-input rules. If the line is missing, treat the workflow as **fast**.
- **Deep:** tell me to switch to Claude Code plan mode (Shift+Tab) for the usage estimate and the approval. Print the usage estimate the workflow asks for and wait for a yes. **Standard:** print exactly one line — `Running <workflow> (Standard / <model>)…` — then **dispatch immediately** in the same turn (that line means work is starting, not waiting). **Fast:** dispatch with no preamble.
- If the workflow's own required-input rule says to ask me something before starting (a feature's problem statement, a date range, a file), ask it now, in one batch. Do not dispatch with the answers missing.
- **Cache-first (consequential workflows):** if the workflow synthesizes product/tech/strategy facts (discover/*, build prd|prototype|experiment|launch, report weekly|okr|strategy|roadmap-build|ship-signal|monthly-review, brief meeting-prep|return-brief, sync ripple|context-reconcile|roadmap), require Step 0 `python3 scripts/context_preflight.py --root <live> --topic "<args>"` before gatherer/draft/`repos/` reads. Paste one preflight line in RESULT. Do not dispatch the runner until preflight has been run in this session (or the workflow file embeds that Step 0 for the runner). See rule 26 (operator mode only; partner mode reads in full).
- Write the marker for the run log: `printf '%s' '<cluster>:<workflow>' > state/.run-workflow` (create `state/` if absent). The Stop hook reads it and then removes it. Do not announce that you wrote the marker.
- **Never stop on "ready."** Do not end a turn with "Ready to reprocess," "Ready when you are," "I can run process-inbox next," "Clean — ready," or any equivalent status line that implies the next step is obvious but not started. If the next action is clear (inbox is staged, I said reprocess/reset/go, prep finished), **dispatch or run it in this same turn**. The only allowed stops before work are: Deep yes/no, a required-input question, `state/PAUSE`, or a real ambiguity between workflows.

## 2b. Gather plan

Before the first tool call of a workflow step, list that step's reads. Batch the independent reads in one turn. Sequence only a read that depends on an earlier result. When this session has already read a file, pass the distilled brief to a subagent instead of having it re-read the raw file. Re-reading the same file for a different task is fine: prompt caching makes the repeat cheap, and the purposes differ. No session cache.

`daily-brief`, `weekly-update`, and `jira-reconcile` each open with their own gather list. Other workflows follow this rule even when they do not repeat the list.

## 2c. Job card before a big job (enforced)

A job that writes drafts, plans, PRDs, pages or tickets, or that dispatches more than one subagent, starts with a job card at `state/job-card.md` (template: `reference/templates/job-card.md`). The card is the scope, stated before any write: the job, audience, stop rule, the streams it will write, what it read (the PM's uploads and examples first), the values it must keep (quarters, owners, dates, placements, Done items), and at most three assumptions. Show it to the PM in one short message and put their OK on `approved:`. `.claude/hooks/check_job_card.py` blocks a gated write and a second subagent until the card is complete and approved, and blocks a write outside the card's streams. A page or file the PM said is inaccessible is not tried again. Scheduled runs are exempt: their workflow bounds them.

**Size the card.** `size:` is `work`, `plan` or `small`; a missing size is `work`. A `work` job (long writing or coding, research plus writing, several files or streams, subagents) needs every line, the draft and the checkpoint. A `plan` job writes a plan someone else carries out: it needs job, streams, read, keep and approved, its `draft:` is the plan file, and its checkpoint defaults to 20. Carrying the plan out is a new `work` card with a `plan:` line. A `small` job (one to three files, a one-sentence change, no research) needs job, streams and approved, is shown to the PM as one line ("Small job: X in Y. OK?"), and has no draft or checkpoint gate. A small card still blocks writes outside its streams. It lists at most three streams, never covers a second subagent, and expires two hours after it was written. A job that grows past its size gets a new card; the size is never edited mid-job.

**The main session orchestrates.** The task-class routing and the code job cards are always on. The main-session edit block is opt-in and off by default. Turn it on with the env var `PM_ORCHESTRATOR_ONLY=1` (one chat or one machine), or with `"orchestrator_only": true` in `.claude/workflows/routes.json`. The hook stays registered in every settings profile, so turning it on needs no settings edit.

Edit block (only when on): an Opus main chat only plans and dispatches. It may write job cards, memory and plan files, and the draft of an approved `plan` card, and run read-only shell commands. Everything else goes to a subagent. `enforce_orchestrator.py` blocks the rest. The PM can grant a timed `inline_until` in `state/model-exceptions.json`, and the chat never writes that file.

When the block is off, an Opus main session should still hand big code or writing jobs to subagents. That is guidance, not a hook.

Task-class routing: every subagent call whose model the kit does not decide carries `Task class: <class>` in its prompt, and its model may not be above that class's tier in `routes.json` `task_classes`. An opus-class call also carries `Opus reason: <one sentence why sonnet would not do>`. `enforce_model_routing.py` checks this. It is always on.

Code job cards: code jobs need a job card like draft jobs: `scripts/`, `tests/`, `.claude/hooks/`, `.claude/workflows/`, `.claude/skills/`, `.claude/agents/`, `repos/` and `prototypes/` are gated by `check_job_card.py`. This is always on.

**Show your work as the job runs.** The card also names `draft:`, the one file the PM can open mid-job. After approval, write an outline there before any research. Then work in rounds: read a few things, write what they showed into the draft, read more, revise. Mark each section `[draft]`, `[checked]` or `[open question]`, and keep the PM's feedback in the draft where the next round can see it. Each time the draft changes, send one line: `Draft: [path](path) — what is new (up to 20 words). Feedback useful on: <one question, or none yet>.` Apply any feedback that has arrived before the next round. `checkpoint:` on the card (default 10, 3 to 30, or `off`) is how many read calls may pass without the draft changing; past it `.claude/hooks/gate_checkpoints.py` blocks the next read until the draft is updated. Writing, asking the PM a question and the final reply are never blocked. Between tool calls the only text allowed is a `Draft:`, `Blocked:` or `Question:` line: no "now I'll", "next I'll" or "let me" lines. Set `status: done` when the job ends and `status: paused` when the PM moves on. A subagent that reads and returns findings is exempt; one that writes a deliverable follows the same rounds.

## 2d. Checks have a budget

Two review passes on a draft at most, then report the remaining notes instead of reviewing again (the review cap hook enforces this per file). When the PM says to stop checking and fix, make the fix and run one check at the end. A "done", "fixed", "pushed" or "processed" line in a reply names the check that shows it: the command and its result, the file read back, or the live record. If the check was not run, say "not verified".

## 3. Dispatch

Call the Agent tool with `subagent_type: workflow-runner` and `model:` set to the model for that workflow in `routes.json`. The prompt must contain: the workflow name and its file path, the user's arguments verbatim, today's date, any answers I have already given, and the dispatch header from AGENTS.md when the work touches an existing artifact. Nothing else; the runner reads what it needs.

The runner returns exactly one of:

- **RESULT** — the work is done. Compact: what changed, paths, new or edited rows. Full artifact text only when the user cannot see it any other way (see Compact output below).
- **PROPOSALS** — Tier 2 or Tier 3 items waiting for approval (grouped diffs, Jira changes, anything that changes scope, owner, date or priority, anything to be sent).
- **QUESTIONS** — what it needs from me (CLAUDE.md rule 12), batched, with what it did finish.

**Relay = paste, then stop.** Your entire chat reply is the runner's return text, copied once, unchanged. Do not paraphrase, condense, re-bullet, or "confirm" it. Forbidden after the paste (exact examples from real bad runs): `Done.`, `Agent processed…`, `Registers updated:`, `Key conflicts:`, `Here's what happened`, `Output:`, a second list of the same DEC-/COM-/RISK- IDs, or any other wrap-up that restates RESULT. If RESULT already listed files and register rows, do not list them again under a new heading.

If the runner returned PROPOSALS or QUESTIONS, those sections are already the ask — present them as-is; do not rewrite them into a friendlier summary underneath. The workflow name and model belong as the **last line of RESULT** (the runner writes it); you do not add a second footer.

When I answer, dispatch the runner again with: the same workflow, the original arguments, the runner's previous output, and my answers. The runner continues from its run manifest (`logs/run-manifest-*.md`) and does not redo finished steps. Approvals I give are carried out by the runner on the second dispatch, then it re-reads the record and verifies it (CLAUDE.md rule 1). After two rounds on the same workflow with questions still open, stop and tell me plainly what is blocking. That plain stop is the only time the router writes its own prose instead of pasting the runner.

**Unattended runs** (started by a schedule, or I said I am away): there is nobody to answer. Do not wait and do not guess. Have the runner finish what it can, write what it finished to `outputs/` with the gaps labelled, append `BLOCKED: <what it needed>` to `logs/run-log.csv`, and stop (CLAUDE.md rule 22).

## 4. Inline mode (the fallback)

When I say `inline`, or when the runner cannot be dispatched: read the workflow file and carry it out yourself, in this session, with no runner. Say once at the top which model this session is running on and which one the workflow normally uses, so the cost is visible; if the workflow normally runs on opus and this session is not, offer `/model opus` before starting a Deep or Standard run. Everything else is the same as above.

## 5. Always

- The router never writes to a register, an output or an external system itself; the runner or the inline workflow does, under the same hooks.
- Old workflow names keep working as the first argument, so existing notes, schedules and habits still work with the cluster name in front.
- If `routes.json` or a workflow file is missing or unreadable, say which and stop. Do not reconstruct a workflow from memory.
- Do not add a closing "Done" or a second summary after a successful runner paste. The runner's last line already names the workflow and model.

## 6. Compact output (every workflow)

User-facing chat and durable files omit empty work. The checks in the workflow still run.

### 6a. Provenance vs equivalence (CLAUDE.md rule 23)

Citing a file as an **input** ("I used the 10-05 digest + the archive transcript") is fine. Claiming the **chat reply is the same as** that file is not, unless claim-checked or written this turn. Digests compress; ad-hoc answers expand. If you answered from a richer source than the linked digest, say so in one line. Never use "yes, it's all captured" as a topic checklist (keywords present) — that is how users open a file and find a thinner story than the chat.

**Provenance tags (CLAUDE.md rule 4):** in analytical RESULT prose, mark unverified claims `[hypothesis: …]` and unsourced model-knowledge claims `[external::training]`. Hypotheses that remain after the run → append to `reference/context/assumptions-and-open-questions.md`. Tags are not evidence.

### 6b. User-injected context (CLAUDE.md rule 24)

Applies outside capture workflows too (including after meeting-prep or "what happened on…"). One scenario: the PM literally says to remember something. The rule is at the top of `reference/context/pm-brain.md`. Write the line where it belongs (how the PM thinks: `pm-brain.md`; a product fact or decision: `settled-facts.md`; a process rule: `workflow-notes.md`, all in `reference/context/`) and update every current-state register row that still states the old fact, in the same turn. Do not ask whether she wants it remembered. One line: "Updated RISK-010, COM-010, TODO-022: …". Anything she did not say to remember is not this scenario (see `_fan-out.md` Rule 24). Replace the stale wording and record the previous wording and date in the existing note, or the supersession column CONNECTIONS.md already names; use a superseded status when the register has one. Do not delete rows or add a column. History registers append a superseding row; do not rewrite them. Later drafts cite the current wording only. A sentence the PM just said resolves a conflict (rule 8). Tier 3 still covers a date, scope, owner, or commitment the model would be inventing, and anything sent or any customer contact. When she said to remember it, write it in that turn. When she did not, leave it out of pm-brain.

- **Silent when empty:** no assumptions stated, no prior-decision change, no Jira/tickets, no drafts, no new register rows, "nothing excluded for relevance," unconfigured access paths. Write those only when they are a finding (a conflict, a missing owner, a ticket that disagrees) or a decision for me. **Exception:** if capture/meeting named PM-scoped product work and `initiatives.csv` has no matching row, that is a finding — seed the INIT- row (do not stay silent because the register was empty).
- **Do not narrate plumbing.** Do not explain that the kit clone has no live `.claude` data, that the Stop hook will write the run log, that "the run log row comes from the Stop hook," that you are about to read `routes.json`, or that you skipped a duplicate row — unless the project folder is wrong and work would land in the wrong place. Router setup and run-log bookkeeping stay in thinking; chat gets only the Standard one-liner (when applicable), then the runner's RESULT/PROPOSALS/QUESTIONS pasted once.
- **Do not announce readiness and wait.** "Ready to reprocess" / "Clean, ready" / "I can run X next" without starting X in the same turn is a protocol failure. Prep that enables a clear next workflow must continue into that workflow immediately (Fast/Standard) unless Deep needs a yes or a required input is missing.
- **Every existing path is a clickable link.** Any file or folder that exists under the live root must appear as `[path](path)` (workspace-relative; folders keep a trailing slash). Never leave a bare or backtick-only path for something that exists. Exceptions: fenced code blocks, shell commands, paths that do not exist yet, globs. Show each new artifact **once** with its link, then the content (or key sections). Do **not** use `file://` or bare absolute `/Users/...` paths. RESULT does not reprint it, and the router does not add "here's what happened" or "Done. Agent processed…".
- **Name resolution.** When the PM names a surface ("events digest", "weekly scorecard"), check `reference/context/workspace-aliases.md` then `context_preflight --topic "…"`. Do not guess.
- **No RESULT + Done pair.** A successful run is one message. If you catch yourself about to write a confirmation under the runner paste, delete it.
- **Re-runs.** If the meeting or input was already closed out, say that in a few lines, name the existing IDs, and go to PROPOSALS. Do not recap every empty checklist item.

## Execution modes

Usage is finite. A half-finished PRD that hits a limit is worse than a simpler run that completes. Every workflow runs in one mode. The declaration lives in the workflow body (`Execution mode: fast|standard|deep`) — frontmatter is stripped before the prompt reaches the model — and the PM can override inline ("run this in fast mode").

| Mode | For | Behavior |
|---|---|---|
| **Fast** | meetings, tracker hygiene, weekly updates, quick-close, ordinary discovery/OKR | one pass, no parallel reviewers, bounded source set, cheapest model that fits |
| **Standard** | most PRDs, research synthesis, launch packages, roadmap updates | context assembler + at most 1–2 relevant reviews, not the full panel |
| **Deep** | major strategy, high-stakes causal experiments, exec planning | parallel analysis, but only after printing a usage estimate and asking to proceed |

Governing rules for every mode:

- **Bounded sources.** Default max 12 source files per assembly. If more are relevant, report what was included and excluded and offer to widen. Bounded sources choose which files; they are not a license to skim the ones selected. (Operator mode only; partner mode reads in full.)
- **No context shortchanging.** Feeling context-constrained is not a reason to shallow-process or replace a full pass with a thinner summary. Dispatch the matching heavy-read subagent (AGENTS.md). Forbidden: "Given context constraints, I'll efficiently…", "too long so I'll only capture the vision", "selectively update existing initiatives" when the workflow asked for complete reconciliation.
- **No faux pauses.** "Ready to reprocess" / "About to run" / "I can do X next" without starting X in the same turn is not a mode. Fast and Standard continue; only Deep waits for an explicit yes (or a required-input question).
- **Bounded reviewers.** Fast = 0, Standard = 1–2, Deep = up to the full panel. Never invoke parallel reviewers in Fast or Standard.
- **Resumable manifest.** Any multi-step or multi-agent workflow writes `logs/run-manifest-[date-cmd].md` as it goes. If interrupted, re-running reads the manifest and continues.
- **Output index.** When a turn writes or cites four or more files under `outputs/`, the closing reply includes the heading `## Output index` and every path, each a Markdown link. A link to one report file is not the index.
- **Quiet batch.** While subagents are in flight, do not narrate each completion, timer, or "still running." One line is allowed when the finished set changes: `Batch: N of M on disk.` The next substantive reply is the Output index.
- **No play-by-play.** The reply is the answer or the artifact. Do not narrate what was looked at, read, reviewed, or the steps taken. Rule 18 stays one line, and only when the source choice was real. This is every mode, not only a product brief.
- **No auto-revise loops.** A workflow proposes; it does not silently re-run itself to improve the output. Revision is the PM's call.
- **Compact fallback.** Only when usage or API budget is actually low, not because a document is long. Then finish with no extra agents, and say so. Prefer a heavy-read subagent before compact fallback.

## Shared briefs: digest first

A brief or plan that more than one agent reads (a `_shared-brief.md`, a consolidated PLAN, a wave brief) goes through `python3 scripts/file_digest.py <file>` once, and each dispatch prompt names the `.digest.md` and the line range the agent needs, not the whole file. The agent opens the full file only for those lines. Regenerate the digest after the source changes (`--check` says when it is stale). `python3 scripts/file_digest.py --list-big outputs` lists files over 40 KB with no digest.

## Model routing

`.claude/workflows/routes.json` is the single source of truth for which model each workflow runs on. Change a model there, not in the workflow file. `/quick-close` and `/todo` are their own commands.

- **Haiku** — `/quick-close`, `/todo`, and the workflows `get-started`, `daily-brief`, `rotate-registers`, `workbench-health`. `/todo propose`, `/todo work`, `/todo plan`, `/todo dispatch`, and `/todo reconcile` hand judgment to the sonnet `todo-worker`.
- **Sonnet** — day-to-day default (meetings, tracker hygiene, discovery, OKRs, updates, prototypes, launches). `roadmap-build` is sonnet here.
- **Opus** — `prd-package`, `strategy-refresh`, `experiment-package`. A Deep run of `roadmap-build` dispatches the runner on opus after the usage estimate and a yes. Leave that workflow's `routes.json` entry on sonnet.

Model routing is enforced, not advised. `.claude/hooks/enforce_model_routing.py` blocks any Agent call that names no model, uses `fork`, asks for a fable or mythos model, or asks for Opus without a routed reason. The block message carries a cost estimate. Take it to the PM, wait for a yes, then write a timed `opus_until` to `state/model-exceptions.json`. Use `haiku` for reading, extracting and bulk writing, and `sonnet` for judgment and drafting. Full opus fan-out is allowed once the PM has said yes. There is no cap on parallel agents.

**Non-Claude models, by family and tier.** `routes.json` `alt_models` names families, never version numbers: luna cheap, terra mid, sol high, astra top. `scripts/alt_model.py` resolves a family to the newest id the gateway or Cursor lists. Each task takes the cheapest tier that does it: the voice check runs on luna; pure multi-document synthesis (agree, conflict, newest wins, cited) runs on sol (`gpt-6.2-sol` at the time of writing; `--task synthesis`); generic writing that maps to no named workflow, any draft a person outside the workbench will read (human-facing or external-review), prototype design plans run on terra. Brainstorms run on Claude Sonnet, which wrote the most useful ideas in a side-by-side (`alt_model.py ask --task brainstorm` runs it through `claude -p`). Astra is priced above Opus and runs only when the PM asks for it by name, and a task moves up a tier only after a side-by-side on that task. Call `python3 scripts/alt_model.py ask --task <task> --prompt-file <file>` (tasks: `generic-writing`, `human-facing-draft`, `external-review-draft`, `prototype-design-plan`, `brainstorm`, `voice-check`, `synthesis`). The default is the best choice when the environment lists it; not every environment does, so `alt_model.py` walks an ordered fallback chain from `routes.json` `alt_models.fallbacks` and says on stderr which model answered: synthesis goes sol, then terra, then Claude sonnet; drafts and design plans go terra, then Claude sonnet; the voice check goes luna, then Claude haiku. `--no-fallback` stops at the first choice. The suite names a model per task and does not use a gateway `auto` or `auto-*` router, because a 230-run side-by-side (December 2026) found them unauditable and more likely to skip workflow gates; the evidence is `reference/model-routing-evidence.md`, and `python3 scripts/alt_model.py why-not-auto` prints the summary. Web research has its own lane on the high tier (`web-search`): `python3 scripts/alt_model.py search "<question>" ["<question 2>" ...] [--out state/web-search/<date>-<slug>.md]` runs each question on the newest high-tier OpenAI model through Cursor's agent CLI, which has its own web search and page fetch. Use it when a question needs depth: several sources, vendor documentation, dated facts. Claude Code's native WebSearch stays the default for a quick lookup, and nothing reroutes it. The run is read-only in an empty temp directory and is killed the moment it starts a shell, sub-task, browser or MCP tool, so it cannot open tabs; it is also stopped at 300 seconds. A question naming an email address, a register id or a ticket key from the systems map is refused: rephrase it with public terms. Exit 2 means the engine is unavailable, was stopped, or timed out: use native WebSearch and say so and use the reply as the draft or the judgment. Exit 2 means that model was unavailable: write it on Sonnet instead and say so. Only the voice check calls it by itself (`check_voice.py`; set `VOICE_CHECK_ALT=0` or `VOICE_CHECK_MODEL` to skip it). For the rest this is an instruction, not a hook. Named workflows (registers, Jira, metrics) stay on their `routes.json` Claude model, and a Claude Code subagent never takes a non-Claude model.

A router adds a pause, never removes one. Standard prints one line then dispatches. Deep prints a usage estimate and waits. Say `inline` to run the workflow in the current session. `/model` is a session command for the PM; the agent does not switch its own model mid-response.

## Rule 18 — context used and excluded

Report context used and excluded in one line, only when it is a real choice. Workflows that assemble from many sources (PRD packages, strategy refreshes, launch drift checks) end gathering with one line: what was included ("8 of 23 evidence records, DEC-014/015, code findings") and what was deliberately excluded ("15 low-relevance records, archived drafts"). Skip the line when the source set is obvious (a single meeting file, a named ticket). Do not list empty registers, unconfigured systems, or "nothing was excluded for relevance."

## Rule 19 — log every workflow run

Append one line to `logs/run-log.csv` (timestamp, workflow, approx_duration, success, one-line note). The Stop hook usually writes this; do it in chat only when the row is missing. Never narrate "the run log comes from the Stop hook" or similar plumbing in RESULT.

## Rule 20 — clickable workspace paths

Every existing workspace path is a clickable Markdown link. Any file or folder that exists under the live root — created this turn, an older artifact, a register, or `inbox/documents/` — must appear as `[path](path)` (workspace-relative). Folders keep a trailing slash: `[inbox/documents/](inbox/documents/)`. Never leave a bare or backtick-only path when the target exists. Exceptions: inside fenced code blocks and shell commands; paths that do not exist yet (say so); glob patterns. Hrefs must not use `file://` or absolute `/Users/...` (the client resolves relative paths under the first workspace folder). The live workspace must be that first folder. After creating or updating a file, show the link **once**, then the content (or key sections). Cluster routers paste the `workflow-runner` return **once** and stop — never RESULT, then "Done. Agent processed…", then a second recap. Omit empty negatives. The Write/Edit hook blocks unlinked paths in written `.md` files. The Stop hook only warns about unlinked paths in chat and does not ask for another reply.

## Rule 23 — chat answer is not the durable file

A chat answer is not the durable file. Full rule: `.claude/workflows/_fan-out.md` (Rule 23).

## Rule 24 — user-injected context after freeform chat

The scenario is the PM literally saying to remember something. Anything else stays out of pm-brain. Full rule: `.claude/workflows/_fan-out.md` (Rule 24). The rule is at the top of `reference/context/pm-brain.md`.

## Context dependencies

A workflow that needs living context declares it under the execution-mode line:

`Context dependencies: soft: <ids> | hard: <ids or none>`

Ids are the `id` column in `reference/context/_manifest.md`. Before gathering, run `python3 scripts/context_health.py --root <live> --ids <those ids>`.

- **Soft gap** (missing, template-empty, or stale): derive what you can and label it. Priorities, when `current-priorities` is empty, may be drafted from open initiatives plus key-result names in `kr-metric-map.md` when that file is filled. Label the draft "derived, not stated priorities" and ask the PM to confirm. Ask two or three questions instead when a derivation would invent a fact. Do not hard-block. Do not present the derivation as something the PM stated.
- **Hard gap:** ask the short batch before the artifact is treated as complete. An unattended run marks that section incomplete and appends `BLOCKED:` (rule 22). Still do not invent.
- The health script exits 0 when the root exists. A gap is a notice, not a failed command.

## Audience and formats

A deliverable keeps one internal source. Published copies carry frontmatter the hooks read:

```
audience: internal|external
formats: [md, html, docx, confluence, slack]
```

`audience` is who the copy is for. `reference/context/audiences.md` (manifest id `audiences`) says which systems that audience can open. `scripts/publish.py` turns a citation into a link only when the matching row lists the system (tracker or jira, wiki or confluence, slack, dashboard). A missing file, or one still marked `status: template`, grants no links: the citation stays plain text. Do not invent audience rows.

Workflow defaults:

| Workflow | audience | formats | External version |
|---|---|---|---|
| weekly-update | internal | md, slack | always, for those formats |
| launch-package (customer-facing docs) | external | docx, confluence | always, for those docs |
| strategy-refresh | internal | md | only when the PM asks |
| explore-brief | internal | md | only when the PM asks |
| roadmap-build | internal | md | only when the PM asks |

`roadmap-build` is `.claude/workflows/roadmap-build.md`. Its Publish step points at the section below. Do not invent a second procedure.

## Checks by output kind

Which checks a file gets depends on what it is and who reads it, not on its folder. `.claude/output-kinds.json` lists the kinds (leadership update, strategy doc, PRD, Jira draft, comment on another owner's item, Confluence body, Slack message, support doc, handoff, public cut, readout, team plan, shared page, working board, change plan, working notes, sidecar, query result, machine file, stale copy) and the checks each one gets. Workspace-specific patterns go in `reference/context/output-kinds.local.json`. `python3 scripts/output_kinds.py classify <path>` names a file's kind and checks. A workflow names the kind it writes. It does not list checks.

Both editors run the checks from the table with the same code: the Cursor hooks in `.cursor/hooks/`, and in Claude Code `.claude/hooks/output_gates.py` (after each write, after a draft-reviewer task, and at stop). The checks:

- **review**: `draft-reviewer` (§ Voice check).
- **numbers**: the number gate (§ Publish). `required` means the kind needs a ledger once it has numbers; `if_ledger` means the gate runs only when a ledger exists.
- **claims**: people and absence claims cite a source. `inline` means in the sentence. `sidecar` means in the sentence, the number ledger, or the `.sources.md` next to the file. Leadership updates and strategy docs use `sidecar`, so the reader sees no citations.
- **product_rules**: the standing rules in `reference/context/product-rules.json`.
- **labels**: no register ids, workspace paths, or internal tags.
- **design_preserved**: an existing page keeps its design. **impeccable**: the Impeccable craft pass when building or restyling. **guardrails**: the company design-system guardrails check, for prototypes and customer UI only, not working boards.
- **result_real**: a saved query result is not an error, a setup log, or all zeros.
- **ownership** and **approval** are judgment rules: comment on another owner's item and never rewrite it; nothing is posted or sent without the PM's yes.

A file that matches no kind is checked as a human-facing doc and the hook warns; add a pattern for it. Stale copies (`.pre-*`, `* copy.*`, `-backup/`, a first line of SUPERSEDED) get no checks: `python3 scripts/output_kinds.py stale --move` moves them to `archive/` at the same path and repoints links to them.

## Voice check

Before the PM sees a human-facing draft, an AI reviewer judges it: the `draft-reviewer` subagent (Sonnet), once per changed file; dispatch one per file in parallel. For a finished deliverable another person will read (PRD, roadmap or Jira plan, Confluence page, leadership update, strategy memo), after those findings are fixed and the PM's revisions are done, dispatch `final-reviewer` (Opus) once over the whole set. It is not run per draft, not before revisions settle, and not in Fast. Give it the file, the earlier version when you kept one, every instruction the PM gave about the draft in this chat (verbatim, oldest first), the template or workflow it follows, and the audience. It checks that each instruction holds as a principle everywhere it applies, that nothing unasked was added or changed, that the template's own guidance is followed, and that each line reads easily on the first pass for that reader. Fix each finding that holds, and in the reply name any you did not apply. The Cursor stop hook requires the review for every changed file whose output kind has `review` (§ Checks by output kind). `python3 scripts/check_voice.py` runs the same readability judgment through the CLI when it can; its phrase list only produces hints for the judge and never fails a draft. Design-preserved and number-consistency do not judge prose.

## Publish

Run this after the internal draft is saved. The internal file stays the source of record. Do not overwrite it.

**External copy voice (with the language ban, not instead of it).** Slack, Jira, Confluence, team HTML, and decks written for teammates must sound like a person on the team talking: specific, spoken, worth reading. Not an outline with bold labels, not a memo template, and not "Key takeaways / Action items / Takeaways / Actions" unless the PM asked for that shape. No "treat as", no em dashes used as a tic, no "It's not X, it's Y" contrast framing. Contractions are fine. Mix short sentences with the occasional longer one. When you draft or rewrite an external artifact (including before `publish.py`), put this voice rule in the writing instructions next to the ban on register ids, workspace paths, and internal tags. Voice check: § Voice check. For a team Slack share of a readout, follow the team-share example in `reference/context/writing-style.md` if it has one.

1. Leave register ids, workspace paths, and internal tags in the internal draft. They are how the workspace stays traceable.
2. **Number-consistency gate (every mode, including Fast — not skippable).** For any external artifact that carries numbers (HTML readout, Slack draft, Jira draft, deck, Confluence draft, or a share cut from a readout): build or update a number ledger next to the source readout as `outputs/.../<artifact-stem>-number-ledger.md` (internal; workbench terms fine). Every number in the share artifact and its source readout must trace to a saved result; the same population must be labeled the same everywhere; any two numbers a reader could compare (same window, similar wording) must be explicitly distinguished where they sit near each other; each ratio’s denominator must be named; session-replay counts must not be mixed with lake counts without saying which is which. List saved-result paths under `## Gate sources` in the ledger; run `python3 scripts/check_number_consistency.py --ledger <ledger.md> <artifact> [<artifact> ...]` before calling the pack ready (hooks use the same `--ledger`-only form; optional `--source` still appends). The script fails on untraced numbers and prints each number with context for the agent population pass — it does not replace that pass. Check the share message against its source readout. The artifact is not “ready” and must not be called ready until this gate passes. Do not tell the PM an artifact is ready, and do not send them a “checking now” message about a number in something they may already have shared, when this gate was not run. Run the gate before presenting the draft. When the gate fails, add `--mark-not-ready` (or run `python3 scripts/share_guard.py mark-not-ready <file> --reason "<what failed>"`): the file's first line becomes "NOT READY TO SHARE: <reason>", and `publish.py` refuses it until the check passes and `python3 scripts/share_guard.py clear-not-ready <file>` removes the line. A failed readiness review in step 5 gets the same line. When the gate passes, run `python3 scripts/share_guard.py receipts <file> --ledger <ledger.md>`: it writes the source files' hashes at the top, and `share_guard.py verify <file>` later says whether any source changed since.
3. Run `python3 scripts/publish.py <draft> --root <live>`. The script reads registers and writes a neutralized copy for each requested format under `outputs/external/`, plus a `<draft>.sources.md` sidecar next to the internal draft (id to neutral label). Workspace aliases are classified by how an outside reader should meet the phrase, not banned as a set. In `reference/context/workspace-aliases.md`, `external_treatment` is `internal_only` (block the publish), `expand` (replace the phrase with `external_value`), `preserve` (leave a phrase the audience already understands), or `neutralize` (replace a workspace or process label with the neutral description in `external_value`). An empty treatment, or a row still on the old three-column table, blocks publishing until that alias is classified. The error names the alias and the classification it needs.
4. A workspace label becomes a short footnote and a closing Sources line. A meeting row becomes the meeting name and date plus "(meeting notes)". An uploaded file becomes "Uploaded document:" and the file name. A tracker item becomes "Jira" plus the issue key, linked only when this audience has the tracker. A wiki row becomes "Confluence:" plus the page title, linked only when this audience has the wiki. A chat row becomes "Slack" plus the channel and date. A metric becomes "Internal dashboard:" plus the name and as-of date. A workspace path becomes the document title or the file name. A `[hypothesis]` tag becomes inline wording such as "unverified" or "early signal". An id that is not in a register fails the command. `[NEEDS INPUT]` stops publishing until it is resolved: the script writes nothing.
5. Reviewer: in Standard or Deep, dispatch `external-readiness-reviewer` once with the rendered share file, the single audience line, the number ledger path, and the source readout path (when the share was cut from a readout). Voice/jargon stay on the rendered file; also check cross-artifact number contradictions against the ledger and readout (same digit, conflicting population or window; nearby comparable counts undistinguished). It still does not open registers. Fast: the reviewer remains optional, but step 2’s number gate and script are required in Fast. Escalate that reviewer to sonnet only when the PM asks. When the reviewer finds a blocking problem you cannot fix on the spot, run `share_guard.py mark-not-ready` on the share file with the finding as the reason.
6. Confluence storage-format XML and Slack mrkdwn are local drafts. Creating a wiki page or sending a chat message is Tier 3: wait for an explicit yes, then re-read the record and verify it. Do not call a wiki create API or a chat send API from Publish.

Customer-facing launch docs use the external formats in the table. Strategy, explore-brief, and roadmap-build stay on internal markdown until the PM asks for an external version; then run steps 2–6 for the formats they name.
