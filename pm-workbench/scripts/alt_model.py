#!/usr/bin/env python3
"""Non-Claude models by family, never by version number. Standard library only.

A task whose lane is `claude:<alias>` (brainstorms) runs on that Claude model through `claude -p` instead of a gateway model.

routes.json `alt_models` names a family per lane (luna = cheap, terra = mid, sol = high, astra = top). This script
resolves a family to the newest id a source actually lists, so a new release is picked up with no edit, and an old
one is never named. Tiers: luna cheap, terra mid, sol high, astra top. Each task takes the cheapest tier that does it. It can also send one prompt to that model through an Anthropic-compatible gateway, so any chat,
Claude Code included, can have an OpenAI model draft or judge a piece of text and get plain text back.

  python3 scripts/alt_model.py resolve --lane creative                 # newest id on the gateway
  python3 scripts/alt_model.py resolve --family astra --source cursor  # newest id Cursor lists, with effort
  python3 scripts/alt_model.py ask --lane creative --prompt-file brief.md [--system "..."] [--max-tokens 4000]
  python3 scripts/alt_model.py ask --task voice-check --prompt-file draft.md
  python3 scripts/alt_model.py sync-codex [--dry-run]                  # set Codex's default model to the newest of codex_family

Sources: `gateway` (GET /v1/models on ANTHROPIC_BASE_URL, with the key from ANTHROPIC_API_KEY or the apiKeyHelper in
~/.claude/settings.json) and `cursor` (`agent --list-models`). `ask` prints the reply on stdout and one cost line on
stderr (list-price estimate from the gateway's price table when it publishes one). Exit 2 means the model or gateway
was unavailable, so a caller can fall back to a Claude model.

A task lane (routes.json `task_lanes`) says which tier a kind of work uses: voice checks cheap; generic writing, drafts a person
will read, prototype design plans and brainstorms mid. Claude Code subagents stay Claude-only; this is the
bridge for everything else.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROUTES = ROOT / ".claude" / "workflows" / "routes.json"
UNAVAILABLE = 2


def load_alt(routes_path: Path = ROUTES) -> dict:
    data = json.loads(routes_path.read_text(encoding="utf-8"))
    alt = data.get("alt_models")
    if not isinstance(alt, dict) or not alt.get("lanes"):
        raise SystemExit("routes.json has no alt_models.lanes")
    return alt


def version_key(text: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", text))


def newest(ids: list[str], family: str, provider: str = "gpt", effort: str = "") -> str | None:
    """Highest-version plain id of `family`. Cursor ids carry an effort suffix; the gateway's do not."""
    tail = rf"-{re.escape(effort)}" if effort else ""
    pattern = re.compile(rf"^{re.escape(provider)}-(\d+(?:\.\d+)?)-{re.escape(family)}{tail}$")
    hits = [(version_key(m.group(1)), i) for i in ids if (m := pattern.match(i))]
    return max(hits)[1] if hits else None


def gateway_credentials() -> tuple[str, str] | None:
    settings = {}
    try:
        settings = json.loads((Path.home() / ".claude" / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    base = os.environ.get("ANTHROPIC_BASE_URL") or (settings.get("env") or {}).get("ANTHROPIC_BASE_URL") or ""
    key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") or ""
    helper = settings.get("apiKeyHelper")
    if not key and helper:
        try:
            key = subprocess.run(helper, shell=True, capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            key = ""
    return (base.rstrip("/"), key) if base and key else None


def _headers(key: str) -> dict:
    return {"content-type": "application/json", "anthropic-version": "2023-06-01", "x-api-key": key,
            "authorization": "Bearer " + key}


def gateway_ids(creds=None) -> list[str]:
    creds = creds or gateway_credentials()
    if not creds:
        return []
    base, key = creds
    try:
        req = urllib.request.Request(base + "/v1/models?limit=1000", headers=_headers(key))
        return [m["id"] for m in json.load(urllib.request.urlopen(req, timeout=30)).get("data", [])]
    except (OSError, ValueError, KeyError):
        return []


def cursor_ids() -> list[str]:
    try:
        out = subprocess.run(["agent", "--list-models"], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [line.split(" - ")[0].strip() for line in out.splitlines() if " - " in line]


def resolve(family: str, source: str = "gateway", alt: dict | None = None, ids: list[str] | None = None) -> str | None:
    alt = alt or load_alt()
    provider = alt.get("provider", "gpt")
    if source == "cursor":
        effort = (alt.get("cursor_effort") or {}).get(family) or alt.get("cursor_effort_default", "high")
        return newest(ids if ids is not None else cursor_ids(), family, provider, effort)
    return newest(ids if ids is not None else gateway_ids(), family, provider)


def lane_family(alt: dict, lane: str = "", task: str = "") -> str:
    if task:
        lane = (alt.get("task_lanes") or {}).get(task, "")
        if not lane:
            raise SystemExit(f"task '{task}' has no lane in routes.json alt_models.task_lanes")
    if lane.startswith("claude:"):
        return lane  # a Claude alias: this task runs on Claude, not on a gateway model
    family = alt["lanes"].get(lane)
    if not family:
        raise SystemExit(f"lane '{lane}' is not in routes.json alt_models.lanes: {', '.join(alt['lanes'])}")
    return family


def prices(creds=None) -> dict:
    """{model id: (input $/MTok, output $/MTok)} when the gateway publishes it (the models endpoint may not)."""
    return {}


def ask(model: str, prompt: str, system: str = "", max_tokens: int = 4000, creds=None) -> tuple[str, dict]:
    if "ALT_MODEL_FAKE_REPLY" in os.environ:
        return os.environ["ALT_MODEL_FAKE_REPLY"], {"input_tokens": 1, "output_tokens": 1}
    creds = creds or gateway_credentials()
    if not creds:
        raise RuntimeError("no gateway credentials (set ANTHROPIC_BASE_URL and ANTHROPIC_API_KEY, or use apiKeyHelper)")
    base, key = creds
    body = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if system:
        body["system"] = system
    req = urllib.request.Request(base + "/v1/messages", data=json.dumps(body).encode(), headers=_headers(key))
    try:
        reply = json.load(urllib.request.urlopen(req, timeout=300))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"gateway {exc.code}: {exc.read()[:200]!r}") from exc
    except (OSError, ValueError) as exc:
        raise RuntimeError(str(exc)) from exc
    text = "".join(b.get("text", "") for b in reply.get("content", []) if b.get("type") == "text")
    return text, reply.get("usage", {})


def sync_codex(config: Path, alt: dict, ids: list[str] | None = None, dry_run: bool = False) -> tuple[str, str] | None:
    """Rewrite only the top-level `model = "..."` line of a Codex config. Returns (old, new), or None when nothing changes."""
    family = alt.get("codex_family")
    if not family:
        raise SystemExit("routes.json alt_models has no codex_family")
    new = resolve(family, "gateway", alt, ids)
    if not new:
        raise SystemExit(f"no {family} model is listed by the gateway; Codex config left alone")
    text = config.read_text(encoding="utf-8")
    head, sep, tail = text.partition("\n[")  # top-level keys end at the first table
    match = re.search(r'^model\s*=\s*"([^"]*)"', head, re.M)
    if not match:
        raise SystemExit("no top-level model = line in the Codex config")
    if match.group(1) == new:
        return None
    if not dry_run:
        config.with_name(config.name + ".bak-model").write_text(text, encoding="utf-8")
        config.write_text(head[:match.start(1)] + new + head[match.end(1):] + sep + tail, encoding="utf-8")
    return match.group(1), new


def ask_claude(alias: str, prompt: str, system: str = "") -> int:
    """One prompt on a Claude alias: no tools, no saved session. Same call shape as the voice judge's Claude fallback."""
    if "ALT_MODEL_FAKE_REPLY" in os.environ:
        print(os.environ["ALT_MODEL_FAKE_REPLY"])
        return 0
    cmd = ["claude", "-p", prompt, "--tools", "", "--strict-mcp-config", "--disable-slash-commands",
           "--system-prompt", system or "You are drafting a document. Reply with the draft only.",
           "--no-session-persistence", "--model", alias, "--permission-mode", "dontAsk"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=300, cwd="/tmp", stdin=subprocess.DEVNULL,
                             env={**os.environ, "SESSION_MEMORY_INTERNAL": "1"})
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"claude {alias} unavailable: {exc}", file=sys.stderr)
        return UNAVAILABLE
    if out.returncode or not out.stdout.strip():
        print(f"claude {alias} unavailable: {(out.stderr or out.stdout).strip()[:200]}", file=sys.stderr)
        return UNAVAILABLE
    sys.stdout.write(out.stdout if out.stdout.endswith("\n") else out.stdout + "\n")
    print(f"[claude {alias}]", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("resolve", "ask"):
        p = sub.add_parser(name)
        p.add_argument("--lane", default="")
        p.add_argument("--task", default="")
        p.add_argument("--family", default="")
        p.add_argument("--source", choices=("gateway", "cursor"), default="gateway")
    codex = sub.add_parser("sync-codex")
    codex.add_argument("--config", default=str(Path.home() / ".codex" / "config.toml"))
    codex.add_argument("--dry-run", action="store_true")
    sub.choices["ask"].add_argument("--prompt-file", required=True)
    sub.choices["ask"].add_argument("--system", default="")
    sub.choices["ask"].add_argument("--max-tokens", type=int, default=4000)
    args = ap.parse_args(argv)
    alt = load_alt()
    if args.cmd == "sync-codex":
        change = sync_codex(Path(args.config), alt, None, args.dry_run)
        print("Codex model already current" if change is None else f"Codex model: {change[0]} -> {change[1]}" + (" (dry run)" if args.dry_run else ""))
        return 0
    family = args.family or lane_family(alt, args.lane, args.task)
    if family.startswith("claude:"):
        alias = family.split(":", 1)[1]
        if args.cmd == "resolve":
            print(family)
            return 0
        return ask_claude(alias, Path(args.prompt_file).read_text(encoding="utf-8"), args.system)
    ids = [] if "ALT_MODEL_FAKE_REPLY" in os.environ and args.cmd == "ask" else None
    model = resolve(family, args.source, alt, ids) if ids is None else f"gpt-fake-{family}"
    if not model:
        print(f"no {family} model is listed by {args.source}", file=sys.stderr)
        return UNAVAILABLE
    if args.cmd == "resolve":
        print(model)
        return 0
    prompt = Path(args.prompt_file).read_text(encoding="utf-8")
    try:
        text, usage = ask(model, prompt, args.system, args.max_tokens)
    except RuntimeError as exc:
        print(f"alt model {model} unavailable: {exc}", file=sys.stderr)
        return UNAVAILABLE
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    print(f"[alt model {model}: {usage.get('input_tokens', 0)} in, {usage.get('output_tokens', 0)} out]", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
