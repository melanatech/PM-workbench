# Job card

Write `state/job-card.md` before a job that writes drafts, plans, PRDs, pages or tickets, or that dispatches more than one subagent. Show it to the PM in one short message and wait for their OK. The hook blocks gated writes and a second subagent until the card is complete and approved. Add a stream only when the PM widens the job. Do not invent `due`.

**Show your work.** `draft:` names the one file the PM can open while the job runs. Once approved, write an outline there before any research, then update it after every few reads, marking each section `[draft]`, `[checked]` or `[open question]`. A hook blocks further reads after `checkpoint:` read calls without a draft update, and asks for one `Draft:` line in chat each time the draft changes. Say nothing else between tool calls. Set `status: done` when the job is finished or `status: paused` when the PM moves on.

enforce: on
job: One sentence finish line
audience: who will read the result
due: YYYY-MM-DD, or none
stop: Do not start a workstream that is not listed
streams: roadmap-plan, release-notes
read: the PM's uploads and examples first, then the pages, code and registers this job needs, by name
keep: values the PM set that this job must not change (quarters, owners, dates, placements, Done items)
assumptions: at most three, each with its source, or none
approved: pending
draft: outputs/<folder>/<file>.md
checkpoint: 10
status: active
