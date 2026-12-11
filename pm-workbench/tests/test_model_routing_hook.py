"""Model routing is enforced for every chat: an Agent call that is not on a routed model is blocked."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
HOOK = KIT / ".claude" / "hooks" / "enforce_model_routing.py"
COST = KIT / ".claude" / "hooks" / "turn_cost.py"
PROFILES = ("settings.json", "settings.core.json", "settings.full.json")


def make_root(tmp):
    root = Path(tmp)
    agents = root / ".claude" / "agents"
    agents.mkdir(parents=True)
    (agents / "workflow-runner.md").write_text("---\nname: workflow-runner\nmodel: sonnet\n---\nx\n")
    (agents / "draft-reviewer.md").write_text("---\nname: draft-reviewer\nmodel: opus\n---\nx\n")
    (agents / "no-model.md").write_text("---\nname: no-model\n---\nx\n")
    flows = root / ".claude" / "workflows"
    flows.mkdir()
    (flows / "routes.json").write_text(json.dumps({"clusters": {
        "build": {"prd-package": {"model": "opus"}, "launch-package": {"model": "sonnet"}},
        "brief": {"daily-brief": {"model": "haiku"}}}}))
    return root


def with_class(tool_input):
    """Give a call the Task class line a real call needs, unless it already has one or is a non-agent payload."""
    if not isinstance(tool_input, dict) or "prompt" not in tool_input or "Task class" in str(tool_input["prompt"]):
        return tool_input
    asked = str(tool_input.get("model") or "")
    name = "architecture" if "opus" in asked or any(t in asked for t in ("carbon", "argon", "neon", "pro")) else (
        "read" if any(t in asked for t in ("haiku", "flash", "luna")) else "draft")
    return {**tool_input, "prompt": str(tool_input["prompt"]) + "\nTask class: " + name}


def call(root, tool_input, raw=False):
    tool_input = tool_input if raw else with_class(tool_input)
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(root)}
    return subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"tool_name": "Agent", "tool_input": tool_input}),
                          capture_output=True, text=True, env=env)


class RoutingIsEnforced(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_root(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def blocked(self, tool_input):
        out = call(self.root, tool_input)
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("MODEL ROUTING", out.stderr)
        return out.stderr

    def allowed(self, tool_input):
        out = call(self.root, tool_input)
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_general_purpose_without_a_model_is_blocked(self):
        self.blocked({"prompt": "do work", "subagent_type": "general-purpose"})

    def test_omitted_agent_type_without_a_model_is_blocked(self):
        self.blocked({"prompt": "do work"})

    def test_fork_is_blocked_because_it_inherits_the_chat_model(self):
        self.assertIn("fork", self.blocked({"prompt": "x", "subagent_type": "fork"}))

    def test_general_purpose_on_sonnet_or_haiku_is_allowed(self):
        self.allowed({"prompt": "x", "subagent_type": "general-purpose", "model": "sonnet"})
        self.allowed({"prompt": "x", "subagent_type": "general-purpose", "model": "haiku"})
        self.allowed({"prompt": "x", "subagent_type": "general-purpose", "model": "claude-haiku-5-5"})

    def test_opus_without_a_reason_is_blocked(self):
        self.blocked({"prompt": "revise the slice", "subagent_type": "general-purpose", "model": "opus"})

    def test_fable_is_always_blocked(self):
        self.blocked({"prompt": "x", "model": "claude-fable-5-2"})

    def test_unknown_model_is_blocked(self):
        self.blocked({"prompt": "x", "model": "gpt-5"})

    def test_agent_file_model_counts_when_none_is_passed(self):
        self.allowed({"prompt": "x", "subagent_type": "workflow-runner"})
        self.allowed({"prompt": "x", "subagent_type": "draft-reviewer"})
        self.blocked({"prompt": "x", "subagent_type": "no-model"})

    def test_user_level_agent_files_count(self):
        home = Path(self._tmp.name) / "home"
        (home / ".claude" / "agents").mkdir(parents=True)
        (home / ".claude" / "agents" / "session-reader.md").write_text("---\nname: session-reader\nmodel: sonnet\n---\nx\n")
        out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"tool_name": "Agent", "tool_input": {"prompt": "x", "subagent_type": "session-reader"}}),
                             capture_output=True, text=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "HOME": str(home)})
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_plugin_agent_with_no_model_must_be_given_one(self):
        self.blocked({"prompt": "x", "subagent_type": "someplugin:reader"})
        self.allowed({"prompt": "x", "subagent_type": "someplugin:reader", "model": "haiku"})

    def test_workflow_runner_must_use_the_routes_json_model(self):
        self.blocked({"prompt": "Run .claude/workflows/daily-brief.md", "subagent_type": "workflow-runner", "model": "sonnet"})
        self.allowed({"prompt": "Run .claude/workflows/daily-brief.md", "subagent_type": "workflow-runner", "model": "haiku"})

    def test_opus_is_allowed_for_a_workflow_routed_to_opus(self):
        self.allowed({"prompt": "Run .claude/workflows/prd-package.md", "subagent_type": "workflow-runner", "model": "opus"})

    def test_opus_runner_for_a_sonnet_workflow_needs_a_deep_run(self):
        prompt = "Run .claude/workflows/launch-package.md"
        self.blocked({"prompt": prompt, "subagent_type": "workflow-runner", "model": "opus"})
        self.allowed({"prompt": prompt + " Execution mode: deep", "subagent_type": "workflow-runner", "model": "opus"})

    def test_pm_exception_unlocks_opus_and_fork_until_it_expires(self):
        state = self.root / "state"
        state.mkdir()
        soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        (state / "model-exceptions.json").write_text(json.dumps({"opus_until": soon, "fork_until": soon}))
        self.allowed({"prompt": "x", "model": "opus"})
        self.allowed({"prompt": "x", "subagent_type": "fork"})
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        (state / "model-exceptions.json").write_text(json.dumps({"opus_until": past}))
        self.blocked({"prompt": "x", "model": "opus"})

    def test_non_agent_payload_and_garbage_fail_open(self):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        out = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0)
        self.allowed({"command": "ls"})

    def test_every_decision_is_logged(self):
        call(self.root, {"prompt": "x", "model": "haiku", "description": "read files"})
        call(self.root, {"prompt": "x", "model": "opus"})
        rows = [json.loads(l) for l in (self.root / "state" / "hooks" / "model-routing-log.jsonl").read_text().splitlines()]
        self.assertEqual([r["allowed"] for r in rows], [True, False])

    def test_the_hook_is_wired_in_every_settings_profile(self):
        for name in PROFILES:
            text = json.dumps(json.loads((KIT / ".claude" / name).read_text())["hooks"]["PreToolUse"])
            self.assertIn("enforce_model_routing.py", text, name)


class TaskClasses(unittest.TestCase):
    """Calls whose model the kit does not decide must carry `Task class:`; the class sets the highest tier allowed."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_root(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def go(self, prompt, model, kind="general-purpose"):
        return call(self.root, {"prompt": prompt, "subagent_type": kind, "model": model}, raw=True)

    def test_a_missing_or_unknown_class_is_blocked_and_lists_the_classes(self):
        for prompt in ("do the work", "Task class: wizardry"):
            out = self.go(prompt, "sonnet")
            self.assertEqual(out.returncode, 2, out.stderr)
            self.assertIn("Task class", out.stderr)
            self.assertIn("code-edit", out.stderr)
            self.assertIn("haiku: read", out.stderr)

    def test_a_model_above_the_class_tier_is_blocked(self):
        out = self.go("Task class: read", "sonnet")
        self.assertEqual(out.returncode, 2)
        self.assertIn("haiku-tier", out.stderr)
        self.assertEqual(self.go("Task class: code-edit", "opus\nOpus reason: x").returncode, 2)

    def test_a_model_at_or_below_the_class_tier_is_allowed_and_below_is_logged(self):
        self.assertEqual(self.go("Task class: code-edit", "sonnet").returncode, 0)
        self.assertEqual(self.go("Task class: code-edit", "haiku").returncode, 0)
        rows = [json.loads(l) for l in (self.root / "state" / "hooks" / "model-routing-log.jsonl").read_text().splitlines()]
        self.assertIn("below class tier", rows[-1]["reason"])
        self.assertEqual(self.go("Task class: architecture", "sonnet").returncode, 0)

    def test_an_opus_class_call_needs_an_opus_reason_or_a_user_exception(self):
        out = self.go("Task class: architecture", "opus")
        self.assertEqual(out.returncode, 2)
        self.assertIn("Opus reason", out.stderr)
        self.assertEqual(self.go("Task class: architecture\nOpus reason: sonnet cannot hold the cross-team dependency graph.", "opus").returncode, 0)
        state = self.root / "state"
        state.mkdir(exist_ok=True)
        soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        (state / "model-exceptions.json").write_text(json.dumps({"opus_until": soon}))
        self.assertEqual(self.go("Task class: final-review", "opus").returncode, 0)

    def test_kit_decided_calls_need_no_class_line(self):
        self.assertEqual(self.go("x", None, "draft-reviewer").returncode, 0)  # agent file pins opus
        self.assertEqual(self.go("Run .claude/workflows/meeting-prep.md", "haiku", "workflow-runner").returncode, 0)

    def test_routes_json_carries_the_class_map(self):
        routes = json.loads((KIT / ".claude" / "workflows" / "routes.json").read_text())
        self.assertIn("_task_classes_note", routes)
        self.assertEqual(routes["task_classes"]["code-edit"], "sonnet")
        self.assertEqual(routes["task_classes"]["lookup"], "haiku")
        self.assertEqual(routes["task_classes"]["final-review"], "opus")


class TurnCost(unittest.TestCase):
    def test_reports_the_turn_by_model_and_survives_bad_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "abc.jsonl"
            rows = [
                {"type": "user", "timestamp": "2026-12-01T10:00:00Z", "message": {"content": "do it"}},
                {"type": "assistant", "timestamp": "2026-12-01T10:00:05Z", "uuid": "1",
                 "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 1000, "output_tokens": 1000}}},
                {"type": "assistant", "timestamp": "2026-12-01T10:00:06Z", "uuid": "2",
                 "message": {"id": "m1", "model": "claude-opus-5-5", "usage": {"input_tokens": 1000, "output_tokens": 2000}}},
            ]
            transcript.write_text("\n".join(json.dumps(r) for r in rows))
            env = {**os.environ, "CLAUDE_PROJECT_DIR": tmp}
            out = subprocess.run([sys.executable, str(COST)], input=json.dumps({"transcript_path": str(transcript), "session_id": "s"}),
                                 capture_output=True, text=True, env=env)
            self.assertEqual(out.returncode, 0, out.stderr)
            message = json.loads(out.stdout)["systemMessage"]
            self.assertIn("This turn", message)
            self.assertIn("opus $0.04", message)  # one response counted once: 1000*4/1e6 + 2000*20/1e6
            bad = subprocess.run([sys.executable, str(COST)], input="nope", capture_output=True, text=True, env=env)
            self.assertEqual(bad.returncode, 0)

    def test_wired_as_a_stop_hook_in_every_profile(self):
        for name in PROFILES:
            self.assertIn("turn_cost.py", json.dumps(json.loads((KIT / ".claude" / name).read_text())["hooks"]["Stop"]), name)


if __name__ == "__main__":
    unittest.main()


class GeminiTiersAndCursorTask(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = make_root(self._tmp.name)
        (self.root / ".claude" / "agents" / "cheap-reader.md").write_text("---\nname: cheap-reader\nmodel: haiku\n---\nx\n")

    def tearDown(self):
        self._tmp.cleanup()

    def run_hook(self, payload):
        payload = {**payload, "tool_input": with_class(payload.get("tool_input"))}
        if isinstance(payload["tool_input"], dict) and isinstance(payload["tool_input"].get("arguments"), dict):
            payload["tool_input"] = {**payload["tool_input"], "arguments": with_class(payload["tool_input"]["arguments"])}
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True, env=env)

    def test_gemini_tiers_follow_measured_cost(self):
        expected = {"gemini-4-carbon-high": 2, "gemini-4-argon": 2, "gemini-4-neon": 2, "gemini-3.1-pro": 2,
                    "gemini-2.5-pro": 2, "gemini-4-hydrogen": 0, "gemini-3-flash": 0, "gemini-2.5-flash": 0}
        for slug, code in expected.items():
            out = self.run_hook({"tool_name": "Task", "tool_input": {"prompt": "x", "model": slug}})
            self.assertEqual(out.returncode, code, (slug, out.stderr))

    def test_carbon_is_never_sonnet(self):
        sys.path.insert(0, str(KIT / ".claude" / "hooks"))
        import importlib
        hook = importlib.import_module("enforce_model_routing")
        for slug in ("gemini-4-carbon", "gemini-4-carbon-high", "gemini-4-argon-low", "gemini-4-neon-medium"):
            self.assertEqual(hook.tier(slug), "opus", slug)

    def test_alt_model_and_hook_agree(self):
        sys.path.insert(0, str(KIT / ".claude" / "hooks"))
        sys.path.insert(0, str(KIT / "scripts"))
        import importlib
        hook = importlib.import_module("enforce_model_routing")
        alt = importlib.import_module("alt_model")
        for family, claude_tier in alt.CLAUDE_TIER_OF_FAMILY.items():
            self.assertEqual(hook.tier(f"x-1-{family}-high"), claude_tier, family)

    def test_call_dynamic_tool_task_is_enforced(self):
        wrapped = lambda args: {"tool_name": "CallDynamicTool", "tool_input": {"namespace": "cursor", "toolName": "Task", "arguments": args}}
        out = self.run_hook(wrapped({"prompt": "x", "model": "gemini-4-carbon"}))
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertEqual(self.run_hook(wrapped({"prompt": "x", "model": "gemini-4-hydrogen"})).returncode, 0)
        self.assertEqual(self.run_hook(wrapped({"prompt": "x"})).returncode, 2)  # no model, general-purpose
        other = self.run_hook({"tool_name": "CallDynamicTool", "tool_input": {"toolName": "WebFetch", "arguments": {"url": "u"}}})
        self.assertEqual(other.returncode, 0)

    def test_haiku_pinned_agent_cannot_be_raised_without_an_exception(self):
        self.assertEqual(self.run_hook({"tool_input": {"prompt": "x", "subagent_type": "cheap-reader"}}).returncode, 0)
        self.assertEqual(self.run_hook({"tool_input": {"prompt": "x", "subagent_type": "cheap-reader", "model": "haiku"}}).returncode, 0)
        for model in ("sonnet", "opus", "gemini-4-carbon"):
            out = self.run_hook({"tool_input": {"prompt": "x", "subagent_type": "cheap-reader", "model": model}})
            self.assertEqual(out.returncode, 2, (model, out.stderr))
            self.assertIn("pins haiku", out.stderr)
        explore = self.run_hook({"tool_input": {"prompt": "x", "subagent_type": "explore", "model": "sonnet"}})
        self.assertEqual(explore.returncode, 2)
        state = self.root / "state"
        state.mkdir(exist_ok=True)
        soon = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        (state / "model-exceptions.json").write_text(json.dumps({"sonnet_until": soon}))
        self.assertEqual(self.run_hook({"tool_input": {"prompt": "x", "subagent_type": "cheap-reader", "model": "sonnet"}}).returncode, 0)
        self.assertEqual(self.run_hook({"tool_input": {"prompt": "x", "subagent_type": "cheap-reader", "model": "opus"}}).returncode, 2)


class OpusNeedsAnEstimateAndAYes(unittest.TestCase):
    def test_the_block_message_carries_the_estimate_and_how_to_grant_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = make_root(tmp)
            out = call(root, {"prompt": "x", "subagent_type": "general-purpose", "model": "opus"})
            self.assertEqual(out.returncode, 2)
            self.assertIn("estimate", out.stderr.lower())
            self.assertIn("model-exceptions.json", out.stderr)


class FileDigest(unittest.TestCase):
    def test_digest_has_outline_line_numbers_and_marked_rules_and_goes_stale(self):
        digest = KIT / "scripts" / "file_digest.py"
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "PLAN.md"
            src.write_text("# Plan\n\nThis plan covers the roadmap items for Q4 and Q1.\n\n## Rules\n\n- Never reopen a Done item.\n\n"
                           "## Items\n\nItem one ships first and needs design before backend.\n" + ("filler line\n" * 2000))
            out = subprocess.run([sys.executable, str(digest), str(src)], capture_output=True, text=True)
            self.assertEqual(out.returncode, 0, out.stderr)
            text = (Path(tmp) / "PLAN.digest.md").read_text()
            self.assertIn("L5-", text)
            self.assertIn("**Rules**", text)
            self.assertIn("Never reopen a Done item", text)
            self.assertLess(len(text), 8 * 1024 + 200)
            self.assertEqual(subprocess.run([sys.executable, str(digest), str(src), "--check"], capture_output=True).returncode, 0)
            os.utime(src, (time.time() + 60, time.time() + 60))
            self.assertEqual(subprocess.run([sys.executable, str(digest), str(src), "--check"], capture_output=True).returncode, 1)
