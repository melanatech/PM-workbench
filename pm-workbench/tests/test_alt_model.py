"""alt_model.py resolves a model FAMILY to the newest id a source lists, and never names a version in routes.json."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))
import alt_model  # noqa: E402

GATEWAY = ["gpt-5.6-sol", "gpt-6-sol", "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6-luna", "gpt-5.6-luna", "gpt-6.1-terra", "gpt-6.2-astra",
           "gpt-6-astra", "bedrock/gpt-5.6-sol", "gpt-5.5", "claude-haiku-5-5"]
CURSOR = ["gpt-5.6-sol-high", "gpt-5.6-sol-low", "gpt-5.6-luna-high", "gpt-5.6-terra-high", "gpt-5.5-high", "claude-opus-5-5-high"]


class Resolve(unittest.TestCase):
    def test_newest_version_of_each_family_wins(self):
        self.assertEqual(alt_model.newest(GATEWAY, "sol"), "gpt-6.2-sol")
        self.assertEqual(alt_model.newest(GATEWAY, "luna"), "gpt-6-luna")
        self.assertEqual(alt_model.newest(GATEWAY, "terra"), "gpt-6.1-terra")
        self.assertEqual(alt_model.newest(GATEWAY, "astra"), "gpt-6.2-astra")

    def test_a_release_that_is_not_listed_yet_is_not_invented(self):
        self.assertIsNone(alt_model.newest(["gpt-6-sol"], "astra"))

    def test_six_point_two_beats_six_point_ten_by_number_not_by_text(self):
        self.assertEqual(alt_model.newest(["gpt-6.9-sol", "gpt-6.10-sol", "gpt-6.2-sol"], "sol"), "gpt-6.10-sol")

    def test_cursor_ids_are_matched_with_their_effort(self):
        alt = alt_model.load_alt()
        self.assertEqual(alt_model.resolve("sol", "cursor", alt, CURSOR), "gpt-5.6-sol-high")
        self.assertIsNone(alt_model.resolve("astra", "cursor", alt, CURSOR))

    def test_a_prefixed_gateway_alias_is_not_picked(self):
        self.assertNotEqual(alt_model.newest(["bedrock/gpt-9-sol", "gpt-6-sol"], "sol"), "bedrock/gpt-9-sol")


class Routes(unittest.TestCase):
    def test_no_lane_or_task_names_a_version(self):
        alt = alt_model.load_alt()
        self.assertTrue(all(f.isalpha() for f in alt["lanes"].values()))

    def test_the_cheapest_tier_does_the_check_and_the_top_tier_is_never_a_default(self):
        alt = alt_model.load_alt()
        self.assertEqual(alt_model.lane_family(alt, task="voice-check"), "luna")
        for task in ("generic-writing", "human-facing-draft", "external-review-draft", "prototype-design-plan"):
            self.assertEqual(alt_model.lane_family(alt, task=task), "terra")
        self.assertEqual(alt_model.lane_family(alt, task="brainstorm"), "claude:sonnet")
        self.assertNotIn(alt["lanes"]["top"], {alt["lanes"][lane] for lane in alt["task_lanes"].values() if lane in alt["lanes"]})

    def test_an_unknown_task_or_lane_stops_with_a_message(self):
        alt = alt_model.load_alt()
        with self.assertRaises(SystemExit):
            alt_model.lane_family(alt, task="no-such-task")
        with self.assertRaises(SystemExit):
            alt_model.lane_family(alt, lane="no-such-lane")


class Fallback(unittest.TestCase):
    """A family a source does not list falls through routes.json alt_models.fallbacks, across families, to a Claude alias."""

    def setUp(self):
        self.alt = alt_model.load_alt()

    def chain(self, task):
        return alt_model.family_chain(self.alt, task=task)

    def test_pure_synthesis_defaults_to_sol_then_terra_then_claude_sonnet(self):
        self.assertEqual(alt_model.lane_family(self.alt, task="synthesis"), "sol")
        self.assertEqual(self.chain("synthesis"), ["sol", "terra", "claude:sonnet"])
        self.assertEqual(alt_model.pick(self.alt, self.chain("synthesis"), "gateway", GATEWAY), ("sol", "gpt-6.2-sol"))

    def test_synthesis_falls_to_terra_when_sol_is_not_listed(self):
        ids = [i for i in GATEWAY if not i.endswith("-sol")]
        self.assertEqual(alt_model.pick(self.alt, self.chain("synthesis"), "gateway", ids), ("terra", "gpt-6.1-terra"))

    def test_synthesis_falls_to_claude_sonnet_when_no_openai_family_is_listed(self):
        self.assertEqual(alt_model.pick(self.alt, self.chain("synthesis"), "gateway", ["claude-haiku-5-5"]), ("claude:sonnet", "claude:sonnet"))
        self.assertEqual(alt_model.pick(self.alt, self.chain("synthesis"), "cursor", []), ("claude:sonnet", "claude:sonnet"))

    def test_the_cursor_source_falls_back_the_same_way(self):
        ids = ["gpt-5.6-terra-high", "claude-opus-5-5-high"]
        self.assertEqual(alt_model.pick(self.alt, self.chain("synthesis"), "cursor", ids), ("terra", "gpt-5.6-terra-high"))

    def test_drafts_go_terra_then_claude_sonnet(self):
        for task in ("generic-writing", "human-facing-draft", "external-review-draft", "prototype-design-plan"):
            self.assertEqual(self.chain(task), ["terra", "claude:sonnet"], task)
        self.assertEqual(alt_model.pick(self.alt, self.chain("generic-writing"), "gateway", ["gpt-6-luna"]), ("claude:sonnet", "claude:sonnet"))

    def test_the_voice_check_goes_luna_then_claude_haiku(self):
        self.assertEqual(self.chain("voice-check"), ["luna", "claude:haiku"])
        self.assertEqual(alt_model.pick(self.alt, self.chain("voice-check"), "gateway", ["gpt-6.2-sol"]), ("claude:haiku", "claude:haiku"))
        self.assertEqual(alt_model.pick(self.alt, self.chain("voice-check"), "gateway", GATEWAY), ("luna", "gpt-6-luna"))

    def test_a_claude_task_and_an_explicit_family_have_no_chain(self):
        self.assertEqual(self.chain("brainstorm"), ["claude:sonnet"])
        self.assertEqual(alt_model.family_chain(self.alt, family="astra"), ["astra"])
        self.assertIsNone(alt_model.pick(self.alt, ["astra"], "gateway", ["gpt-6-sol"]))

    def test_every_fallback_names_a_family_or_a_claude_alias_and_never_a_version(self):
        for lane, later in self.alt["fallbacks"].items():
            self.assertIn(lane, self.alt["lanes"])
            for entry in later:
                self.assertTrue(entry in self.alt["lanes"].values() or entry in {"claude:haiku", "claude:sonnet"}, entry)

    def run_cli(self, *argv, ids_env=None):
        env = {**os.environ, "ALT_MODEL_AGENT": "/nonexistent-agent", "ANTHROPIC_BASE_URL": "http://127.0.0.1:9", "ANTHROPIC_API_KEY": "x",
               "ALT_MODEL_NO_COOLDOWN": "1"}
        return subprocess.run([sys.executable, str(KIT / "scripts" / "alt_model.py"), *argv], capture_output=True, text=True, env=env)

    def test_resolve_on_an_environment_with_no_openai_family_prints_the_claude_fallback(self):
        done = self.run_cli("resolve", "--task", "synthesis")
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "claude:sonnet"))
        self.assertIn("fallback: sol unavailable, using claude:sonnet", done.stderr)

    def test_no_fallback_stops_at_the_first_family(self):
        done = self.run_cli("resolve", "--task", "synthesis", "--no-fallback")
        self.assertEqual(done.returncode, alt_model.UNAVAILABLE)
        self.assertIn("no sol model is listed", done.stderr)


class KeyHelper(unittest.TestCase):
    """apiKeyHelper runs without a shell: tokens are split like a shell would and `~` is expanded."""

    def test_tilde_is_expanded_and_the_helper_runs_without_a_shell(self):
        with tempfile.TemporaryDirectory() as home:
            bin_dir = Path(home) / "bin"
            bin_dir.mkdir()
            helper = bin_dir / "helper"
            helper.write_text('#!/bin/sh\necho "key-$1"\n')
            helper.chmod(0o755)
            from unittest import mock
            with mock.patch.dict(os.environ, {"HOME": home}):
                calls = []
                real = subprocess.run

                def spy(*args, **kwargs):
                    calls.append(kwargs.get("shell", False))
                    return real(*args, **kwargs)

                with mock.patch.object(alt_model.subprocess, "run", spy):
                    self.assertEqual(alt_model.run_key_helper("~/bin/helper --flag"), "key---flag")
                self.assertEqual(calls, [False])

    def test_a_quoted_path_with_a_space_stays_one_token(self):
        with tempfile.TemporaryDirectory() as home:
            helper = Path(home) / "my bin" / "helper"
            helper.parent.mkdir()
            helper.write_text("#!/bin/sh\necho ok\n")
            helper.chmod(0o755)
            self.assertEqual(alt_model.run_key_helper(f'"{helper}"'), "ok")

    def test_malformed_missing_or_non_string_helpers_give_an_empty_key(self):
        for bad in ('echo "unbalanced', "", "   ", None, 7, ["echo", "x"], "/nonexistent/helper-xyz"):
            self.assertEqual(alt_model.run_key_helper(bad), "", repr(bad))


class WhyNotAuto(unittest.TestCase):
    def test_the_evidence_page_exists_and_the_command_prints_its_summary_and_path(self):
        self.assertTrue((KIT / "reference" / "model-routing-evidence.md").is_file())
        for name in ("why-not-auto", "evidence"):
            done = subprocess.run([sys.executable, str(KIT / "scripts" / "alt_model.py"), name], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("Auto cannot be audited", done.stdout)
            self.assertIn("reference/model-routing-evidence.md", done.stdout)

    def test_routes_json_points_at_the_evidence(self):
        routes = json.loads((KIT / ".claude" / "workflows" / "routes.json").read_text())
        self.assertEqual(routes["_evidence"].split(":")[1].split(" (")[0].strip(), "reference/model-routing-evidence.md")


class SyncCodex(unittest.TestCase):
    CONFIG = 'approval_policy = "never"\nmodel = "gpt-6.1-sol"\nmodel_provider = "gocode"\n\n[model_providers.gocode]\nname = "GoCode"\nmodel = "keep-me"\n'

    def run_sync(self, text, ids, dry=False):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.toml"
            cfg.write_text(text)
            change = alt_model.sync_codex(cfg, alt_model.load_alt(), ids, dry)
            return change, cfg.read_text(), (Path(tmp) / "config.toml.bak-model").exists()

    def test_only_the_top_level_model_line_changes_and_a_backup_is_kept(self):
        change, text, backed_up = self.run_sync(self.CONFIG, GATEWAY)
        self.assertEqual(change, ("gpt-6.1-sol", "gpt-6.2-sol"))
        self.assertIn('model = "gpt-6.2-sol"', text)
        self.assertIn('model = "keep-me"', text)
        self.assertTrue(backed_up)

    def test_dry_run_and_already_current_write_nothing(self):
        change, text, backed_up = self.run_sync(self.CONFIG, GATEWAY, dry=True)
        self.assertEqual(text, self.CONFIG)
        self.assertFalse(backed_up)
        change, _, _ = self.run_sync(self.CONFIG.replace("6.1-sol", "6.2-sol"), GATEWAY)
        self.assertIsNone(change)

    def test_an_unlisted_family_leaves_the_config_alone(self):
        with self.assertRaises(SystemExit):
            self.run_sync(self.CONFIG, ["gpt-6.2-terra"])


class Cli(unittest.TestCase):
    def test_a_claude_task_resolves_to_its_alias_and_runs_without_the_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = Path(tmp) / "p.md"
            prompt.write_text("Brainstorm.")
            script = str(KIT / "scripts" / "alt_model.py")
            env = {**os.environ, "ALT_MODEL_FAKE_REPLY": "Ideas."}
            self.assertEqual(subprocess.run([sys.executable, script, "resolve", "--task", "brainstorm"], capture_output=True, text=True, env=env).stdout.strip(), "claude:sonnet")
            out = subprocess.run([sys.executable, script, "ask", "--task", "brainstorm", "--prompt-file", str(prompt)], capture_output=True, text=True, env=env)
            self.assertEqual((out.returncode, out.stdout.strip()), (0, "Ideas."))

    def test_ask_prints_the_reply_and_exits_zero_with_a_fake_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            prompt = Path(tmp) / "p.md"
            prompt.write_text("Write one line.")
            env = {**os.environ, "ALT_MODEL_FAKE_REPLY": "A line."}
            out = subprocess.run([sys.executable, str(KIT / "scripts" / "alt_model.py"), "ask", "--task", "generic-writing", "--prompt-file", str(prompt)],
                                 capture_output=True, text=True, env=env)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(out.stdout.strip(), "A line.")
            self.assertIn("alt model", out.stderr)


FAKE_AGENT = """#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
open(os.environ["FAKE_ARGS"], "a").write(json.dumps(args) + "\\n")
mode = os.environ.get("FAKE_MODE", "ok")
def emit(**e): print(json.dumps(e), flush=True)
if mode == "hang":
    time.sleep(60)
if mode == "fail":
    sys.exit(1)
emit(type="tool_call", subtype="started", tool_call={"getMcpToolsToolCall": {}})
emit(type="tool_call", subtype="started", tool_call={"webSearchToolCall": {}})
emit(type="tool_call", subtype="started", tool_call={"webFetchToolCall": {}})
if mode == "shell":
    emit(type="tool_call", subtype="started", tool_call={"shellToolCall": {}})
    time.sleep(30)
if mode == "task":
    emit(type="tool_call", subtype="started", tool_call={"taskToolCall": {}})
    time.sleep(30)
if mode == "mcp":
    emit(type="tool_call", subtype="started", tool_call={"mcpToolCall": {}})
    time.sleep(30)
q = args[-1].split("Question: ", 1)[-1]
emit(type="result", result="Answer for: " + q + " ([source, Dec 1 2026](https://example.com/a))")
"""


class Search(unittest.TestCase):
    def setUp(self):
        import stat
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.agent = self.dir / "agent"
        self.agent.write_text(FAKE_AGENT)
        self.agent.chmod(self.agent.stat().st_mode | stat.S_IEXEC)
        self.args = self.dir / "args.jsonl"
        self.env = {**os.environ, "ALT_MODEL_AGENT": str(self.agent), "FAKE_ARGS": str(self.args)}

    def run_search(self, *argv, mode="ok"):
        cmd = [sys.executable, str(KIT / "scripts" / "alt_model.py"), "search", "--root", str(self.dir), *argv]
        return subprocess.run(cmd, capture_output=True, text=True, env={**self.env, "FAKE_MODE": mode})

    def calls(self):
        return [json.loads(l) for l in self.args.read_text().splitlines()] if self.args.exists() else []

    def agent_listing(self, models):
        """A fake `agent --list-models`: the search resolves its model through this."""
        script = self.agent.read_text().replace("args = sys.argv[1:]\n", "args = sys.argv[1:]\nif args == ['--list-models']:\n    print(" + repr("\n".join(m + " - x" for m in models)) + "); sys.exit(0)\n", 1)
        self.agent.write_text(script)

    def test_a_question_is_answered_on_the_web_search_lane_model(self):
        self.agent_listing(CURSOR)
        r = self.run_search("what do POS vendors offer for refunds?")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Answer for: what do POS vendors offer for refunds?", r.stdout)
        a = self.calls()[0]
        self.assertEqual(a[a.index("--model") + 1], "gpt-5.6-sol-high")
        for flag in ("-p", "--trust"):
            self.assertIn(flag, a)
        self.assertEqual(a[a.index("--mode") + 1], "ask")
        self.assertEqual(a[a.index("--sandbox") + 1], "enabled")
        self.assertIn("Do not run commands, start sub-tasks, open a browser", a[-1])

    def test_a_run_that_starts_a_shell_task_or_mcp_tool_is_killed_at_once(self):
        self.agent_listing(CURSOR)
        for mode in ("shell", "task", "mcp"):
            t0 = time.time()
            r = self.run_search("q", mode=mode)
            with self.subTest(mode=mode):
                self.assertEqual(r.returncode, 2)
                self.assertIn("stopped: the run started", r.stderr)
                self.assertLess(time.time() - t0, 15)

    def test_listing_mcp_tools_and_native_search_are_allowed(self):
        self.agent_listing(CURSOR)
        self.assertEqual(self.run_search("q").returncode, 0)

    def test_a_hung_run_is_killed_at_the_timeout_and_asks_for_native_search(self):
        self.agent_listing(CURSOR)
        r = self.run_search("q", "--timeout", "2", mode="hang")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no answer within 2 s", r.stderr)
        self.assertIn("native WebSearch", r.stderr)

    def test_a_failed_run_exits_2(self):
        self.agent_listing(CURSOR)
        self.assertEqual(self.run_search("q", mode="fail").returncode, 2)

    def test_timeout_or_crash_sets_cooldown_so_next_call_returns_at_once(self):
        self.agent_listing(CURSOR)
        r1 = self.run_search("q", "--timeout", "1", mode="hang")
        self.assertEqual(r1.returncode, 2)
        t0 = time.time()
        r2 = self.run_search("q", "--timeout", "30", mode="hang")
        self.assertEqual(r2.returncode, 2)
        self.assertIn("cooldown active", r2.stderr)
        self.assertLess(time.time() - t0, 3)
        self.assertEqual(len(self.calls()), 1)

    def test_several_questions_come_back_in_order_and_a_partial_batch_keeps_what_answered(self):
        self.agent_listing(CURSOR)
        r = self.run_search("first?", "second?")
        self.assertLess(r.stdout.index("## first?"), r.stdout.index("## second?"))
        self.assertEqual(len(self.calls()), 2)

    def test_out_writes_a_file_naming_the_model(self):
        self.agent_listing(CURSOR)
        self.run_search("q", "--out", "state/web-search/t.md")
        text = (self.dir / "state" / "web-search" / "t.md").read_text()
        self.assertIn("gpt-5.6-sol-high", text)
        self.assertIn("Answer for: q", text)

    def test_an_email_address_or_a_workspace_id_is_never_sent(self):
        self.agent_listing(CURSOR)
        for q in ("does a@example.com use it", "what happened with INIT-12", "see DEC-4"):
            with self.subTest(q=q):
                self.assertEqual(self.run_search(q).returncode, 1)
        self.assertEqual(self.calls(), [])
        (self.dir / "reference" / "context").mkdir(parents=True)
        (self.dir / "reference" / "context" / "systems-map.md").write_text("| Key prefix | Tool |\n|---|---|\n| WIDGET | Jira |\n")
        self.assertEqual(self.run_search("status of WIDGET-77").returncode, 1)
        self.assertEqual(self.run_search("a widget-12 bolt and the Dec-4 build").returncode, 0)

    def test_a_missing_engine_or_model_exits_2_without_crashing(self):
        env = {**self.env, "ALT_MODEL_AGENT": str(self.dir / "nope")}
        r = subprocess.run([sys.executable, str(KIT / "scripts" / "alt_model.py"), "search", "--root", str(self.dir), "q"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 2)
        self.assertIn("native WebSearch", r.stderr)

    def test_the_forbidden_tool_rule(self):
        for name in ("shellToolCall", "taskToolCall", "browserToolCall", "computerUseToolCall", "mcpToolCall", "editToolCall"):
            self.assertTrue(alt_model.forbidden_tool(name), name)
        for name in ("webSearchToolCall", "webFetchToolCall", "readToolCall", "grepToolCall", "getMcpToolsToolCall"):
            self.assertFalse(alt_model.forbidden_tool(name), name)

    def test_routes_json_has_a_web_search_lane_on_the_high_tier_and_nothing_automatic(self):
        alt = alt_model.load_alt()
        self.assertEqual(alt["task_lanes"]["web-search"], "high")
        self.assertEqual(alt_model.lane_family(alt, task="web-search"), "sol")
        routes = (KIT / ".claude" / "workflows" / "routes.json").read_text()
        self.assertNotIn("engine", json.dumps(json.loads(routes).get("web_search", {})))
        for name in ("settings.json", "settings.core.json", "settings.full.json"):
            hooks = json.loads((KIT / ".claude" / name).read_text())["hooks"]["PreToolUse"]
            routing = [e for e in hooks if "WebSearch" in e.get("matcher", "") and "gate_checkpoints" not in json.dumps(e)]
            self.assertEqual(routing, [], name)  # nothing reroutes Claude Code's own WebSearch


if __name__ == "__main__":
    unittest.main()
