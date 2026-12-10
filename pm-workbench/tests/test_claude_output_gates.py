"""Claude Code runs the shared output gates (.claude/hooks/output_gates.py over scripts/gates/common.py)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[1]
PROFILES = ("settings.json", "settings.core.json", "settings.full.json")
DRAFT = "outputs/weekly/2026-01-05-weekly-update.md"


class ClaudeOutputGates(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(KIT / "scripts" / "gates", self.root / "scripts" / "gates",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(KIT / ".claude" / "hooks", self.root / ".claude" / "hooks",
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(KIT / ".claude" / "output-kinds.json", self.root / ".claude" / "output-kinds.json")
        for name in ("output_kinds.py", "check_voice.py"):
            shutil.copy(KIT / "scripts" / name, self.root / "scripts" / name)
        rules = self.root / "reference" / "context" / "product-rules.json"
        rules.parent.mkdir(parents=True)
        rules.write_text(json.dumps({"rules": [
            {"id": "widget-quiet", "pattern": r"\bWidget\b.*\blaunch", "message": "Never announce Widget."}]}))
        (self.root / "outputs" / "weekly").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def hook(self, payload):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        return subprocess.run([sys.executable, str(self.root / ".claude/hooks/output_gates.py")],
                              input=json.dumps({"session_id": "s1", **payload}),
                              capture_output=True, text=True, env=env)

    def write(self, rel, text):
        (self.root / rel).write_text(text, encoding="utf-8")
        return self.hook({"hook_event_name": "PostToolUse", "tool_name": "Write",
                          "tool_input": {"file_path": str(self.root / rel)}})

    def stop(self):
        p = self.hook({"hook_event_name": "Stop", "stop_hook_active": False})
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout) if p.stdout.strip() else {}

    def test_failing_write_is_shown_to_claude(self):
        p = self.write(DRAFT, "# Update\n\nWidget launched this week.\n")
        self.assertEqual(p.returncode, 2)
        self.assertIn("Never announce Widget", p.stderr)

    def test_wrong_name_is_flagged_from_the_label_alone(self):
        """The check reads the "PM: <name>" label, so rewording the prose around it for another role cannot switch it off."""
        (self.root / ".claude" / "identity.json").write_text(json.dumps({"name": "Pat Example"}))
        for line in ("PM: Sam Other.", "PM (Sam Other)."):
            with self.subTest(line=line):
                p = self.write(DRAFT, f"# Update\n\n{line}\n")
                self.assertEqual(p.returncode, 2, p.stderr)
                self.assertIn("wrong PM name", p.stderr)
        self.assertEqual(self.write(DRAFT, "# Update\n\nPM: Pat Example.\n").returncode, 0)

    def test_clean_write_passes(self):
        self.assertEqual(self.write(DRAFT, "# Update\n\nShips in March.\n").returncode, 0)

    def test_stop_needs_the_draft_review_until_the_reviewer_runs(self):
        self.write(DRAFT, "# Update\n\nShips in March.\n")
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("draft-reviewer", out["reason"])
        self.assertEqual(self.stop(), {})
        self.write(DRAFT, "# Update\n\nShips in April.\n")
        self.hook({"hook_event_name": "PostToolUse", "tool_name": "Task",
                   "tool_input": {"subagent_type": "draft-reviewer", "prompt": f"Review `{DRAFT}`."}})
        self.assertEqual(self.stop(), {})

    def test_stop_sends_a_failing_file_back_once(self):
        self.write(DRAFT, "# Update\n\nWidget launched this week.\n")
        out = self.stop()
        self.assertIn("Never announce Widget", out.get("reason", ""))
        self.assertNotIn("Never announce Widget", self.stop().get("reason", ""))

    def test_working_notes_are_not_gated(self):
        (self.root / "outputs" / "daily").mkdir(parents=True)
        self.assertEqual(self.write("outputs/daily/2026-01-05-notes.md", "Widget launched.\n").returncode, 0)
        self.assertEqual(self.stop(), {})

    def test_web_search_capture_rejects_vendor_docs_only_and_accepts_forums(self):
        (self.root / "state" / "web-search").mkdir(parents=True)
        bad = self.write(
            "state/web-search/2026-01-05-topic.md",
            "# Topic — 2026-01-05\n## Queries run\n- q\n"
            "## Problems\n- https://docs.stripe.com/payments/acceptance\n"
            "## Users\n- https://help.shopify.com/en/manual/reports\n",
        )
        self.assertEqual(bad.returncode, 2)
        self.assertIn("vendor documentation", bad.stderr)
        good = self.write(
            "state/web-search/2026-01-05-topic.md",
            "# Topic — 2026-01-05\n## Queries run\n- q\n"
            "## Problems\n- https://community.shopify.com/t/example/123 (FETCHED)\n"
            "## Users\n- Store owners in https://www.reddit.com/r/ecommerce/comments/abc/x/ (FETCHED)\n",
        )
        self.assertEqual(good.returncode, 0, good.stderr)

    def test_every_profile_wires_writes_tasks_and_stop(self):
        for name in PROFILES:
            hooks = json.loads((KIT / ".claude" / name).read_text(encoding="utf-8"))["hooks"]
            with self.subTest(profile=name):
                post = [e.get("matcher", "") for e in hooks["PostToolUse"]
                        if any("output_gates.py" in h["command"] for h in e["hooks"])]
                self.assertIn("Write|Edit|MultiEdit", post)
                self.assertIn("Task|Agent", post)
                self.assertTrue(any("output_gates.py" in h["command"] for e in hooks["Stop"] for h in e["hooks"]))


if __name__ == "__main__":
    unittest.main()
