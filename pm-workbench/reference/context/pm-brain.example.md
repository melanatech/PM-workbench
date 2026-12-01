status: template
last_updated:

# PM brain

How you think as a PM: your judgment, principles, bets, and taste. `CLAUDE.md` imports this
file, and the dispatch hooks give it to every worker, so a draft is measured against how you
think without anyone repeating it. Product facts and decisions (what shipped, the chosen
surface, naming, scope) go in `reference/context/settled-facts.md`. Process and tool rules go
in `reference/context/workflow-notes.md`.

**How it gets written.** One scenario: you literally say to remember something. Claude writes
the line, in your words, to the file it belongs in (this one only when it is about how you
think) and updates every current-state register row that still states the old fact, in the
same turn (Tier 1, no approval). One line: "Updated RISK-010, COM-010: …".
At session start, partner mode and `/brief daily-brief` reread your turns for standing
facts that are missing. They do not copy an answer or an investigation into this file.

**Not this scenario.** Claude answering a question, confirming bugs, or closing an
investigation. That answer stays in the deliverable (`outputs/`, `drafts/`, todo proposals,
`learning/`, or a register). Agreeing the answer was right does not make it a brain line.

**How it stays short.** Keep it under 600 words. Past that, the next session start condenses
it: merge duplicates, move backlog dumps out, and mark a line that a newer one supersedes
as `(replaced <date>)` rather than keeping both.

**It is yours.** Edit or delete any line freely — this is working memory, not a register.
Current-state register rows that still state the old fact are updated in that same turn.
History rows are not rewritten.

Copy to `reference/context/pm-brain.md` (a new live workspace does this). Remove
`status: template` and set `last_updated` once it holds real lines.

---

## Current beliefs and bets

What you think is true about the market, the users, and where this product should go.
One dated line each. A belief you have changed gets the new line plus `(replaced <date>)`
on the old one.

-

## How you build a roadmap

The principles behind a roadmap: deliverable names rather than themes, the time
granularity, the column scheme and how items rank inside a column, and what counts as an
item versus a dependency. Which items are decided goes in settled-facts.

-

## Judgment and taste

What you praised and what you rejected, quoted briefly, with the date. This is what a
draft gets measured against before you see it. Not a session log and not a ticket backlog.

-
