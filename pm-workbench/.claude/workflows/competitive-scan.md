---
description: Competitive change scan - dated captures diffed against last run
argument-hint: [competitors, or blank for the watchlist]
---

Execution mode: **fast** (fast=0 reviewers, standard=1–2, deep=full panel — see CLAUDE.md). Override inline if I say so.

Context dependencies: soft: current-priorities | hard: none

Scan: $ARGUMENTS (default: all of `reference/competitive-watchlist.md` — competitor, product areas, optional seed URLs, last-reviewed date).

**Step 0 — preflight:** `python3 scripts/context_preflight.py --root <live> --topic "competitive $ARGUMENTS"`. Reuse recent competitive captures when recommendation is `reuse`; refresh on staleness. Index new captures (`kind=competitive`). Uploaded competitor research is in the catalog hits: read the relevant descriptions and cite those files before capturing anything new. Run the Workspace search rule (`_operator-rules.md`) before saying a competitor is not covered.

**URL policy:** Seed URLs on the watchlist are **optional**. Shared recipe: `.claude/workflows/_web-search.md`. The `competitive-capture-agent` discovers official pages with **`python3 scripts/web_search.py` first** (client-side; works when Bedrock rejects native WebSearch), then **WebFetch**es those hits. When WebFetch is refused or blocked on a public page, the same URL is read with the browser bridge (navigate, then snapshot). Do not block the scan waiting for the PM to paste links. If the PM (or a prior capture) already listed URLs, pass them through as accelerators. Competitor dumps → `state/competitive/`; brief/PRD problem–market–user–solution grounding → `state/web-search/`.

**Bedrock / proxy note:** Native Claude `WebSearch` often fails with *"Bedrock does not support the web_search tool"*. That is expected on Bedrock-backed Claude Code. The kit search script is the supported fix — not "ask the PM for URLs" and not "give up." Only BLOCK discovery if `web_search.py` itself cannot reach the network.

## Persistence rules (non-negotiable — fixes chat-only captures)

Competitive findings **must land on disk in the same run**. Asking "Should I create the competitive-log?" is a defect. Chat paste is not a register.

1. Before dispatch: `mkdir -p state/competitive outputs/monthly`.
2. Dispatch each competitor to `competitive-capture-agent`. The agent **writes** `state/competitive/YYYY-MM-DD-<slug>.md` itself (including BLOCKED stubs) and returns the path.
3. After each agent returns: **verify the file exists** (Read or `ls`). If the agent returned capture body **without** a written path, **you write** `state/competitive/YYYY-MM-DD-<slug>.md` immediately from that body — still no asking.
4. **In the same run**, append (or create) [`outputs/monthly/competitive-log.md`](outputs/monthly/competitive-log.md) with today's section. Required shape:
   - Competitors scanned + paths to capture files
   - **Landscape** — one row (or bullet) per competitor: role (**direct** / **adjacent** / **emerging**) + strongest move this scan
   - Summary table
   - Body structured by **watchlist product areas** (see Scope discipline). Under each area, optional **white-space / opportunity** bullet only when grounded in this run's captures — never TAM/SAM/SOM or invented market size
   - Initiative cross-check
   - **Second-hand / needs URL verification** for any market research folded in (separate from live captures)
   - BLOCKED list
   Show the path (rule 20).
5. Backfill discovered URLs into `reference/competitive-watchlist.md`.
6. Cross-check `registers/initiatives.csv` and note any initiative impact in the log.
7. Do **not** store a BLOCKED stub as a "baseline" in narrative — label it BLOCKED. Do **not** re-fetch a competitor solely because the prior run left text only in chat; if the PM pastes that text into `inbox/competitive/`, process it into `state/competitive/` then the log.

**In parallel**, dispatch `internal-docs-reader` for internal battlecards when that path is configured; skip silently if it is not.

**First run:** `reference/competitive-watchlist.md` ships empty. Ask who the competitors are and which **product areas** matter — **not** a mandatory URL list. Write the watchlist, then scan. Never scan a conjured competitor set.

## Scope discipline (do not collapse the log)

Customer evidence (for example one EV- row asking for a specific breakdown) may **prioritize** a section or a comparison table. It must **not** become the only question the competitive log answers when the watchlist or available research covers more (exports, reconciliation, pricing gates, mobile vs desktop, AI/analytics, accounting integrations, etc.).

- Structure `outputs/monthly/competitive-log.md` by **watchlist product areas** (and any durable research themes already in `reference/user-research/` or `archive/documents/`).
- Include the **landscape** role line (direct / adjacent / emerging) per competitor before or beside the summary table.
- Under each product area, white-space / opportunity notes only when grounded in captures — not as free-form market sizing.
- Put the customer-specific question in its own clearly labeled subsection — not as the sole "Key question" for the whole scan.
- If market research is in scope for the run, fold its themes into the log as **second-hand / needs URL verification**, separate from live captures. Do not leave them only in a "reference context" footnote while the lead narrative stays one-gap-narrow.
- Never ask "Should I expand the log to cover X?" when X was already in the watchlist or the research you read this run — expand it in the same write.

**Fan-out (required).** After the log and captures exist, apply `.claude/workflows/_fan-out.md`: append competitive implications to every touched INIT- `notes`, fold new open questions into assumptions, update `current-priorities.md` only if leadership pressure genuinely moved, and end with the Surfaces updated block. Competitive insight must not live only in `competitive-log.md`.

