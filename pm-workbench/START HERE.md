# START HERE — PM Workbench

PM Workbench is a set of Claude Code prompts, local scripts, and operating
guidance for capturing inputs, maintaining registers, and drafting work
products. The included command files are scaffolding; they do not connect to
company tools or prove that a workflow is reliable. Start with the fictional
fixture below, then use pasted or exported material until any real access path
has been approved and tested. See the readiness table before relying on a
workflow.

## First run: create a live folder, then verify with fictional data

Do **not** put real captures into the git clone. Create a non-git live workspace
first (details and troubleshooting in [NEW-USER-SETUP.md](NEW-USER-SETUP.md)).

**Prefer Claude:** open this kit folder in Claude Code / Cursor and say
**"how do I get started"** (or `/brief get-started`). The agent runs the bootstrap
for you, then tells you to reopen `~/pm-live`.

**Or run it yourself** from the repository root:

```
python3 pm-workbench/scripts/create_live_workspace.py ~/pm-live
# contributors who will edit kit files: add --dev-links
```

Open `~/pm-live` in Claude Code. Keep the git clone for kit fixes only.
Say **"fill my context"** (or `/brief context-setup`) to draft living context from
what you already have. Identity stays in `.claude/CLAUDE.local.md`.

The Lumenly fixture is fictional. Keep it separate from real work: this command
creates a code-only copy in the path you choose, loads the fixture there, and
leaves the source workbench unchanged.
```
python3 scripts/load_fixture.py lumenly --isolate /tmp/pm-workbench-lumenly
cd /tmp/pm-workbench-lumenly
```
Open that isolated folder in Claude Code, then run:
```
/capture meeting-closeout inbox/meetings/2026-07-14-roadmap-review.txt
python3 scripts/check_run.py
```
`fixtures/lumenly/README.md` describes expected results. To discard the test,
remove only the isolated directory after checking its exact path. The checker
is a local heuristic, not proof that every fact is correct; its coverage and
limits are documented in `scripts/check_run.py`. Do not load the fixture into
`~/pm-live`.

To exercise the safety checks without Claude Code or any external account:
```
python3 -m unittest discover -s tests -v
```

## What is ready, configurable, and still a stub

| Status | What this means |
|---|---|
| **Ready to try locally** | `scripts/load_fixture.py`, `scripts/check_run.py`, and the safety tests are runnable local tools. `/quick-close` and `/capture meeting-closeout` are prompts for pasted notes or local files; they still require Claude Code and have not been verified end-to-end against a real workspace. The other command prompts and `prototype-build` skill are present, but many depend on populated data or external sources. |
| **Needs your configuration** | Real company context, templates, saved views, browser access, and scheduled runs require your tools, URLs, permissions, and policy review. Nothing here is connected to a real company system by default. Browser paths described in SETUP.md are options to test, not verified integrations. |
| **Requires an approved destination** | `scripts/snapshot-state.sh` creates a local copy only after `PM_STATE_BACKUP` is set to an approved, access-controlled, non-Git location. `scripts/restore-state.sh` previews and restores missing files from an explicitly selected snapshot without replacing differing records. Neither script encrypts or uploads the snapshot. See `STATE-BACKUP.md` for the recovery flow. |
| **Known script stubs** | `scripts/log_metrics.py` still exits as a stub (append metric rows by hand). `scripts/render_template.py` writes HTML and Word (`.docx`) with the standard library; Excel and PowerPoint still exit with a message. `scripts/extract_document.sh` extracts .txt/.md/.csv, Word/RTF/HTML via `textutil`, PDF via `pdftotext` or PDFKit, and Excel `.xlsx`/`.xlsm` — on exit 2/3, re-export or paste. |
| **Not yet verified** | Browser reads, hook behavior in your Claude Code version, scheduled runs, and any external-system write path. Do not treat examples or allow-lists as evidence that an integration works or is approved. |

`Run PM Workflow.command` and scheduling are optional. Desktop-app capture
(Slack, Mail, Notes): from `~/pm-live` run
`bash scripts/install_clipboard_service.sh`, enable **Send to PM Workbench**
under System Settings → Keyboard → Keyboard Shortcuts → Services, then
select text → right-click → Services. Writes into the live `inbox/`
(via `~/.pm-workbench/live-root`), not the git kit. See SETUP.md.

## Files to read, in order
1. **NEW-USER-SETUP.md** — the single setup path: create `~/pm-live`, preflight, optional plugins, fixture, first capture, troubleshooting
2. **SETUP.md** — integrations reference only (browser, hooks, templates), after the live folder exists
3. **CLAUDE.md** — standing rules; personal details go in the ignored `.claude/CLAUDE.local.md`
4. **SCHEDULING.md** — after 2-3 manual cycles per workflow
5. **SKILLS.md** — the later upgrade path
6. **AGENTS.md** — subagent index and context-size guardrails
7. **`.claude/workflows/_plain-language.md`** — command menu and how everyday phrasing maps to workflows
8. **CONNECTIONS.md** — file map, register schemas, and what every command feeds
9. **SOURCE-POLICY.md** — claim ladder: who wins when the tracker, wiki, chat, and code disagree
10. **EVOLVING.md** + **BACKLOG.md** — read before adding or changing anything; the system's own changelog and friction log

## Using the prompt kit
Open the folder in a Claude Code-supported environment after verifying that
your installed version recognizes the project's `.claude/commands/` (eight commands; the workflow texts they route to are in `.claude/workflows/`) and
settings. Cursor is one possible interface; its extension and command behavior
are not verified by this kit. Review proposed local changes before using them.

Also available:
- **"Run PM Workflow.command"** — optional; verify on your OS before relying on it.
- **Clipboard from Slack/desktop apps** — macOS: `bash scripts/install_clipboard_service.sh`, then right-click → Services → **Send to PM Workbench**. Windows: copy, then `python scripts/capture_clipboard.py --gui` (no selected-text Services). `Capture Clipboard.command` is macOS fallback only.
- **Scheduled runs** — an optional future setup. Scheduling is not configured or verified; see `SCHEDULING.md` and BACKLOG.md before considering it.

## Every duty → its workflow
The six cluster commands (`/capture`, `/brief`, `/sync`, `/discover`, `/build`, `/report`) take the workflow name as their first word; `/quick-close` and `/todo` stand alone. The cluster table and command menu are in `.claude/workflows/_plain-language.md`.

| Duty | Workflow(s) |
|---|---|
| Learning platform/flows/data | `/discover learn-product-flow` + `/discover code-dive` |
| Prove an integration works before eng scopes a sprint | `/discover api-spike` (contract from code or docs → stub → product flow run against it → verdict that says which evidence level it reached; a sandbox call only with your approval) |
| Discovery → documented strategy input | `/discover discovery` (chat/support/behavior-analytics + user research docs, in parallel) |
| Finding & recruiting users | `/discover research-plan` (dashboards/behavior analytics/Jira + existing persona/research docs — produces criteria and questions, never a list of people) |
| Pre-PRD product / check-in brief | `/discover explore-brief` (same `prd-context-gatherer` → problem frame → options → `drafts/…-product-brief.md`; not a full PRD) |
| PRDs + leadership/tech buy-in | `/build prd-package` (grounded context → readiness gate → draft → bounded stakeholder pre-review: 1–2 angles in Standard, all five in Deep → prototype reconciliation) |
| Prototypes + testing | `/build prototype-build` (same bounded review + real browser QA + PRD reconciliation) + `/discover research-package`; `/build prd-prototype-sync` anytime the two need a manual re-check |
| OKR gathering/monitoring/reporting | `/report okr-refresh` (logs already-calculated values from dashboards or dated internal docs — never recomputes a metric itself) |
| Docs, release notes, launch coordination | `/build launch-package` (drift report first, then all audience docs) |
| Experiments | `/build experiment-package` (adversarial gate) + `/build experiment-analyze` |
| Post-ship release measurement (did it move?) | `/report ship-signal` (one stage per pass; data-request GATE; verdicts MOVED/FLAT/INCONCLUSIVE/DATA GAP) |
| Meeting summaries | `/capture meeting-closeout` (feeds the registers — the keystone habit) |
| Run things on a schedule or leave a session watching the inbox | `SCHEDULING.md` (cron/launchd/Task Scheduler through `scripts/run_scheduled.py`, or `/loop` with `.claude/loop.md`; `state/PAUSE` stops everything) |
| My own to-dos (add, update, finish, drop, list; propose from the inbox; draft the outreach; `sweep`) | `/todo` (`registers/todos.csv`; `propose` and `work` use the `todo-worker` subagent) |
| Competitive intelligence | `/discover competitive-scan` (dated diffs, monthly) |
| Weekly leadership updates | `/report weekly-update` (generated from registers) |
| Strategy/innovation/revenue docs | `/report strategy-refresh` (Standard by default; from scratch uses the discovery phase and `product-strategy-memo-template.md`; a refresh still starts with the change report) |
| Roadmap from scratch | `/report roadmap-build` (discovery first; Now / Next / Later; no invented dates). A change to an existing roadmap is `/sync roadmap-update` |
| Fill living context | `/brief context-setup` (week one; draft first, promote after you accept) |
| Week one back | `/brief return-brief` (one-time) |
| Is the system itself working for me | `/report workbench-health` (reads the run log; proposes pruning) |
| Is it helping: fewer dropped balls, better decisions | `/report monthly-review` (monthly; scheduled; first snapshot starts a 21-day baseline) |

## Before using real data

The command files are workflow prompts, not tested integrations. Read
`CLAUDE.md`; add only information approved for this repository. It is
version-controlled. Keep sensitive local context in the ignored
`.claude/CLAUDE.local.md` file. Use pasted or exported material until each
external read path has been tested and approved. A prompt may ask
for missing information, but that does not make its browser, dashboard,
document-extraction, metric-logging, or scheduled path operational. Use
`BACKLOG.md` for known gaps and unverified behavior. Do not schedule workflows
until they have completed several reviewed manual runs on approved sources.

## Evidence and run logging
The `log_run.py` hook is configured to append a run-log row, but hooks fail open
and are not verified in your Claude Code installation. Check `logs/run-log.csv`
after a run; if the row is missing, log it manually or investigate the hook.
Use `outputs/receipts.md` only if useful for recording outcomes and review
effort; do not treat incomplete logs as measured reliability or time saved.

## Operating policy and limits
The intended policy is to require approval before external writes, avoid editing
raw captures, and cite sources. These are instructions, not technical
guarantees; verify the effective settings and review actions. Browser reads,
scheduled runs, metric logging, and document extraction are not verified
integrations. The checker and hooks are fallible and may fail open.
