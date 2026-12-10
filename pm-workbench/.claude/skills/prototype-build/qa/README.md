# Prototype QA harness

Real runtime QA for a prototype, an HTML page, a board, a deck or a gallery. It boots the
target in a headless browser, checks the layout at 1400, 900 and 390 pixels, walks its states,
clicks its controls, captures console errors and screenshots, and writes `qa-report.md` and a
QA record. It checks what renders and how it behaves; it does not check logic.

## Prerequisites (one time)
```
npm install -g playwright        # or: npm i -D playwright in the prototype
npx playwright install chromium  # downloads the browser binary
```
These need real network and local execution, so run it in an editor on your machine. A
chat-only sandbox has no browser and blocks package installs; there the skill runs structural
checks and says so instead of faking a visual pass.

If the bundled browser is not downloaded but Google Chrome is installed, the harness falls back
to Chrome by itself (`--channel chrome` forces it).

## Run it
```
# a prototype folder with an index.html (brief-stage default: populated screen only)
node .claude/skills/prototype-build/qa/qa-prototype.mjs prototypes/manager-scorecards

# one HTML file: a board, a deck, a gallery page
node .claude/skills/prototype-build/qa/qa-prototype.mjs outputs/strategy/2026-12-01/q1-board.html

# PRD-stage, or when the PM asked to flesh out the states
node .claude/skills/prototype-build/qa/qa-prototype.mjs \
  --type web --path prototypes/scorecards-app \
  --run "npm run dev" --url http://localhost:5173 \
  --states "loaded,empty,zero,loading,error,setup,denied"

# mobile (Expo) — uses the Expo *web* render so no simulator is needed
node .claude/skills/prototype-build/qa/qa-prototype.mjs \
  --type mobile --path prototypes/scorecards-mobile \
  --states "loaded"
```

Omitting `--states` walks `loaded` only. That is the brief-stage default.

## What it writes
- `layout-1400.png`, `layout-900.png`, `layout-390.png`: one full-page screenshot per width (page height capped at 8000 pixels), plus `state-<name>.png` per state. For a folder they go in `<folder>/qa-screenshots/`; for a single file, in `state/qa/<name>-<timestamp>/`.
- `qa-report.md`: next to the prototype folder's files, or `state/qa/<name>-<timestamp>.md` for a single file.
- `state/qa/<name>-<timestamp>.json`: the QA record. It lists the target, the verdict, the time the run finished and the screenshot path for each width. `.claude/hooks/check_visual_qa.py` requires a record newer than the last edit and requires that every screenshot it lists was opened as an image after the run. `scripts/prototype_checkpoint.py` refuses `--label after-qa` unless a screenshot is newer than the newest source file.

## Layout checks, at each of the three widths
- The page does not scroll sideways.
- No container is wider than its box by more than 2 pixels, and none clips or scrolls its own content vertically. A container that is meant to scroll (a wide table in its own scroller) opts out with a `data-qa-scroll` attribute on it or on an ancestor.
- Tooltips, popovers and modals (`role="tooltip"`, `role="dialog"`, `aria-modal`, `dialog[open]`, `.tooltip`, `.popover`, `[popover]`) sit inside the viewport. The harness hovers up to 20 elements that carry `data-tooltip`, `data-tip`, `aria-describedby` or `title`, and checks the overlays after each click.

A pass on these checks does not replace looking at the screenshots. Open each one: overlap, cramped columns and a table that is technically inside its box but unreadable do not fail a check.

## How states are reached
The harness clicks a control matching each state name — either
`[data-state="empty"]` / `[data-st="empty"]`, or a button whose visible text
matches (e.g. an "Empty" toggle). `loaded` with no such control is the initial
page, so a brief-stage prototype does not need a state switcher. On a PRD-stage
prototype, put `data-state` on the controls for the states you built. If one of
those states can't be reached, the report flags it `reached: NO`.

## What a pass means (and doesn't)
- PASS = it booted, the layout checks held at all three widths, every state this stage builds rendered, controls clicked
  without console errors, instrumentation labels were visible. A real render
  happened. Brief-stage does not fail for missing empty, error, loading, setup,
  or permission screens.
- It does **not** verify pixel-perfect design or business correctness — that's
  what the stakeholder reviewers and your own eyes on the screenshots are for.
- Native mobile beyond Expo-web (true simulator testing) is out of scope here;
  the skill falls back to a build check + a manual checklist, clearly labeled.
