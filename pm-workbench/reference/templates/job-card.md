# Job card

Write `state/job-card.md` before a job that writes drafts, plans, PRDs, pages or tickets, or that dispatches more than one subagent. Show it to the PM in one short message and wait for their OK. The hook blocks gated writes and a second subagent until the card is complete and approved. Add a stream only when the PM widens the job. Do not invent `due`.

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
