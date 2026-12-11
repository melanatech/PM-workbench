# Job card

Write a card at `state/job-cards/<job>.md` before a job that writes drafts, plans, PRDs, pages or tickets, or that dispatches more than one subagent. Show it to the PM and wait for their OK. The hook blocks gated writes and a second subagent until the card is complete and approved. Add a stream only when the PM widens the job. Do not invent `due`.

**Pick the size first.** A missing `size:` counts as `work`. Pick the smallest size that fits, and never change it partway through. When a job grows past its size, write a new card.

| `size:` | Use it when | Lines it needs | Draft and checkpoint | Show the PM |
|---|---|---|---|---|
| `work` | Long writing or coding, research plus writing, several files or streams, reviewers, subagents | All of them | `draft:` required, checkpoint 10 | The full card |
| `plan` | The deliverable is a plan, outline or brief that someone else carries out | job, streams (the plan file), read, keep, approved | `draft:` is the plan file, checkpoint 20 | The full card |
| `small` | One to three files, a one-sentence change, no research, no subagents | job, streams, approved | None | One line: "Small job: <job> in <files>. OK?" |

A `small` card lists at most three streams. It never covers a second subagent and expires two hours after it was written. Carrying out an approved plan is a new `work` card with a `plan: <path>` line.

**Show your work** (`work` and `plan`). `draft:` names the one file the PM can open while the job runs. Once the card is approved, write an outline there before any research. Then update the draft after every few reads, marking each section `[draft]`, `[checked]` or `[open question]`. After `checkpoint:` read calls without a draft update, a hook blocks further reads. Each time the draft changes, it asks for one `Draft:` line in chat. Say nothing else between tool calls. Set `status: done` when the job is finished, or `status: paused` when the PM moves on.

enforce: on
size: work
job: One sentence finish line
audience: who will read the result
due: YYYY-MM-DD, or none
stop: Do not start a workstream that is not listed
streams: roadmap-plan, release-notes
read: the PM's uploads and examples first, then the pages, code and registers this job needs, by name
keep: values the PM set that this job must not change (quarters, owners, dates, placements, Done items)
assumptions: at most three, each with its source, or none
approved: pending
plan: the approved plan this job carries out, or none
draft: outputs/<folder>/<file>.md
checkpoint: 10
status: active

Small card example:

enforce: on
size: small
job: Stop the link checker flagging anchors inside code blocks
streams: scripts/check_links.py, tests/test_check_links.py
approved: pending
