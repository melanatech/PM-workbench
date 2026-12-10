// Tests for .opencode/plugins/claude-hooks-bridge.ts. No model and no OpenCode needed:
// a fake plugin context captures the hooks, then fake tool calls are sent through them.
// Run: node .opencode/test/bridge.test.mjs
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"

const here = path.dirname(fileURLToPath(import.meta.url))
const repo = path.resolve(here, "../..")
const bridge = await import(path.join(repo, ".opencode/plugins/claude-hooks-bridge.ts"))

let failures = 0
const check = (name, ok, detail = "") => {
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${ok ? "" : "  " + detail}`)
  if (!ok) failures++
}

async function load(dir, { assertImpl } = {}) {
  const hooks = {}
  const asserts = []
  const ctx = {
    location: { directory: dir },
    tool: { hook: async (name, fn) => (hooks[name] = fn) },
    permission: {
      assert: async (req) => {
        asserts.push(req)
        if (assertImpl) return assertImpl(req)
      },
    },
    event: { subscribe: () => ({ [Symbol.asyncIterator]: () => ({ next: async () => ({ done: true }) }) }) },
  }
  await bridge.default.setup(ctx)
  return { hooks, asserts }
}
const before = (h, tool, input) => h["execute.before"]({ tool, input, sessionID: "s1", agent: "build", id: "c1" })
const blocked = async (fn) => {
  try {
    await fn()
    return null
  } catch (e) {
    return String(e.message || e)
  }
}

// 1. tool name mapping
const m = (t, i) => bridge.mapTool(t, i)
check("shell -> Bash", m("shell", { command: "ls" }).name === "Bash")
check("write -> Write with file_path", m("write", { filePath: "/a/b.md", content: "x" }).input.file_path === "/a/b.md")
check("edit -> Edit", m("edit", { filePath: "/a", oldString: "o", newString: "n" }).input.old_string === "o")
check(
  "atlassian write tool keeps the verb",
  m("plugin_atlassian_atlassian_createJiraIssue", {}).name === "mcp__atlassian__createJiraIssue",
  m("plugin_atlassian_atlassian_createJiraIssue", {}).name,
)
check(
  "slack read tool keeps the verb",
  m("plugin_slack_slack_search_public", {}).name === "mcp__slack__search_public",
  m("plugin_slack_slack_search_public", {}).name,
)

// 2. real project hooks: the Jira/Confluence/Slack write guard
if (fs.existsSync(path.join(repo, ".claude/settings.json"))) {
  const { hooks, asserts } = await load(repo)
  const err = await blocked(() => before(hooks, "plugin_atlassian_atlassian_createJiraIssue", { summary: "x" }))
  check("Jira create asks the PM (prompt, no block)", err === null && asserts.some((a) => a.resources[0].includes("createJiraIssue")), err || JSON.stringify(asserts))
  asserts.length = 0
  const err2 = await blocked(() => before(hooks, "plugin_atlassian_atlassian_getJiraIssue", { issueIdOrKey: "X-1" }))
  check("Jira read passes without a prompt", err2 === null && asserts.length === 0, err2 || JSON.stringify(asserts))
  const err3 = await blocked(() => before(hooks, "plugin_slack_slack_send_message", { text: "hi" }))
  check("Slack send asks the PM", err3 === null && asserts.some((a) => a.resources[0].includes("send_message")))
  const rejects = await load(repo, { assertImpl: () => { throw new Error("User rejected") } })
  const err4 = await blocked(() => before(rejects.hooks, "plugin_atlassian_atlassian_editJiraIssue", {}))
  check("A rejected prompt blocks the call", err4 === "User rejected", String(err4))
} else {
  console.log("SKIP  real-project tests (no .claude/settings.json)")
}

// 3. a fake project: exit 2 blocks, a deny JSON blocks, warnings pass, a crash fails open
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "bridge-"))
fs.mkdirSync(path.join(tmp, ".claude"))
fs.mkdirSync(path.join(tmp, "state"))
const script = (name, body) => {
  fs.writeFileSync(path.join(tmp, name), body)
  return `python3 "$CLAUDE_PROJECT_DIR/${name}"`
}
const settings = {
  hooks: {
    PreToolUse: [
      { matcher: "Write", hooks: [{ type: "command", command: script("block2.py", "import sys\nsys.stderr.write('no writes here')\nsys.exit(2)\n") }] },
      { matcher: "Edit", hooks: [{ type: "command", command: script("deny.py", "import json\nprint(json.dumps({'hookSpecificOutput':{'permissionDecision':'deny','permissionDecisionReason':'denied by json'}}))\n") }] },
      { matcher: "Bash", hooks: [{ type: "command", command: script("warn.py", "import sys\nsys.stderr.write('just a warning')\n") }] },
      { matcher: "Read", hooks: [{ type: "command", command: script("crash.py", "raise SystemExit('boom')\n") }] },
      { matcher: "Grep", hooks: [{ type: "command", command: script("slow.py", "import time\ntime.sleep(5)\n"), timeout: 1 }] },
      { matcher: "Glob", hooks: [{ type: "command", command: script("echo.py", "import json,sys\nd=json.load(sys.stdin)\nsys.stderr.write(d['tool_name']+'|'+d['hook_event_name']+'|'+d['cwd'])\n") }] },
    ],
  },
}
fs.writeFileSync(path.join(tmp, ".claude/settings.json"), JSON.stringify(settings))
const fake = await load(tmp)
const b1 = await blocked(() => before(fake.hooks, "write", { filePath: "/x", content: "y" }))
check("exit 2 blocks with the script's message", b1 === "no writes here", String(b1))
const b2 = await blocked(() => before(fake.hooks, "edit", { filePath: "/x", oldString: "a", newString: "b" }))
check("permissionDecision deny blocks", b2 === "denied by json", String(b2))
const b3 = await blocked(() => before(fake.hooks, "shell", { command: "ls" }))
check("warning does not block", b3 === null, String(b3))
const b4 = await blocked(() => before(fake.hooks, "read", { filePath: "/x" }))
check("crashing hook fails open", b4 === null, String(b4))
const t0 = Date.now()
const b5 = await blocked(() => before(fake.hooks, "grep", { pattern: "x" }))
check("slow hook times out and fails open", b5 === null && Date.now() - t0 < 4000, `${b5} ${Date.now() - t0}ms`)
fs.rmSync(path.join(tmp, "state/opencode-hook-warnings.log"), { force: true })
await blocked(() => before(fake.hooks, "glob", { pattern: "*" }))
const logText = fs.existsSync(path.join(tmp, "state/opencode-hook-warnings.log")) ? fs.readFileSync(path.join(tmp, "state/opencode-hook-warnings.log"), "utf8") : ""
check("payload carries tool_name, event name, cwd", logText.includes(`Glob|PreToolUse|${tmp}`), logText)

// 4. visual QA: an HTML edit reaches .claude/hooks/check_visual_qa.py through the bridge; a markdown edit does not count
if (fs.existsSync(path.join(repo, ".claude/hooks/check_visual_qa.py"))) {
  const ws = fs.mkdtempSync(path.join(os.tmpdir(), "bridge-vqa-"))
  fs.mkdirSync(path.join(ws, ".claude/hooks"), { recursive: true })
  fs.mkdirSync(path.join(ws, "scripts"))
  fs.copyFileSync(path.join(repo, ".claude/hooks/check_visual_qa.py"), path.join(ws, ".claude/hooks/check_visual_qa.py"))
  fs.copyFileSync(path.join(repo, "scripts/visual_qa.py"), path.join(ws, "scripts/visual_qa.py"))
  const command = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/check_visual_qa.py"'
  fs.writeFileSync(
    path.join(ws, ".claude/settings.json"),
    JSON.stringify({ hooks: { PostToolUse: [{ matcher: "Write|Edit|MultiEdit|Read", hooks: [{ type: "command", command }] }] } }),
  )
  const vqa = await load(ws)
  const after = (tool, input) => vqa.hooks["execute.after"]({ tool, input, status: "completed", result: "ok", sessionID: "s1" })
  await after("write", { filePath: path.join(ws, "outputs/x/board.html"), content: "<h1>x</h1>" })
  await after("write", { filePath: path.join(ws, "outputs/x/notes.md"), content: "# notes" })
  const stateFile = path.join(ws, "state/hooks/visual-qa.json")
  const edits = fs.existsSync(stateFile) ? Object.keys(JSON.parse(fs.readFileSync(stateFile, "utf8")).sessions?.s1?.edits || {}) : []
  check("OpenCode: an HTML edit reaches check_visual_qa.py", edits.includes("outputs/x/board.html"), JSON.stringify(edits))
  check("OpenCode: a markdown edit is not tracked as rendered output", !edits.includes("outputs/x/notes.md"), JSON.stringify(edits))
  fs.rmSync(ws, { recursive: true, force: true })
}

fs.rmSync(tmp, { recursive: true, force: true })
console.log(failures ? `\n${failures} failed` : "\nall passed")
process.exit(failures ? 1 : 0)
