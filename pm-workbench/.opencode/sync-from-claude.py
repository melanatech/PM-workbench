#!/usr/bin/env python3
"""Build this workspace's OpenCode config from what Claude Code already has enabled.

Writes .opencode/opencode.jsonc with
  - mcp.servers: the MCP servers of every enabled Claude plugin, your user-level Claude MCP servers, and the
    workspace .mcp.json, converted to OpenCode's format; and
  - skills: the skill folders inside every enabled Claude plugin (OpenCode already finds .claude/skills and
    .agents/skills on its own).

Rerun it after installing or updating Claude plugins (their folders are versioned). Standard library only.
No secret is copied: a literal token or key in a server's env is left out and reported; ${VAR} becomes {env:VAR}.

  python3 .opencode/sync-from-claude.py            # write .opencode/opencode.jsonc
  python3 .opencode/sync-from-claude.py --dry-run  # print the result, write nothing
"""
import argparse
import json
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
HOME = os.path.expanduser("~")
OUT = os.path.join(ROOT, ".opencode", "opencode.jsonc")

# Optional per-workspace settings in .opencode/sync-local.json (see sync-local.json.example):
#   skip      {server name: reason}   left out of the config
#   disabled  [server name]           written but switched off
#   extra     {server name: spec}     servers that exist outside Claude's files, in OpenCode's format
LOCAL = {}
try:
    with open(os.path.join(ROOT, ".opencode", "sync-local.json")) as _fh:
        LOCAL = json.load(_fh)
except Exception:  # noqa: BLE001
    pass
SKIP = LOCAL.get("skip", {})
DISABLED = set(LOCAL.get("disabled", []))
EXTRA = LOCAL.get("extra", {})
SECRET_KEY = re.compile(r"(token|key|secret|password|auth)", re.I)


def load(path):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return None


def sub_env(value):
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", r"{env:\1}", value) if isinstance(value, str) else value


def convert(name, spec, notes):
    if not isinstance(spec, dict):
        return None
    kind = (spec.get("type") or ("local" if spec.get("command") else "remote")).lower()
    if kind in ("http", "streamable-http", "sse", "remote") and spec.get("url"):
        out = {"type": "remote", "url": spec["url"]}
        headers = {}
        for k, v in (spec.get("headers") or {}).items():
            if SECRET_KEY.search(k) and isinstance(v, str) and "${" not in v and not v.lower().startswith("bearer ${"):
                notes.append("%s: dropped literal header %s (set it through an environment variable)" % (name, k))
                continue
            headers[k] = sub_env(v)
        if headers:
            out["headers"] = headers
        oauth = spec.get("oauth")
        if isinstance(oauth, dict):
            o = {}
            if oauth.get("clientId") or oauth.get("client_id"):
                o["client_id"] = oauth.get("clientId") or oauth.get("client_id")
            if oauth.get("callbackPort") or oauth.get("callback_port"):
                o["callback_port"] = oauth.get("callbackPort") or oauth.get("callback_port")
            if oauth.get("scopes") or oauth.get("scope"):
                o["scope"] = oauth.get("scopes") or oauth.get("scope")
            if o:
                out["oauth"] = o
        return out
    if kind in ("stdio", "local") and spec.get("command"):
        out = {"type": "local", "command": [sub_env(spec["command"])] + [sub_env(a) for a in spec.get("args", [])]}
        env = {}
        for k, v in (spec.get("env") or {}).items():
            if SECRET_KEY.search(k) and isinstance(v, str) and "${" not in v:
                notes.append("%s: dropped literal env %s (export it in your shell instead)" % (name, k))
                continue
            env[k] = sub_env(v)
        if env:
            out["environment"] = env
        return out
    notes.append("%s: unrecognised server shape, skipped" % name)
    return None


def servers_in(path):
    data = load(path)
    if not isinstance(data, dict):
        return {}
    block = data.get("mcpServers")
    if isinstance(block, dict):
        return block
    # Some plugin files list servers at the top level.
    return {k: v for k, v in data.items() if isinstance(v, dict) and ("url" in v or "command" in v)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    notes, included, skipped = [], [], []
    installed = (load(os.path.join(HOME, ".claude", "plugins", "installed_plugins.json")) or {}).get("plugins", {})
    enabled = (load(os.path.join(HOME, ".claude", "settings.json")) or {}).get("enabledPlugins", {})
    mcp, skills = {}, []

    for plugin, entries in installed.items():
        if enabled and not enabled.get(plugin):
            continue
        for entry in entries:
            if entry.get("scope") == "project" and os.path.abspath(entry.get("projectPath", "")) != ROOT:
                continue
            base = entry.get("installPath", "")
            if not os.path.isdir(base):
                continue
            for sub in sorted(os.listdir(base)):
                p = os.path.join(base, sub)
                if sub.startswith("skills") and os.path.isdir(p) and p not in skills:
                    skills.append(p)
            for name, spec in servers_in(os.path.join(base, ".mcp.json")).items():
                mcp.setdefault(name, (spec, plugin))

    for name, spec in servers_in(os.path.join(HOME, ".claude.json")).items():
        mcp.setdefault(name, (spec, "user"))
    claude_json = load(os.path.join(HOME, ".claude.json")) or {}
    for name, spec in ((claude_json.get("projects") or {}).get(ROOT, {}).get("mcpServers") or {}).items():
        mcp.setdefault(name, (spec, "project"))
    for name, spec in servers_in(os.path.join(ROOT, ".mcp.json")).items():
        mcp.setdefault(name, (spec, "workspace .mcp.json"))
    for name, spec in EXTRA.items():
        mcp.setdefault(name, (spec, "extra"))

    servers = {}
    for name in sorted(mcp):
        spec, origin = mcp[name]
        if name in SKIP:
            skipped.append("%s (%s)" % (name, SKIP[name]))
            continue
        conv = convert(name, spec, notes)
        if not conv:
            continue
        if name in DISABLED:
            conv["disabled"] = True
        servers[name] = conv
        included.append("%s <- %s%s" % (name, origin, " (disabled)" if name in DISABLED else ""))

    config = {"$schema": "https://opencode.ai/config.json", "mcp": {"servers": servers}, "skills": skills}
    text = ("// Generated by .opencode/sync-from-claude.py from the Claude plugins and MCP servers enabled on this machine.\n"
            "// Do not hand-edit; rerun the script after installing or updating Claude plugins.\n"
            + json.dumps(config, indent=2) + "\n")
    if args.dry_run:
        print(text)
    else:
        with open(OUT, "w") as fh:
            fh.write(text)
    print("MCP servers (%d): %s" % (len(included), "; ".join(included)), file=sys.stderr)
    print("Skill folders: %d" % len(skills), file=sys.stderr)
    for s in skipped:
        print("Left out: " + s, file=sys.stderr)
    for n in notes:
        print("Note: " + n, file=sys.stderr)
    print("Sign in once in OpenCode (/mcps) for the remote servers that use OAuth. "
          "GitHub needs GITHUB_PERSONAL_ACCESS_TOKEN in your shell.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
