# Web search recipe — Bedrock-safe URL discovery + durable captures

Shared by `/discover competitive-scan`, `/discover explore-brief`,
`/build prd-package`, and any ad-hoc external grounding. Chat is not storage.

## Why this exists

Amazon Bedrock (and some proxies) reject Claude's native **WebSearch** tool
(*"Bedrock does not support the web_search tool"*). That is infrastructure, not
a reason to ask the PM for URLs or to invent links from training memory.

**For a question that needs depth** (several sources, vendor documentation, dated facts), run `python3 scripts/alt_model.py search "<full question>"` first. It runs on the newest high-tier OpenAI model with its own web search and fetch, and writes nothing to the PM's browser. Exit 2 means use the paths below. Nothing reroutes native WebSearch.

**Always discover URLs with the client-side script first (batch queries in one call with `-q`):**

```bash
python3 scripts/web_search.py --json --max 6 \
  -q "<platform> community <topic> why OR workaround" \
  -q "reddit <topic> drop off OR not working" \
  -q "<topic> usability research benchmark reasons" \
  -q "<product> <topic> help OR docs"
```

The script tries DuckDuckGo → **Startpage** → Bing, then optional Serper/Brave
API keys, running `-q` queries in parallel and deduplicating URLs. Match query
shape to the axis instead of running vendor-doc queries for everything:

- **Problems & Users:** target community forums (`"<platform> community"`,
  `reddit`, support forums, review sites) plus failure/workaround phrasing
  (`"why"`, `"not showing"`, `"discrepancy"`, `"workaround"`, `"drop off"`) and
  published UX/benchmark studies. **Vendor help/docs/marketing pages do not
  satisfy `## Problems` or `## Users`** (except alongside forum/research sources
  when documenting a vendor-acknowledged limitation). Output gates fail a
  `state/web-search/*.md` file whose `Problems`/`Users` sections rely on vendor
  docs alone.
- **Market & Solutions:** target official product `help`, `docs`, schema, and
  launch pages (`<product> <feature> help OR docs`). When the job is a
  multi-vendor feature comparison rather than 4-axis topic grounding, write to
  `state/competitive/` via `competitive-capture-agent`, not `state/web-search/`.

Native `WebSearch` is optional if it works in-session — never stop after a
Bedrock failure; fall through to `web_search.py` immediately.

## Access path (order)

1. Seeds / prior capture URLs if the workflow already has them (accelerators).
2. `python3 scripts/web_search.py --json …` — primary discovery.
3. WebFetch (or Read of a prior clip) **only** those URLs.
4. If WebFetch is refused, blocked, empty, 403, or a bot wall on a public help
   doc, launch post, or vendor page that search or a seed already returned:
   open that same URL in the browser bridge. `browser_navigate`, then
   `browser_snapshot`. Read only. No click, type, or form. Record the access
   path as browser bridge. If the bridge is not connected, mark that URL
   UNVERIFIED and try the next hit.
5. Leave login, account, checkout, and the PM's own product off the bridge.
   Product UI stays on a clipper walkthrough.
6. If `web_search.py` fails (network exit 2): write a BLOCKED stub under the
   durable path below; do not guess URLs.
7. Never treat unaudited model knowledge as a dated capture — label
   `[external::training]` instead.

Name the access path in any output that used the web (CLAUDE.md rule 21):
e.g. "via `scripts/web_search.py`, then WebFetch or browser bridge (URL)".

## Durable captures — `state/web-search/`

Competitive competitor pages stay in `state/competitive/` (see
`competitive-capture-agent`). Everything else — problem landscape, category,
user research public sources, solution patterns — lands here:

```
state/web-search/YYYY-MM-DD-<slug>.md
```

Slug = topic or INIT short name (lowercase hyphens). Write **before** returning
to chat when the search was consequential (Tier 1).

### Required heading order

```
# <Topic> — YYYY-MM-DD
## Queries run
- (exact query strings)
## Problems
- findings + source URLs (or "none fetched")
## Market / category
- findings + source URLs
## Users
- findings + source URLs (public research, forums, help-community — not invented personas)
## Solutions
- findings + source URLs (help docs, launch posts, vendor pages — not fabricated in-app tours)
## Inferences
- labeled `[hypothesis: …]` only
## BLOCKED / UNVERIFIED
- what failed and why
```

Omit an axis section only when that axis was out of scope for the run; say so
in one line under the section rather than inventing content.

## Brief / PRD axes

For `/discover explore-brief` and `/build prd-package`, search (or refresh)
these four axes unless the PM scoped to fewer:

| Axis | What to look for |
|---|---|
| **Problems** | How the pain is described publicly in forums, support threads, and UX research; adjacent jobs; known failure modes and workarounds (never vendor-doc filler) |
| **Market / category** | Category framing, substitutes, pricing/packaging norms |
| **Users** | Who hits the problem in public community threads, forums, and studies (roles, segments, volume bands — never invented personas and never vendor help-doc blurbs alone) |
| **Solutions** | How others solve it (docs, launches, open patterns, plus user workarounds) — stress-test concepts, don't copy |

Reuse a same-day capture for the same slug when queries would not change;
otherwise write a new dated file.

## Standard worker dispatch (Step 1.5 / Step 0.5)

When `explore-brief` or `prd-package` delegates external grounding to a cheaper
reader (`session-reader` or a Sonnet/Haiku worker) instead of running inline,
paste this brief rather than improvising a competitor-docs prompt:

> Follow `.claude/workflows/_web-search.md` in full. Run batched URL discovery
> (`python3 scripts/web_search.py --json --max 6 -q ...`) across all four axes
> in scope for `<topic>`: (1) **Problems** and (2) **Users** from public
> community forums, support threads, Reddit, and published UX/benchmark
> research (vendor help/docs pages alone fail the output gate), plus (3)
> **Market / category** and (4) **Solutions** from official product help, docs,
> and launch pages. Fetch high-signal URLs in full (`FETCHED` vs `SNIPPET`),
> write `state/web-search/YYYY-MM-DD-<slug>.md` in the required heading order,
> run `python3 scripts/output_kinds.py check state/web-search/YYYY-MM-DD-<slug>.md`,
> and index with `scripts/analysis_index.py --root <live> append --kind web-search`.
> Return the file path and a short digest of distinct user problems vs market
> patterns.

## Index + fan-out

After writing a capture that will feed a brief/PRD/strategy:

```bash
python3 scripts/analysis_index.py append --root <live> \
  --topic-key "<topic>" --path state/web-search/YYYY-MM-DD-<slug>.md \
  --kind web-search --as-of YYYY-MM-DD \
  --one-line "<one-line>" --primary-sources "<urls or queries>" \
  --initiative-ids "INIT-…" --source-workflow <workflow>
```

Also walk `_fan-out.md` surface 14 (`state/web-search/`). Competitive-only
runs still use surface 8 (`state/competitive/`).

## Anti-patterns (forbidden)

- Native WebSearch failure → ask PM for URLs or give up
- Inventing URL paths or in-app product tours
- Chat-only findings when a capture file should exist
- Treating web hits as stronger than internal evidence/registers (report conflicts; rule 8)
- Using web search as a substitute for `context_preflight` / workspace analysis
