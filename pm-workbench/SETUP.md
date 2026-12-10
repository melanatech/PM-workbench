# SETUP.md — integrations reference

This is not the setup path. Create the live workspace first:
[START HERE.md](START%20HERE.md) then [NEW-USER-SETUP.md](NEW-USER-SETUP.md).
Come back here for optional browser reads, hooks, templates, and document
extraction. Nothing below is a verified company integration until you test it.

Do browser and MCP setup from `~/pm-live`, not from the git clone. Personal
context goes in `.claude/CLAUDE.local.md` (gitignored), not in tracked `CLAUDE.md`.

## Part 1: Browser access — three jobs, three tools, in this order

Your organization may restrict extensions, browser automation, package
installation, or access to company systems. Follow its approval process. This
kit does not establish or verify approval for any integration.

**Job A — optional manual capture.** If permitted, install the included **Workbench Clipper** from `tools/workbench-clipper/` (in the live folder that is `~/pm-live/tools/workbench-clipper`, which may be a symlink to the kit). In Chrome: `chrome://extensions` → Developer mode → Load unpacked → that folder. **Reload** after every kit update. Right-click any page or selection → *Send to PM Workbench* → *Meeting notes / summary* runs a **slow overlapping scroll** over Stream’s virtualized transcript (v0.6+), collects every `aria-posinset` through `aria-setsize`, and attaches speaker labels from each entry’s `aria-label` (text only — no meeting screenshot; no decrypt of encrypted CDN payloads). Other categories may also save a viewport PNG. Use the submenu *Selection only* only when you want the highlight. **Walkthrough** (v0.5.0+): Start / Mark step / Stop records clicks + viewport PNGs in your logged-in tab into `Downloads/pm-workbench-inbox/walkthroughs/` — prefer this over Playwright when the product needs SSO. Files land in `Downloads/pm-workbench-inbox/` first — Chrome cannot write elsewhere. **Preferred bridge:** `/capture process-inbox` in Claude Code runs `python3 scripts/pull_clips.py` (approve the Bash prompt) — no Full Disk Access required. Optional: `bash scripts/install_clip_watcher.sh` for background auto-move (often needs FDA on macOS). **PDFs with charts:** process-inbox runs `scripts/rasterize_pdf.sh` then Reads page PNGs with vision (sibling `.vision.md`) so image-only slides are not dropped when text extract is thin.

**Desktop apps (Slack, Mail, Notes — not Chrome):** there is no in-app clipper. **macOS:** install once with `bash scripts/install_clipboard_service.sh` from `~/pm-live` — builds a Cocoa **NSServices** app at `~/Applications/Send to PM Workbench.app`. Enable under **System Settings → Keyboard → Keyboard Shortcuts → Services** → Text → **Send to PM Workbench** (not Privacy & Security). Then: select text → right-click → Services (if Slack hides it, menu bar → Slack → Services). **Windows:** no Services equivalent for selected text — copy, then `python scripts/capture_clipboard.py --gui`, or paste into Claude Code. Writes into `~/pm-live/inbox/<category>/` via `~/.pm-workbench/live-root`. Fallback on macOS: `Capture Clipboard.command`. Review captures for sensitive content. See [NEW-USER-SETUP.md](NEW-USER-SETUP.md).

**Job B — letting Claude read pages for you (discovery scans, OKR pulls, tracker views).** Prefer an approved connector when you have one (Atlassian MCP for tickets and wiki, Slack MCP for chat). **Claude in Chrome** (`claude --chrome`) is optional, and only if your plan allows it. Some enterprise plans do not include it. If it is available, install it per Anthropic's current instructions and ask Claude Code to read the open tab without interacting with it. If it is not available, use the Workbench Clipper (Job A) for captures, the approved MCP connectors for tickets and chat, and Job C (Playwright) for a logged-in browser read. Do not treat Claude in Chrome as the default automated-read path.

**Job C — optional fallback: Playwright MCP over a debug Chrome profile.** This path adds plumbing (a Chrome profile that must be open, an SSO that expires, and a deny list you keep current). Use it only if permitted and after reviewing the risks. Needs Node.js (`node` / `npx`). Prefer `npx --yes` over `npm install -g` — global installs often fail with `EACCES` on locked `/usr/local` prefixes.

Launch a dedicated automation Chrome profile (save as a shortcut — this window open = Claude can read):
```
# macOS
/Applications/Google\ Chrome.app/Contents/MacOS/Google\ Chrome --remote-debugging-port=9222 --user-data-dir="$HOME/chrome-claude-profile"
# Windows (PowerShell)
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:USERPROFILE\chrome-claude-profile"
```
Log into your tools once in that window. Register **only in the live workspace**
`.mcp.json` (for example `~/pm-live/.mcp.json`), not in the git clone:
```json
{ "mcpServers": { "browser-bridge": { "command": "npx", "args": ["--yes", "@playwright/mcp@latest", "--cdp-endpoint", "http://localhost:9222"] } } }
```
Test: *"using the browser-bridge, list my open tabs."* The deny list in `.claude/settings.json` (Part 2) applies to this bridge. If port 9222 does not respond, confirm Chrome actually started with that user-data-dir; a headless smoke check against `http://127.0.0.1:9222/json/version` is enough to prove CDP is up.

**No browser at all** is fine for workflows that can use exports, files, or pasted text. Label those sources accurately; commands that require a live view remain incomplete until an approved access path is configured.

**Optional Claude Code plugins (MCP / skills — user scope, not kit git).** If
company policy allows, install from the Claude Code panel (exact IDs):

```text
/plugin install atlassian@claude-plugins-official
/plugin install frontend-design@claude-plugins-official
/plugin install slack@claude-plugins-official
/plugin install github@claude-plugins-official
/plugin install figma@claude-plugins-official
/plugin install chrome-devtools-mcp@claude-plugins-official
```

`frontend-design` is optional design help for internal prototypes, mockups, presentations and other
artifacts that are not user-facing. Use it when you ask for design help, never by default. UI meant to
ship to customers stays on your company's component system.

**Optional — Impeccable** ([impeccable.style](https://impeccable.style/#downloads)): design
vocabulary for **internal** HTML / presentations in the live folder — not for
customer-facing `prototypes/` (those stay on your company's UX checker or component
system, if you have one, named in `.claude/CLAUDE.local.md`). Install is user/live-only (not kit git):

```sh
# Claude Code (user scope — avoids writing into a symlinked kit .claude/)
npx impeccable install -y --user --providers=claude-code --no-hooks
# Cursor (project scope inside the live folder)
cd ~/pm-live && npx impeccable install -y --project --providers=cursor --no-hooks
```

Impeccable stays where its installer puts it; the kit does not copy it. Cursor
reads `.cursor/skills/impeccable/`, and the `.codex/agents/impeccable-*.toml`
helpers call `.cursor/skills/impeccable/scripts/impeccable`. In any other editor,
run the same installer for it (`--providers=<your editor>`) and call the
`scripts/impeccable` inside the folder it wrote (user-scope installs land in
`~/.claude/skills/impeccable/` or `~/.agents/skills/impeccable/`); the helpers
work with that path in place of the `.cursor/` one.

Then in chat: `/impeccable init` (or keep a live `PRODUCT.md` / soft `DESIGN.md`).
Company palette is a preference, not a hard dependency. Details:
[NEW-USER-SETUP.md §2b](NEW-USER-SETUP.md).

Details and policy notes: [NEW-USER-SETUP.md §2b](NEW-USER-SETUP.md). These do
not replace the Workbench Clipper, clipboard Services capture, or a live-folder
`.mcp.json` Playwright bridge — they are additional access paths you must name
when used.

## Part 2: Permission configuration example (not a security guarantee)

Scheduled/headless runs may not pause to ask permission per tool. This
`.claude/settings.json` example narrows the configured operations, but does not
guarantee that the installed client loaded these settings or that every command
is safe.

**Claude Code permission modes (bottom of the Claude Code prompt).** Click the
mode indicator. Your build may only show a subset — **Auto is not always listed**
(plan, org policy, or feature flags). Typical labels:

| UI label | What auto-runs without asking |
|---|---|
| Manual | Reads only |
| **Edit automatically** | File edits + common filesystem Bash (`mkdir`/`mv`/`cp`/…) — **not** `python3` |
| Plan | Explore / plan before edits |
| Auto *(if shown)* | Most tools, with a classifier |
| Bypass permissions *(if enabled)* | Everything — requires the extension setting **Allow dangerously skip permissions** |

**To reduce Bash prompts without Auto:**

1. Prefer **allow rules**, not mode switching. Workbench defaults live in
   `.claude/settings.json` (and optional `~/.claude/settings.json`). **Start a new
   Claude Code conversation** after changing those files — an open chat keeps the
   old rules.
2. In Claude Code, type `/permissions` and add allow rules for commands that still
   prompt (exact strings Claude shows in the prompt).
3. On a permission dialog, if you see **Yes, and don't ask again**, use it — it is
   **not always offered** (one-time-only prompts exist).
4. Last resort: Claude Code extension settings → enable **Allow dangerously skip
   permissions**, then pick **Bypass permissions** from the mode menu if it appears.

`Edit automatically` alone will keep asking for `python3` — that is expected.

**MCP allow rules (Atlassian / plugins):** Claude Code **skips** unanchored allow
globs such as `mcp__*` — they do nothing and you keep getting approval prompts.
Allow a **named server** instead: `mcp__plugin_atlassian_atlassian__*` (all tools
from the official Atlassian plugin), `mcp__browser-bridge__*` (reads; click/type
stay on `deny`), `mcp__ux_guardrails__*`. Per-tool allows (`…__getJiraIssue`) only
cover that one tool; a new tool name prompts again. Kit profiles ship the
server-scoped rules; copy them into `~/.claude/settings.json` if you edited that
file by hand.

**Deferred tool loading.** Claude Code can leave MCP tool schemas out of a chat
until that chat needs them. The kit profiles set `ENABLE_TOOL_SEARCH` to `true`
in `.claude/settings.json`, `.claude/settings.core.json`, and
`.claude/settings.full.json`. `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1` turns
deferred loading off and sends every tool schema on the first request.
`ENABLE_TOOL_SEARCH=true` does not override that switch. `ENABLE_TOOL_SEARCH=force`
overrides it only when the client talks to Anthropic's own API. On a model
gateway, remove `CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS` from the shell startup
file and from the `env` block in `~/.claude/settings.json`. A value left in
either place is enough to keep every schema in the prompt. Quit Claude Code and
start a new chat after changing either file. An open chat keeps the tool list
it started with.

File path allows must use `Edit(./…)` — Claude Code 2.1+ rejects `Write(./…)` in permissions.allow (scheduled `claude -p` exits 1 immediately).

```json
{
  "permissions": {
    "defaultMode": "acceptEdits",
    "additionalDirectories": ["~/Downloads/pm-workbench-inbox"],
    "allow": [
      "Read",
      "Edit(./outputs/**)",
      "Edit(./registers/**)",
      "Edit(./state/**)",
      "Edit(./logs/**)",
      "Edit(./learning/**)",
      "Edit(./archive/**)",
      "Edit(./inbox/**)",
      "Edit(./prototypes/**)",
      "Edit(./reference/user-research/**)",
      "Edit(./reference/metric-definitions/**)",
      "Bash(python3 *)",
      "Bash(bash scripts/*)",
      "Bash(ls *)",
      "Bash(cat *)",
      "Bash(mkdir *)",
      "Bash(mv *)",
      "Bash(cp *)",
      "Agent",
      "WebSearch",
      "WebFetch",
      "mcp__plugin_atlassian_atlassian__*",
      "mcp__browser-bridge__*",
      "mcp__ux_guardrails__*"
    ],
    "deny": [
      "mcp__browser-bridge__browser_click",
      "mcp__browser-bridge__browser_type",
      "mcp__browser-bridge__browser_fill_form",
      "mcp__browser-bridge__browser_select_option",
      "mcp__browser-bridge__browser_press_key",
      "mcp__browser-bridge__browser_drag",
      "mcp__browser-bridge__browser_hover",
      "mcp__browser-bridge__browser_file_upload",
      "mcp__browser-bridge__browser_evaluate",
      "mcp__browser-bridge__browser_run_code",
      "mcp__browser-bridge__browser_handle_dialog",
      "mcp__browser-bridge__browser_install",
      "Bash(git push:*)",
      "Bash(rm -rf:*)"
    ]
  },
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Write|Edit",
        "hooks": [
          {
            "type": "command",
            "command": "PY=$(command -v python3 || command -v python); \"$PY\" \"$CLAUDE_PROJECT_DIR/.claude/hooks/validate_register_write.py\"",
            "timeout": 20
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Write|Edit",
        "hooks": [
          {
            "type": "command",
            "command": "PY=$(command -v python3 || command -v python); \"$PY\" \"$CLAUDE_PROJECT_DIR/.claude/hooks/check_output_provenance.py\"",
            "timeout": 20
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "PY=$(command -v python3 || command -v python); \"$PY\" \"$CLAUDE_PROJECT_DIR/.claude/hooks/log_run.py\"",
            "timeout": 20
          }
        ]
      }
    ]
  }
}
```

This file is a project configuration example, not proof that Claude Code applied
the rules or that a browser connection works. Read the effective settings in
your installed version, verify the current tool names and permissions, and test
read-only behavior before relying on it. In headless runs, unlisted tools may be
refused rather than prompted; do not treat an allow-list as a physical
guarantee. Never enable or use an external write without approval in the moment.

## Part 3: Bookmarked views (30 min, pays off forever)

Automation should hit **saved, filtered views**, not wander whole apps. In your automation browser profile, bookmark:
- Slack searches for your area: feature names, product terms, "broken / can't / workaround / confusing" + your area
- The Jira/Confluence support-case views you already use
- Each dashboard behind an OKR metric (with filters applied)
- Behavior-analytics saved segments for your area
- Your experiment tool's active-experiments view
- Your Jira board's filtered active view

Paste each URL into the matching bracket in the command files. Narrow saved searches beat "read the whole channel" — infinite scroll makes channel-scale ingestion unreliable and noisy.

## Part 4: The three hooks (configured in this folder; verify locally)

`.claude/settings.json` registers three scripts in `.claude/hooks/`. Confirm
your Claude Code version runs them before relying on them. Their fail-open
behavior means a hook error warns but does not stop the work:

| Hook | When it fires | What it does for you |
|---|---|---|
| `validate_register_write.py` | before any write to `registers/*.csv` | checks field count, line breaks, duplicate IDs, and headers; preserves decision/evidence/participant history rows, while allowing same-ID updates to commitments/risks/initiatives/todos (rule 7, rule 14). It only sees Write/Edit tool calls, so `scripts/todo_register.py` re-checks the same rules itself |
| `check_output_provenance.py` | after any write to `outputs/`, `drafts/`, `learning/` | intends to flag a `DEC-`/`EV-`/`RISK-`/`TODO-` id not found in a register or a ticket key not found in an export (rule 3, rule 21); also records a hash of each file written to `outputs/` or `drafts/` in `state/output-hashes.csv` so the monthly review can count edits you made afterward |
| `log_run.py` | when a turn ends | intends to append the run-log line for a `/command` turn (rule 19) |

Every hook fails **open**: if one crashes, it prints a one-line warning and lets the work continue. They need Python 3 on your PATH (`python3` on macOS, `python` on Windows — the command tries both). To turn one off, delete its entry from `settings.json`. The independent checker cannot prove that Claude Code invoked these hooks.

After a run, `python3 scripts/check_run.py` checks local file changes, register
shape, selected provenance patterns, run-log activity, write scope, and
completion-claim wording. It detects deleted files using a path/content
inventory in `state/.last-check`; an unchanged inbox file moved into `archive/`
is treated as a move. Deletions before the first successful check or fixture
load establishes an inventory (including on older installations without one)
cannot be detected. Edits that preserve or predate their mtime can still escape
the changed-file checks. A failed check retains its successful baseline so the
same findings are checked again. See the checker docstring and
`fixtures/lumenly/README.md`.

## Part 5: Internal documents (shared drive, other wiki pages, the file browser)

Two access paths, use whichever is real for you:

**If your approved shared drive syncs to your machine:** provide the local folder or an approved file in `inbox/documents/`. Claude may be able to read it directly, subject to local permissions; verify on a non-sensitive test document first.

**If it doesn't sync, or the doc is Confluence-hosted beyond your Jira/support views:** use an approved browser path only after it has been configured and tested. The browser bridge and `internal-docs-reader` are not connected or verified by default.

**Binary formats:** run `bash scripts/extract_document.sh <file>` — it writes `<file>.extracted.txt` for text/csv/md, Word/RTF/HTML (`textutil`), PDF (`pdftotext` or PDFKit), and Excel `.xlsx`/`.xlsm` (stdlib cell text). Add `--formulas` on Excel when you need formula text + cached values (e.g. recreate a pricing model). Exit 2/3 means re-export as txt/csv/pdf or paste (pptx, legacy `.xls`, and encrypted Office files are not in-kit). Prefer that script over inventing extractors; one-offs are fine only for a true gap you will promote or abandon in one attempt.

Drop anything durable-but-unprocessed into `inbox/documents/`; `/capture process-inbox`
is a prompt workflow that may index it into `reference/user-research/` or the
appropriate local file and then archive the original. Review its proposed file
changes. When `extract_document.sh` exits 2 or 3, re-export or paste.

## Part 6: Verify the local loop

Use the fictional isolated fixture described in `START HERE.md`. Run the
repeatable safety/checker tests with:
```
python3 -m unittest discover -s tests -v
```
These tests verify file-copy protection, checker success/failure behavior, and
register-hook history rules. They do not verify Claude Code command execution,
browser access, external systems, or scheduled runs.
