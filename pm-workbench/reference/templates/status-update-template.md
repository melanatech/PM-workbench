# Status update template

A starter shape for a recurring status update: five sections, in this order. The schedule, the live page link, and the output path go in `reference/context/workflow-notes.md` under weekly-update. To change this format, edit this file or say "change the status update format to...".

## How to fill this in

- Keep every section.
- To shorten the update, cut words inside a section, never a whole section.
- Take metric values from `state/okr-history.csv` with the as-of date, and never recompute them.
- Take work and dates from `registers/initiatives.csv` and the latest Jira reconcile. If Jira and a register disagree, use Jira.
- Take problems from `registers/risks.csv` and `registers/commitments.csv`.
- When no register covers a section, keep its heading, fill in what a source gives, and write a question to ask the person who knows (see [Companion agents](../../.claude/workflows/_operator-rules.md)). Give those questions in your reply, not in the file.

## 1. OKR status

List one row per key result you own: metric, value, as-of date, and a proposed status color. Mark each status color as proposed and give the evidence. The person who owns the update confirms it before it is published.

| Key result | Value | As of | Proposed status | Evidence |
|---|---|---|---|---|
| [KR] | [displayed value] | [date] | [green / yellow / red] | [source] |

## 2. Plan and progress

List each shipped or in-flight item with its stage, date, percent complete and ticket key.

## 3. Problems

List each open risk and each blocked or overdue commitment, taken from the risks and commitments registers. Write the specific asks here, with one owner per ask. Use only owners and dates a source gives.

## 4. Support for other goals

List where your team is helping another team's goals. No register holds this, so list what a source gives. For anything a source does not cover, add a question for the person who knows.

## 5. Team health

Report only what a source states about team health. If no source covers it, leave the section's heading and add a question for the team lead.
