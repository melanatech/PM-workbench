# Workflow notes — this workspace's tools, systems, and examples

last_updated: [date]

Copy to `workflow-notes.md` (local, not tracked). Kit workflows stay generic and point here for anything specific to your company, team, or project: tool names, tables, pages, channels, cadences. Each section is read by the workflow it names. Leave a section out when it does not apply.

The sections marked "default" below carry a rule the kit already follows. To change one, edit it here or say "change this rule to...".

## discovery

- **Question bank:** [path to your question bank, and when to use it]
- **Data lanes:** [warehouse, session replay, support text; which data-query workflow runs warehouse pulls]
- **Accepted tables:** [table — what it answers — accepted on date]
- **Leads, not accepted:** [dashboard or query someone shared — what it seems to point at]
- **Search keywords (default):** put your product area's synonyms from `reference/context/search-keywords.md` in every catalog and knowledge search, alongside the topic's own words.

## code-dive

- **Code index first (default):** for a code question, ask the code index before local search, when it is connected. Use it for which repos exist, structure search, callers and importers, dependency paths, and file reads at the indexed commit.
- **Fall back to the repo explorer when:** the index is down, the repo is not indexed, or the question needs a full tree walk the index cannot answer. Say the indexed commit may lag the default branch when that matters.
- **Not deployment or strategy truth.** Label findings confirmed in indexed code, inferred, possibly obsolete, or needs engineering confirmation.
- **Setup:** [index name, how to connect, and which repos it covers; the per-repo policy lives in `reference/context/code-access.json`]

## jira-reconcile

- **Ticket links (default):** link only tickets that directly relate (the design, front-end or back-end ticket for the same piece of work, or a ticket that depends on the other). Use a neutral link type such as "relates to" or the existing paired-ticket link. Never use "blocks" or "is blocked by". Say a blocker in words, in the description or a comment, with the ticket key. This covers every proposed link or paste block in `jira-reconcile`, `meeting-closeout`, and ticket drafts.
- **Project-specific link rules:** [for example, which projects link only to which]

## roadmap-update

- **Grouping fields (default):** before saying an item is on the roadmap, check that its tracker item sets the fields the roadmap view groups by, theme and team.
- **Field names and values:** [theme field name and its option values; team field name and its option values]

## weekly-update

- **Status trackers:** [`reference/links.csv` row ids for trackers the update reads]
- **Recurring format:** [name, cadence, template path (start from `reference/templates/status-update-template.md`), output path, live page link]
- **Schedule:** [which weeks the recurring update is due, and when it is published and reviewed]

## experiment-package

- **Platform:** [experimentation platform name and its limits: test types, metric caps, metrics it does not track and where they live]
- **Consulted:** [intake team, review board, office hours]
- **Facts only engineering supplies:** [app label, bucketing, owner usernames, ticket key]

## launch-package

- **Release announcement channel:** [#channel]

## process-inbox

- **Protected workbooks (default):** `scripts/extract_document.sh` runs `scripts/open_protected_office.py` first (Excel for Mac, signed in). Ask for a link or a re-export only when that script reports exit 4 (no Excel or not signed in) or exit 3 (export blocked).
- **Where protected workbooks live:** [the page or folder where your team opens them in a browser]

## workbench-health

- **Rejected suggestions (default):** do not suggest a length limit per kind of output, and do not suggest splitting long jobs into shorter chats.
- **Others you have rejected:** [suggestion — date]

## Write gate

- **Default:** before anything leaves the workspace, state the allowed edits for this turn, write only those, and stop.
- **Your own wording:** [external voice file, ticket shape, and anything else the gate should name]
