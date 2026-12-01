"""alt_model.py resolves a model FAMILY to the newest id a source lists, and never names a version in routes.json."""
import json
import os
import subprocess
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()
