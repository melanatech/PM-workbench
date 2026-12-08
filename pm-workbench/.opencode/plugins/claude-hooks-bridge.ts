// Claude hooks bridge for OpenCode (v2 plugin API).
//
// Runs the project's existing Claude Code hooks (.claude/settings.json -> hooks) from OpenCode, so one set of
// scripts guards both tools. Before a tool call, each matching PreToolUse hook gets the same JSON a Claude
// hook gets. exit 2 or a "deny" answer blocks the call; an "ask" answer asks the user through OpenCode's own
// permission prompt. PostToolUse and Stop hooks run too, but OpenCode cannot feed their output back to the
// model, so their messages go to state/opencode-hook-warnings.log and stderr.
//
// Every failure fails open, like the hooks themselves. Set WORKBENCH_BRIDGE_SKIP=script1.py,script2.py to turn
// individual hooks off, or WORKBENCH_BRIDGE_STOP=0 to skip the end-of-reply hooks.

import { spawn } from "node:child_process"
import fs from "node:fs"
import path from "node:path"

// ---- tool name mapping (OpenCode -> Claude Code names the hooks expect) ---------------------------------

const KEYS = {
  filePath: ["filePath", "file_path", "path"],
  oldString: ["oldString", "old_string"],
  newString: ["newString", "new_string"],
}
const pick = (obj, names) => {
  for (const n of names) if (obj && obj[n] !== undefined) return obj[n]
  return undefined
}

export function mapTool(tool, input) {
  const i = input && typeof input === "object" ? input : {}
  const t = String(tool || "")
  const lower = t.toLowerCase()
  switch (lower) {
    case "shell":
    case "bash":
      return { name: "Bash", input: { command: i.command ?? "" } }
    case "read":
      return { name: "Read", input: { file_path: pick(i, KEYS.filePath) } }
    case "write":
      return { name: "Write", input: { file_path: pick(i, KEYS.filePath), content: i.content ?? "" } }
    case "edit":
    case "multiedit":
    case "patch":
      return {
        name: "Edit",
        input: {
          file_path: pick(i, KEYS.filePath),
          old_string: pick(i, KEYS.oldString),
          new_string: pick(i, KEYS.newString),
        },
      }
    case "grep":
      return { name: "Grep", input: i }
    case "glob":
      return { name: "Glob", input: i }
    case "webfetch":
      return { name: "WebFetch", input: i }
    case "websearch":
      return { name: "WebSearch", input: i }
    case "task":
    case "agent":
    case "subagent":
      return { name: "Task", input: i }
  }
  // MCP tools arrive as <namespace>_<tool>. The write guard splits on "__" and reads the server name, so rebuild
  // that shape. Keep only the part after the last "<server>_" so "get..." / "search..." reads still classify.
  for (const server of ["atlassian", "slack"]) {
    const at = lower.lastIndexOf(server + "_")
    if (lower.includes(server) && at !== -1) {
      return { name: `mcp__${server}__${t.slice(at + server.length + 1)}`, input: i }
    }
  }
  if (lower.includes("atlassian") || lower.includes("slack")) {
    const server = lower.includes("atlassian") ? "atlassian" : "slack"
    return { name: `mcp__${server}__${t}`, input: i }
  }
  if (t.includes("_")) {
    const [first, ...rest] = t.split("_")
    return { name: `mcp__${first}__${rest.join("_")}`, input: i }
  }
  return { name: t ? t[0].toUpperCase() + t.slice(1) : t, input: i }
}

// ---- hook table ---------------------------------------------------------------------------------------------

function findRoot(start) {
  let dir = path.resolve(start || process.cwd())
  for (;;) {
    if (fs.existsSync(path.join(dir, ".claude", "settings.json"))) return dir
    const up = path.dirname(dir)
    if (up === dir) return null
    dir = up
  }
}

// The Codex view of a call: Codex hooks see shell commands as Bash {command, workdir} and every file change as an
// apply_patch whose "command" is the patch text. A Codex workflow hook can read the "*** Update File:" lines.
export function mapCodex(tool, input, root) {
  const i = input && typeof input === "object" ? input : {}
  const lower = String(tool || "").toLowerCase()
  if (lower === "shell" || lower === "bash") {
    return { name: "Bash", input: { command: i.command ?? "", workdir: i.workdir ?? i.cwd ?? root } }
  }
  if (["edit", "write", "multiedit", "patch"].includes(lower)) {
    const file = pick(i, KEYS.filePath)
    if (!file) return null
    const verb = lower === "write" ? "Add" : "Update"
    return { name: "apply_patch", input: { command: `*** Begin Patch\n*** ${verb} File: ${path.resolve(root, file)}\n*** End Patch`, workdir: root } }
  }
  return null
}

const scriptNames = (command) => [...String(command).matchAll(/([\w.-]+\.py)/g)].map((m) => m[1])

function readHookFile(root, file, source, event, skip, seen) {
  let settings
  try {
    settings = JSON.parse(fs.readFileSync(file, "utf8"))
  } catch (err) {
    if (fs.existsSync(file)) log(root, `could not read ${file}: ${err}`)
    return []
  }
  const out = []
  for (const group of settings?.hooks?.[event] || []) {
    let re = null
    if (group.matcher) {
      try {
        re = new RegExp(`^(?:${group.matcher})$`)
      } catch {
        continue
      }
    }
    for (const h of group.hooks || []) {
      if (h.type !== "command" || !h.command) continue
      if ([...skip].some((s) => h.command.includes(s))) continue
      // Codex keeps copies of the Claude hooks; run each script once, from the Claude list.
      const names = scriptNames(h.command)
      if (source === "codex" && names.some((n) => seen.has(n))) continue
      out.push({ re, command: h.command, timeout: (h.timeout || 10) * 1000, source })
    }
  }
  return out
}

export function loadHooks(root, event) {
  const skip = new Set((process.env.WORKBENCH_BRIDGE_SKIP || "").split(",").map((s) => s.trim()).filter(Boolean))
  const claudeFile = process.env.WORKBENCH_BRIDGE_SETTINGS || path.join(root, ".claude", "settings.json")
  const seen = new Set()
  try {
    const all = JSON.parse(fs.readFileSync(claudeFile, "utf8"))?.hooks || {}
    for (const groups of Object.values(all)) {
      for (const g of groups) for (const h of g.hooks || []) scriptNames(h.command).forEach((n) => seen.add(n))
    }
  } catch {}
  const out = readHookFile(root, claudeFile, "claude", event, skip, seen)
  // Codex-only hooks (a workspace workflow gate) run on tool calls only; OpenCode has no prompt or session-start
  // hook to attach the rest to, and cannot block a reply.
  if (event === "PreToolUse" || event === "PostToolUse") {
    const codexFile = process.env.WORKBENCH_BRIDGE_CODEX_HOOKS || path.join(root, ".codex", "hooks.json")
    out.push(...readHookFile(root, codexFile, "codex", event, skip, seen))
  }
  return out
}

// ---- running a hook -----------------------------------------------------------------------------------------

function runHook(root, entry, payload) {
  return new Promise((resolve) => {
    let stdout = ""
    let stderr = ""
    let done = false
    const finish = (code) => {
      if (done) return
      done = true
      clearTimeout(timer)
      resolve({ code, stdout, stderr })
    }
    let child
    try {
      child = spawn("sh", ["-c", entry.command], {
        cwd: root,
        env: { ...process.env, CLAUDE_PROJECT_DIR: root },
      })
    } catch (err) {
      return resolve({ code: 0, stdout: "", stderr: `spawn failed: ${err}` })
    }
    const timer = setTimeout(() => {
      try {
        child.kill("SIGKILL")
      } catch {}
      finish(0) // fail open on timeout
    }, entry.timeout)
    child.stdout.on("data", (d) => (stdout += d))
    child.stderr.on("data", (d) => (stderr += d))
    child.on("error", () => finish(0))
    child.on("close", (code) => finish(code ?? 0))
    try {
      child.stdin.on("error", () => {})
      child.stdin.end(JSON.stringify(payload))
    } catch {}
  })
}

// Combine the answers of all matching hooks: deny beats ask beats allow.
export function interpret(results) {
  const out = { decision: "allow", reasons: [], notes: [] }
  const rank = { allow: 0, ask: 1, deny: 2 }
  const bump = (d, reason) => {
    if (rank[d] > rank[out.decision]) out.decision = d
    if (reason) out.reasons.push(reason)
  }
  for (const r of results) {
    if (r.code === 2) {
      bump("deny", r.stderr.trim() || "Blocked by a workbench hook.")
      continue
    }
    if (r.stderr.trim()) out.notes.push(r.stderr.trim())
    const text = r.stdout.trim()
    if (!text) continue
    let j
    try {
      j = JSON.parse(text)
    } catch {
      continue
    }
    const h = j.hookSpecificOutput || {}
    const d = h.permissionDecision || (j.decision === "block" ? "deny" : undefined)
    if (d === "deny" || d === "ask") bump(d, h.permissionDecisionReason || j.reason)
    if (j.systemMessage) out.notes.push(String(j.systemMessage))
  }
  return out
}

function log(root, message) {
  const line = `${new Date().toISOString()} ${message}\n`
  try {
    const dir = path.join(root, "state")
    if (fs.existsSync(dir)) fs.appendFileSync(path.join(dir, "opencode-hook-warnings.log"), line)
  } catch {}
  console.error("[workbench hook] " + message)
}

// One tool call has two views, one per hook family. Each hook is matched and fed the view it was written for.
function views(event, root) {
  return { claude: mapTool(event.tool, event.input), codex: mapCodex(event.tool, event.input, root) }
}

export function selectHooks(hooks, v) {
  const jobs = []
  for (const hook of hooks) {
    const view = hook.source === "codex" ? v.codex : v.claude
    if (!view) continue
    if (hook.re && !hook.re.test(view.name)) continue
    jobs.push({ hook, view })
  }
  return jobs
}

// ---- the plugin ---------------------------------------------------------------------------------------------

export default {
  id: "workbench.claude-hooks-bridge",
  async setup(ctx) {
    const root = findRoot(ctx?.location?.directory)
    if (!root) return
    const base = (event, sessionID, extra) => ({
      session_id: String(sessionID || ""),
      transcript_path: "",
      cwd: root,
      hook_event_name: event,
      ...extra,
    })
    const cleanups = []

    await ctx.tool.hook("execute.before", async (event) => {
      // Work out the verdict first; a bridge fault here fails open.
      let mapped
      let verdict
      try {
        mapped = mapTool(event.tool, event.input)
        const jobs = selectHooks(loadHooks(root, "PreToolUse"), views(event, root))
        if (!jobs.length) return
        verdict = interpret(
          await Promise.all(
            jobs.map(({ hook, view }) =>
              runHook(root, hook, base("PreToolUse", event.sessionID, {
                turn_id: String(event.messageID || ""),
                tool_name: view.name,
                tool_input: view.input,
              })),
            ),
          ),
        )
        for (const n of verdict.notes) log(root, `${mapped.name}: ${n}`)
      } catch (err) {
        log(root, `pre hook fault: ${err}`)
        return
      }
      if (verdict.decision === "allow") return
      const reason = verdict.reasons.join("\n") || "Blocked by a workbench hook."
      if (verdict.decision === "deny") throw new Error(reason)
      // "ask": hand the decision to the user through OpenCode's permission prompt. A rejection throws.
      if (ctx.permission && typeof ctx.permission.assert === "function") {
        await ctx.permission.assert({
          sessionID: event.sessionID,
          agent: event.agent,
          action: "workbench_hook_ask",
          resources: [mapped.name],
          metadata: { reason, tool: mapped.name },
        })
        return
      }
      throw new Error(`${reason}\nStop and ask the PM for an explicit yes before retrying.`)
    })

    await ctx.tool.hook("execute.after", async (event) => {
      try {
        const mapped = mapTool(event.tool, event.input)
        const jobs = selectHooks(loadHooks(root, "PostToolUse"), views(event, root))
        if (!jobs.length) return
        const response = event.status === "completed" ? event.result : { error: String(event.error ?? "") }
        const results = await Promise.all(
          jobs.map(({ hook, view }) =>
            runHook(root, hook, base("PostToolUse", event.sessionID, {
              turn_id: String(event.messageID || ""),
              tool_name: view.name,
              tool_input: view.input,
              tool_response: response,
            })),
          ),
        )
        for (const r of results) if (r.stderr.trim()) log(root, `${mapped.name} (after): ${r.stderr.trim()}`)
      } catch (err) {
        log(root, `post hook fault: ${err}`)
      }
    })

    if (process.env.WORKBENCH_BRIDGE_STOP !== "0" && ctx.event && typeof ctx.event.subscribe === "function") {
      const controller = new AbortController()
      cleanups.push(() => controller.abort())
      ;(async () => {
        try {
          for await (const event of ctx.event.subscribe({ signal: controller.signal })) {
            if (event?.type !== "session.idle") continue
            const sessionID = event.sessionID ?? event.data?.sessionID
            const hooks = loadHooks(root, "Stop")
            const payload = base("Stop", sessionID, { stop_hook_active: false })
            const results = await Promise.all(hooks.map((h) => runHook(root, h, payload)))
            for (const r of results) if (r.stderr.trim()) log(root, `stop: ${r.stderr.trim()}`)
          }
        } catch (err) {
          if (!controller.signal.aborted) log(root, `stop loop ended: ${err}`)
        }
      })()
    }

    return () => cleanups.forEach((c) => c())
  },
}
