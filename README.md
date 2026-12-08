# PM Workbench

An AI-assisted product management toolkit and interactive course for turning
meetings, evidence, and decisions into traceable work—not just more documents.

**[Take the course](https://melanatech.github.io/PM-workbench/)** ·
**[Read the essay](https://melanatech.github.io/PM-workbench/blog/ai-system-worked/)** ·
**[Start with the toolkit](pm-workbench/START%20HERE.md)** ·
**[New-user setup](pm-workbench/NEW-USER-SETUP.md)**

## What this project is

PM Workbench is for product managers who need to keep source material, decisions,
commitments, risks, and deliverables consistent as work changes.

This repository contains two related but separate experiences:

| Experience | Use it for | What it does |
| --- | --- | --- |
| **Browser course** | Learn and practice without installing anything | Simulates workflows using the fictional Lumenly workspace, inspectable sources, outputs, and exercises. |
| **Claude Code toolkit** | Adapt the workflows to your own approved workspace | Provides command prompts, review agents, local scripts, templates, and operating guidance. It requires your own configuration and review. |

**Course actions are simulations.** They do not run Claude Code, access your
computer, or connect to Jira, Slack, dashboards, or other company systems. The
toolkit is not a preconfigured integration platform, and its prompts are not
proof that a workflow is reliable.

## Choose your starting point

### 1. Learn in the browser

Open the **[interactive course](https://melanatech.github.io/PM-workbench/)**.
No installation or company-system access is needed.

For the story behind the project, read
**[The AI System Worked Until I Took Myself Out of It](https://melanatech.github.io/PM-workbench/blog/ai-system-worked/)**.

### 2. Try the toolkit with fictional data

Start with a disposable workspace before using real material. For the full
first-run path (live folder + fixture + troubleshooting), see
[NEW-USER-SETUP](pm-workbench/NEW-USER-SETUP.md).

**Prerequisites**

- A local clone or downloaded copy of this repository.
- Python 3 for the helper scripts and safety tests; those use the standard library
  and require no additional Python packages.
- Claude Code for running the command prompts. Verify that your installed
  version recognizes the workbench's `.claude/commands/` and settings.
  Open the live workspace or isolate folder in Claude Code—not only the git root.

If you have Git installed, get a local copy with:

```sh
git clone https://github.com/melanatech/PM-workbench.git
cd PM-workbench
python3 pm-workbench/scripts/create_live_workspace.py ~/pm-live
```

Alternatively, download and extract the repository ZIP from GitHub's **Code**
menu, then run the same `create_live_workspace.py` command.

From the **repository root**, run the local safety tests:

```sh
python3 -m unittest discover -s pm-workbench/tests -v
```

The standard-library test suite includes the toolkit safety checks. To run the
static course keyboard-navigation regression check by itself, use:

```sh
python3 -m unittest discover -s pm-workbench/tests -p 'test_keyboard_navigation.py' -v
```

This starts a temporary local server and exercises the published course in
headless Chromium or Chrome using real Tab, Shift+Tab, Enter, and Escape key events. It
checks that the course is served and loaded, its landmarks and visible focus
indicator are present, visible controls on Home and representative lesson,
stage, and simulation views are reachable in sequential Tab order, and the
workspace drawer/file dialog keyboard focus behavior works. It uses only
Python's standard library and an already-installed browser; it does not install
browser dependencies. If Chromium or Chrome is unavailable locally, this
browser-specific test is reported as skipped. This is a desktop Chromium
regression check, not a screen-reader or multi-browser accessibility audit.

GitHub Actions runs the full suite on pull requests and pushes to `main`.
The CI job requires a browser and fails if it is missing, rather than skipping
the keyboard checks. Review the check result before merging or publishing;
this workflow does not configure branch protection or change GitHub Pages.

Then create an isolated copy containing the fictional fixture:

```sh
python3 pm-workbench/scripts/load_fixture.py lumenly --isolate /tmp/pm-workbench-lumenly
cd /tmp/pm-workbench-lumenly
```

These examples use a macOS/Linux shell. On Windows, use your Python 3 launcher
(`python` or `py`) and choose a fresh absolute destination path instead of
`/tmp/pm-workbench-lumenly`.

The loader leaves the source workbench unchanged and refuses a non-empty
isolation destination. Open the **isolated folder** in Claude Code and run:

```text
/capture meeting-closeout inbox/meetings/2026-07-14-roadmap-review.txt
```

After reviewing the generated files, run this in a terminal from that same folder:

```sh
python3 scripts/check_run.py
python3 scripts/score_fixture.py
```

`score_fixture.py` scores the registers against a gold answer file and reports expected items found, missed, and invented. Compare the result with the
[fixture's expected outcomes](pm-workbench/fixtures/lumenly/README.md).
The checker is a local heuristic, not a guarantee that every fact is correct.
When finished, remove only the isolated folder you selected after confirming its
exact path. Do not use fixture overwrite options against real work.

Continue with [START HERE](pm-workbench/START%20HERE.md) and
[SETUP](pm-workbench/SETUP.md) before adapting the toolkit.

## Commands at a glance

The toolkit has eight commands. Six are routers over 33 workflows: you give each one a workflow name, or just describe the job and it picks.

| Command | Workflows |
| --- | --- |
| `/capture` | `meeting-closeout`, `process-inbox` |
| `/brief` | `daily-brief`, `return-brief`, `meeting-prep`, `get-started`, `context-setup` |
| `/sync` | `jira-reconcile`, `ripple-check`, `context-reconcile`, `roadmap-update`, `rotate-registers` |
| `/discover` | `discovery`, `research-plan`, `research-package`, `competitive-scan`, `learn-product-flow`, `code-dive`, `api-spike`, `explore-brief` |
| `/build` | `prd-package`, `prototype-build`, `prd-prototype-sync`, `experiment-package`, `experiment-analyze`, `launch-package` |
| `/report` | `weekly-update`, `okr-refresh`, `strategy-refresh`, `roadmap-build`, `workbench-health`, `monthly-review`, `ship-signal` |

`/quick-close` is a 60-second capture. `/todo` manages your own to-do list (`registers/todos.csv`). It can propose to-dos from the inbox, write a dispatch plan, draft help for approved items (`dispatch` or `sweep`), and suggest which open items look finished (`reconcile`). It does not mark them done on its own.

`/report monthly-review` counts dropped balls and decision quality from the registers and logs, with a recorded baseline. See `pm-workbench/reference/workbench-metrics.md` for what each number can and cannot tell you.

Unattended runs go through `pm-workbench/scripts/run_scheduled.py` (cron, launchd or Task Scheduler), or through `/loop` in an open session. A `state/PAUSE` file stops everything. See [SCHEDULING](pm-workbench/SCHEDULING.md).

## What is ready—and what is not

| Status | Scope |
| --- | --- |
| **Available now** | Static course and essay; local fixture loader, run checker, and safety tests; command and agent prompt files. |
| **Needs configuration and review** | Company context, templates, capture tools, external read paths, permissions, and scheduling. No real company systems are connected by default. |
| **Known limits** | `log_metrics.py` is still a stub. `render_template.py` writes HTML and Word; Excel and PowerPoint exit with a message and the caller keeps Markdown. |
| **Not verified end-to-end** | Browser reads against real sources, hooks in your Claude Code installation, the router-to-subagent hand-off and per-workflow model choice, the scheduling wrapper under `claude -p` and `/loop`, and external-system writes. |

See the [readiness guidance](pm-workbench/START%20HERE.md#what-is-ready-configurable-and-still-a-stub)
and [known gaps](pm-workbench/BACKLOG.md). Passing the local tests does not verify
Claude Code execution or external integrations.

## Repository map

```text
docs/                         Published static course and essay
  index.html                  Interactive course
  blog/ai-system-worked/       Standalone essay page
  assets/                     Course images
pm-workbench/                 Companion toolkit; open this folder for real use
  .claude/                    Commands (the eight above), workflows and their routing table,
                              agents, hooks, settings, and skills
  fixtures/lumenly/           Fictional example inputs and expected outcomes
  reference/                  Context, source links, and template guidance
  scripts/                    Local utilities and clearly identified stubs
  tests/                      Safety, routing, to-do, metrics and scheduling tests
index.html                    Repository-root entry page linking to the course
```

The GitHub Pages site is served from `docs/`; the toolkit is not the website.
There is no application build step for the static site.

## Preview the site locally

From the repository root:

```sh
python3 -m http.server 8000 --directory docs
```

Open `http://localhost:8000/` for the course or
`http://localhost:8000/blog/ai-system-worked/` for the essay. Stop the server with
Ctrl+C when finished.

## Use real data responsibly

- Follow your organization's rules for AI tools, browser access, extensions,
  storage, and customer data before connecting real sources.
- Do not commit credentials, raw captures, exports, registers, or sensitive
  company context. Some reference files are version-controlled; review
  `git status` and the proposed diff before every commit.
- Keep private local context in the ignored
  `pm-workbench/.claude/CLAUDE.local.md`, not in tracked instructions.
- Review sources and outputs. Require explicit approval before external writes;
  prompts, permission examples, and hooks are not security guarantees.
- Do not schedule a workflow until it has completed several reviewed manual
  runs. Hooks can fail open, so confirm the run log actually exists.
- Leave backups unconfigured until you have an approved, access-controlled,
  non-Git destination. See [backup and retention guidance](pm-workbench/STATE-BACKUP.md).

## Documentation

| Topic | Guide |
| --- | --- |
| First-run live workspace + troubleshooting | [NEW-USER-SETUP](pm-workbench/NEW-USER-SETUP.md) |
| Onboarding and workflow menu | [START HERE](pm-workbench/START%20HERE.md) |
| Context, capture, permissions, and hooks | [SETUP](pm-workbench/SETUP.md) |
| Operating rules | [CLAUDE.md](pm-workbench/CLAUDE.md) |
| Resolving conflicting sources | [SOURCE-POLICY](pm-workbench/SOURCE-POLICY.md) |
| How workflows share state | [CONNECTIONS](pm-workbench/CONNECTIONS.md) |
| Optional scheduling and `/loop` | [SCHEDULING](pm-workbench/SCHEDULING.md) |
| What the monthly review measures | [workbench-metrics](pm-workbench/reference/workbench-metrics.md) |
| Design decisions and known gaps | [EVOLVING](pm-workbench/EVOLVING.md) · [BACKLOG](pm-workbench/BACKLOG.md) |

## Reporting issues and contributing

[Open a GitHub issue](https://github.com/melanatech/PM-workbench/issues) for a bug
or improvement. Include the relevant workflow, expected and actual behavior, and
steps to reproduce. Use fictional or redacted examples—never attach credentials
or sensitive working data.

For changes, keep pull requests focused, update the affected documentation, and
run the safety tests above. If changing the course, also check its links,
keyboard navigation, and mobile layout.

## Reuse permissions

This repository is public for viewing; it does not grant blanket permission to
copy, modify, or redistribute the project. Ask the repository owner before
reusing project material beyond what applicable law already permits. Individual
third-party assets or contributions may have separate rights or terms; this
notice does not change those.
