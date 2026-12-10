# SCHEDULING.md — unattended and in-session runs, from the command line

This workbench runs from the Claude Code command line (a terminal, or the terminal in your editor), so scheduling uses two lanes that share the same guardrails. Pick the lane by whether a session is open.

| | Lane 1: your computer's scheduler | Lane 2: `/loop` in an open session |
|---|---|---|
| Runs when | The time arrives, even with no session open (computer awake and logged in) | Only while that Claude Code session is open and idle |
| Who can answer questions | Nobody. Rule 22 applies: finish what you can, label the gap, log `BLOCKED` | You, in the session |
| Lasts | Until you remove it | Recurring loops expire after 7 days; a self-paced `/loop` is not restored on resume |
| Best for | Daily brief, inbox watch, the to-do sweep, weekly and monthly drafts | A working day: leave a session open and let it watch the inbox |
| Setup | One scheduler entry per task (below) | `/loop` once; the prompt lives in `.claude/loop.md` |

Both lanes can be on together. They don't collide: Lane 1 calls `scripts/run_scheduled.py`, which skips a run if the previous one is still going, and the loop's work is the same safe set (`/capture process-inbox`, `/todo propose queue`, `/todo sweep`).

## Guardrails (both lanes)

- **Pause switch.** Create an empty file `state/PAUSE` and nothing runs: the wrapper skips, every router stops, the loop does nothing. Delete the file to resume.
- **Caps.** The wrapper allows 5 scheduled runs a day (`--max-runs-per-day`) and `/todo sweep` drafts at most 3 to-dos per run. Fast or Standard mode only; Deep workflows are not in the task list.
- **Same approval tiers.** Tier 3 actions (scope, owner, dates, anything sent, any customer contact) never happen unattended. A run may propose them.
- **Same checks.** The register hook, the output provenance hook and `check_run.py` apply unchanged.
- **A visible trail.** Every invocation, run or skipped, is a row in `logs/scheduled-runs.csv`. A failed run also appends `BLOCKED:` to `logs/run-log.csv`, which `/brief daily-brief` lists each morning. The brief also lists drafts written overnight and any queued to-do proposals.
- **No browser.** Unattended runs read exports and files already in the workbench. They do not drive your signed-in browser.

## Lane 1: your computer's scheduler

Every entry calls the same wrapper. It checks the pause file, the daily cap and the lock, then runs `claude -p` in this folder with no permission prompts (anything that would need an answer is denied, so a run can never hang waiting for you) and the permissions already in `.claude/settings.json` (writes scoped to `outputs/`, `registers/`, `state/` and `logs/`, plus `python3 scripts/*`), with only reads, subagents and the run marker added on top.

```
python3 scripts/run_scheduled.py daily-brief
python3 scripts/run_scheduled.py inbox-watch --if-new-inbox
python3 scripts/run_scheduled.py --list          # every task name
python3 scripts/run_scheduled.py daily-brief --dry-run   # show the exact claude command, run nothing
```

The scheduler tries Claude first. If it reports it is out of credits, the next engine on your list takes that prompt, and the next run starts at Claude again. List the engines you want, in order, in `~/.pm-workbench/scheduler-engines` (names `claude`, `codex`, `cursor`, one or more per line; `#` starts a comment). With no list, the fallback is the first one installed of `codex`, then `cursor`. `--engine` or `PM_SCHED_ENGINE` pins one engine for a run. Codex runs `codex exec` in its workspace-write sandbox; the wrapper does not switch off MCP servers set in `~/.codex/config.toml`, so keep write-capable ones out of it for unattended runs. GoCode is the launcher in front of `claude` and `codex`, so both already run through it. Cursor stays an option and is never required.

Suggested set:

| Task | Schedule | Wrapper command |
|---|---|---|
| daily-brief | Weekdays 7:30 | `daily-brief` |
| inbox-watch (D3) | Hourly, 8:00–18:00 weekdays | `inbox-watch --if-new-inbox` (runs only when `inbox/` has a new or changed file, then processes it and queues to-do proposals) |
| todo-sweep (D2) | Weekdays 7:45 | `todo-sweep` (drafts help for at most 3 to-dos that are overdue or due within 2 days) |
| discovery-delta | Weekly, Tue 7:15 | `discovery-delta` |
| jira-reconcile | Weekly, Wed 7:15 | `jira-reconcile` (needs an export in `inbox/`; otherwise it logs BLOCKED) |
| weekly-update-draft | Weekly, Thu 15:00 | `weekly-update-draft` (drafts for Friday review) |
| okr-refresh | Weekly, Fri 7:15 | `okr-refresh` (needs an export; otherwise BLOCKED) |
| monthly-review | 1st of the month, 8:50 | `monthly-review` (When `--with-measurement` is installed, the first weekly `usage-review` of a month carries the same monthly check, so a build that installs the usage review can drop this row.) |
| usage-review | Weekly, Fri 16:40 | `usage-review` (Sonnet: how you use the workbench, where it goes wrong, cost and suggestions; writes `outputs/usage/<date>-review.md`. Installed with `--with-measurement`.) |

**Editor insights reports feed the usage review.** The monthly `editor-insights` job (day 1, 9:20; `scripts/editor_insights.py`, installed with `--with-measurement`) refreshes both:

- Claude Code: it runs `claude -p /insights`, which writes `~/.claude/usage-data/report-*.html` and per-session judgments in `~/.claude/usage-data/facets/`. About $1.50 a month at list price.
- Codex: it runs [codex-session-insights](https://github.com/search?q=codex-session-insights&type=repositories) (`npx codex-session-insights`), a community tool that reads local Codex sessions and writes an HTML and JSON report modelled on Claude Code's `/insights`. If you already scheduled it inside Codex (a `run-monthly.sh` under `~/.codex/session-insights/`), the job runs that instead. Reports land in `~/.codex/usage-data/session-insights/<YYYY-MM>/`. Another community option, `codex-insights` (a bash and jq script that calls `codex exec`), produces a similar report; the job does not use it.
- Both reports are copied into `outputs/usage/` so the review can link them.
- Cursor has no insights report. The review reads Cursor agent transcripts directly.
- Extra monthly steps: `reference/context/monthly-jobs.json` (copy `reference/context/monthly-jobs.example.json`) lists `{"name", "command"}` entries that the job runs from the workspace after the two steps above. A failing entry prints one line and does not fail the job. A command that writes a counts file to `state/usage-inputs/<YYYY-MM>-<tool>.md` shows up in the review pack under "Other tools", labelled as covering all projects on this machine.
- Recurring data refresh: the same list can hold a job that re-runs accepted data queries from their saved SQL when their refresh policy says they are due (weekly or monthly), with no model call, and saves each run next to the query. A job like this should leave the registry row alone and append a BLOCKED row to `logs/run-log.csv` when it cannot run, so `scripts/session_notice.py` and the usage review show the failure. The example list has a `data-refresh` placeholder to replace with your own command. A monthly job refreshes weekly queries once a month, so for a weekly cadence schedule that command yourself (cron, launchd or Task Scheduler) in addition.

Pick minutes that are not :00 or :30 if exact time matters; the API is busiest then.

### macOS (launchd)

Prefer launchd. A calendar job whose time passed while the laptop slept runs once at wake. From the live folder (`$HOME/pm-live`):

```
bash scripts/install_schedules.sh
```

That writes and loads three agents in `~/Library/LaunchAgents`. Each runs `/usr/bin/python3` on `$HOME/pm-live/scripts/run_scheduled.py`, with working directory `$HOME/pm-live`, and logs to `$HOME/pm-live/logs/sched-<task>.out.log` and `.err.log`.

| Label | When |
|---|---|
| `com.pm-workbench.daily-brief` | Weekdays 7:27, with 9:27 and 11:27 catch-up slots and `--once-per-day` |
| `com.pm-workbench.todo-sweep` | Weekdays 7:43, with 9:43 and 11:43 catch-up slots and `--once-per-day` |
| `com.pm-workbench.inbox-watch` | Weekdays, every hour at minute 12 from 8 through 18, with `--if-new-inbox` |
| `com.pm-workbench.ship-detect` | Weekdays 6:50 (script task, no model): refreshes `repos/`, then `scripts/ship_detect.py` writes `state/ship-candidates/<date>.json`; the session-start notice shows likely ships |
| `com.pm-workbench.ship-signal-due` | Weekdays 7:05, `--if-checkback-due --once-per-day`: runs the first ship-signal stage only when a launched initiative's `check_back` date has come |
| `com.pm-workbench.metrics-snapshot` | Fridays 16:00, only with `--with-measurement` (script task, no model) |
| `com.pm-workbench.workbench-health` | Fridays 16:15, only with `--with-measurement` (script task, no model). Also archives old, finished register rows when a register passes a size or age threshold (`state/rotation/` holds a note of what moved), and on its first run of a month writes `outputs/monthly/<date>-kit-change-impact.md`. |

`--dry-run` prints the plists and writes nothing. Script tasks (`python3 scripts/run_scheduled.py --list` marks them `script:`) run a kit script directly, obey `state/PAUSE`, don't count toward the daily cap, and save their output to `state/scheduled/<task>.txt`. `python3 scripts/workbench_health.py` lists each installed calendar job's last success under "Scheduled jobs" and marks it `STALE` after 72 hours without one (weekly jobs: more than a day past their slot); the daily brief surfaces those.

Three guards keep one bad morning from silently costing the day. Each prompt gets `--timeout-minutes` (default 45) of awake time; a run past that is stopped and logged BLOCKED, so it cannot hold the lock and make the next job skip. Before taking the lock, the wrapper opens a TCP connection to the model gateway named in `ANTHROPIC_BASE_URL` (environment, else `~/.claude/settings.json` `env`); if three tries fail it logs `skipped-offline` and the next slot retries (`--no-probe` turns this off). A run that fails because the gateway reports the spend budget exceeded says so in its BLOCKED note: only the gateway admin can reset that.

Remove them with `bash scripts/install_schedules.sh --uninstall`.

cron is the shorter alternative, and it skips a run if the computer was asleep. Run `crontab -e` and set `PATH` so it includes the folder that holds `claude` (`which claude`):

```
PATH=/usr/bin:/bin:$HOME/.gocode/shims
27 7 * * 1-5 cd "$HOME/pm-live" && /usr/bin/python3 scripts/run_scheduled.py daily-brief
12 8-18 * * 1-5 cd "$HOME/pm-live" && /usr/bin/python3 scripts/run_scheduled.py inbox-watch --if-new-inbox
43 7 * * 1-5 cd "$HOME/pm-live" && /usr/bin/python3 scripts/run_scheduled.py todo-sweep
```

cron may also need Full Disk Access if the folder is under Documents or Desktop (System Settings, Privacy & Security). Keep the folder under your home directory outside those.

### Windows (Task Scheduler)

Create a Basic Task per row. Action: Start a program. Program: `python`. Arguments: `scripts\run_scheduled.py daily-brief`. Start in: your workbench folder. Tick "Run whether user is logged on or not" only if `claude` is signed in for that account; otherwise leave it as "Run only when user is logged on". Under Settings, tick "Run task as soon as possible after a scheduled start is missed" to get catch-up.

### First run of each task

Run it by hand once: `python3 scripts/run_scheduled.py daily-brief`. Check `logs/scheduled-runs.csv`, the new file in `outputs/`, and `logs/run-log.csv`. If the log says a tool was denied, add exactly that tool to `ALLOWED_TOOLS` in the script or to the allow list in `.claude/settings.json`. Then add it to the scheduler. Unverified until you do this: that `claude -p` expands the slash commands and that the router can hand work to the `workflow-runner` subagent in this mode.

### What the schedule needs from you

1. The computer awake and logged in at run time. A run missed while asleep is skipped (cron) or caught up once on wake (launchd, Task Scheduler with the catch-up option). Prompts in `run_scheduled.py` are written so a late run is still correct.
2. `claude` signed in with your normal account. Don't use `--bare`: it skips CLAUDE.md, the hooks and the commands this workbench depends on.

## Lane 2: `/loop` in an open session

In a Claude Code session started in this folder, type:

```
/loop 20m
```

A bare `/loop` with an interval runs the prompt in `.claude/loop.md` every 20 minutes: look for new inbox files and process them, queue to-do proposals, and run the daily to-do sweep once. With no interval Claude picks its own pace between one minute and one hour. Press `Esc` to stop a self-paced loop. The loop file is plain text; edit it and the next round uses the change.

Because you are in the session, the loop can ask you a question. If you don't answer by the next round it treats the run as unattended. Loops don't survive closing the terminal. For a working day, start one in the morning and let it go.

One thing to check once: the loop can only run commands Claude is allowed to invoke itself. `/todo` and `/build` are set to name-only in `.claude/settings.json`. If the loop reports it cannot run one, it falls back to following `.claude/workflows/_protocol.md` for that workflow; add the workflow to the loop file by name if you prefer.

## What happens when a run needs you

None of these runs can ask a question. CLAUDE.md rule 22 governs: the run finishes what it can, labels the gap, logs `BLOCKED: …` to `logs/run-log.csv`, and stops. `/brief daily-brief` turns those lines into your morning decision list, and `/report workbench-health` counts them. Check the logs for the first week; a silent schedule is the one to distrust.

Schedules trigger decision points; you trigger work. Overnight, the system only reads, files to registers through the hooks, and writes drafts to `outputs/`. It never sends anything.

## Rollout rule

Manual for 2–3 cycles per task, then schedule only what is boringly reliable. Start with `daily-brief` and `inbox-watch`. Add `todo-sweep` once you have read a few drafts and found them useful. A scheduled task you have to babysit is worse than a manual one, because you stop checking it.

## Cloud routines (not used here)

Claude Code also has cloud routines (`/schedule`). They run on a fresh clone of your repository, so your inbox, registers and local outputs are not there, and the minimum interval is one hour. They are the wrong tool for this workbench. Desktop-app scheduled tasks exist too, but this setup does not use the Desktop app.
