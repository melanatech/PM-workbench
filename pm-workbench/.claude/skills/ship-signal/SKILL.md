---
name: ship-signal
description: >
  Use when the PM asks about ship signal, release readout, did this release move
  the needle, advance the release loop, post-ship measurement, or DATA GAP on a
  release; when the session-start notice names a likely ship and the PM says
  "confirm ship" or "dismiss ship"; when the PM says a flagged feature is at some
  percent ("INIT-nnn is at 100% today"); or when a ship-signal check-back is due.
  Runs /report ship-signal — typed stages with data-request GATE; never
  invent warehouse numbers.
---

# Ship→Signal (plain-language entry)

Run `/report ship-signal` (workflow `.claude/workflows/ship-signal.md`). One stage per pass. Artifacts under `outputs/releases/<id>/`. Templates in `reference/templates/ship-signal/`.

- "Confirm ship INIT-nnn": `python3 scripts/ship_detect.py confirm INIT-nnn`, then the first stage. "Dismiss ship INIT-nnn": `python3 scripts/ship_detect.py dismiss INIT-nnn`.
- A ramp sentence: `python3 scripts/ship_detect.py ramp INIT-nnn --percent <n> [--date YYYY-MM-DD]`.
