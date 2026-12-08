# IDE parity

Claude Code stays the primary editor. Codex (CLI and the VS Code extension) is the first parity target. Cursor keeps working. VS Code Copilot has a light instruction file.

| IDE | Always-on rules | Commands | Skills | Subagents | Hooks | MCP |
|---|---|---|---|---|---|---|
| Claude Code | `CLAUDE.md` | `.claude/commands/` | `.claude/skills/` | `.claude/agents/` | not shipped in the kit | `.mcp.json` in the live workspace |
| Cursor | `.cursor/rules/workbench.mdc` | `.cursor/commands/` points at the Claude commands | same skill files if the editor loads them | `.cursor/agents/`, rendered from `.claude/agents/` by `scripts/render_cursor_agents.py` with the model from `routes.json` `cursor_models` | `.cursor/hooks.json` | `.cursor/mcp.json.example` only. Live config stays out of the kit. |
| Codex | `AGENTS.md` | `.codex/prompts/` | `.agents/skills` when present | `.codex/agents/` (no model pinned; the session model applies) | `.codex/hooks.json.example` plus the Python hooks | `.codex/config.toml.example` |
| VS Code Copilot | `.github/copilot-instructions.md` | `.github/prompts/` | not loaded as skills | none | none. The instruction file states the gates. It does not block a write. | none |
| OpenCode (alone, or inside T3 Code) | `AGENTS.md` | none | `.claude/skills/` and `.agents/skills` load on their own; plugin skills through the generated config | none | `.opencode/plugins/claude-hooks-bridge.ts` runs the Claude hooks and any `.codex/hooks.json` tool hooks | `.opencode/opencode.jsonc`, generated on each machine |

## OpenCode and T3 Code

OpenCode gives access to every model a company gateway offers. T3 Code is a desktop window over Claude, Codex and OpenCode. Neither reads Claude hooks, plugin-bundled skills or MCP servers by itself, so the kit ships three files in `.opencode/`:

- `plugins/claude-hooks-bridge.ts` runs the workspace's Claude hooks (and the tool hooks in `.codex/hooks.json`) before and after each OpenCode tool call. A block or deny stops the call, an ask prompts the PM, and a crashed or slow hook fails open. It does not run session-start or prompt-submit reminders, hooks that block a Stop, or the subagent and model-routing hooks.
- `sync-from-claude.py` writes `.opencode/opencode.jsonc` from the Claude plugins, Claude MCP servers and `.mcp.json` already on the machine. Rerun it after installing or updating a plugin. Servers to leave out, switch off or add go in `.opencode/sync-local.json` (copy `sync-local.json.example`). The generated config and `sync-local.json` stay out of git.
- `test/bridge.test.mjs` checks the bridge with `node .opencode/test/bridge.test.mjs`. It needs no model.

Set `T3CODE_TELEMETRY_ENABLED=false` and `DO_NOT_TRACK=1` in the shell profile to turn T3 telemetry off.

## File check

`python3 scripts/check_ide_parity.py [<root>]` checks that every router has a twin, the hook files exist, the Cursor rule is `alwaysApply: true` and names `CLAUDE.md` and the dispatch block, every `.claude/agents/` agent has a Codex and a Cursor twin, and each Cursor agent pins the model `cursor_models` maps its Claude model to. Run `python3 scripts/render_cursor_agents.py --root <root>` to write the Cursor agents, or `--check` to see drift.

A FILES PASS means the inputs are in place. It is not parity. The script prints every fresh-chat test below as NOT RUN until a pass is recorded in `state/ide-parity/fresh-chat-results.json` in that workspace, and ends with PARITY PROVEN only when all of them passed. `--strict` exits 3 while any is missing. A parity claim names which fresh-chat tests have run.

## Fresh-chat acceptance

Not run inside the session that changed the files. A fresh chat in each IDE has to show that the rules load, a slash command routes, a shared artifact without a ledger is blocked, and a ticket write asks for approval. Cursor also has to show the hook payload fields, a workbench agent called by name, and that agent running on its pinned model.

| IDE | Rules load | Slash command routes | Ledger block | Write asks for approval |
|---|---|---|---|---|
| Claude Code | [NEEDS INPUT] fresh chat | [NEEDS INPUT] | [NEEDS INPUT] | [NEEDS INPUT] |
| Cursor | [NEEDS INPUT] fresh chat | [NEEDS INPUT] | live hooks exist; not re-tested this pass | live `beforeMCPExecution` exists; not re-tested this pass |
| Codex | [NEEDS INPUT] fresh chat | [NEEDS INPUT] | hook file is in the kit; live `hooks.json` still points at the live copies | [NEEDS INPUT] |
| VS Code Copilot | [NEEDS INPUT] fresh chat | prompt files exist; the editor does not enforce them | fail: no hook | fail: no hook |

| Cursor only | Status |
|---|---|
| Hook payload spike: `state/hooks/payload-keys.jsonl` gets real `stop`, `subagentStart`, `subagentStop`, and `preToolUse` rows | [NEEDS INPUT] fresh chat |
| A Task with `subagent_type: causal-reviewer` runs that agent | [NEEDS INPUT] fresh chat |
| That run's `subagentStart` row shows `subagent_model` equal to the pinned id | [NEEDS INPUT] fresh chat |

Known gap: until the Cursor agent tests pass, Cursor Agent is not known to run `workflow-runner` or any workbench subagent by name. VS Code Copilot cannot block a write. The instruction file tells it to ask.
