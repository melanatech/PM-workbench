"""The job card, restored 2026-12-01: a big job states its scope and gets the PM's OK before it writes or fans out."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
HOOK = KIT / ".claude" / "hooks" / "check_job_card.py"
PROFILES = ("settings.json", "settings.core.json", "settings.full.json")
CARD = """enforce: on
job: Groom the first 13 roadmap items
audience: the PM and the team
due: none
stop: Do not start a workstream that is not listed
streams: roadmap-grooming, prds
read: the PM's uploads, the roadmap page, repos/web-app
keep: quarters and owners on each item
assumptions: none
approved: {approved}
"""


class JobCardGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "scripts").mkdir()
        shutil.copy(KIT / "scripts" / "job_card.py", self.root / "scripts")
        (self.root / "state").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def card(self, approved="PM said go, 2026-12-01"):
        (self.root / "state" / "job-card.md").write_text(CARD.format(approved=approved))

    def hook(self, tool, tool_input, session="s1", env_extra=None):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), **(env_extra or {})}
        env.pop("PM_SCHEDULED_TASK", None)
        env.update(env_extra or {})
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"tool_name": tool, "tool_input": tool_input, "session_id": session}),
                              capture_output=True, text=True, env=env)

    def write(self, path):
        return self.hook("Write", {"file_path": str(self.root / path), "content": "x"})

    def test_a_gated_write_without_a_card_is_blocked(self):
        out = self.write("outputs/roadmap-grooming/plan.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("job-card.md is missing", out.stderr)

    def test_an_unapproved_card_blocks_and_an_approved_one_passes(self):
        self.card(approved="pending")
        self.assertIn("not approved", self.write("outputs/roadmap-grooming/plan.md").stderr)
        self.card()
        self.assertEqual(self.write("outputs/roadmap-grooming/plan.md").returncode, 0)

    def test_a_write_outside_the_streams_is_blocked(self):
        self.card()
        out = self.write("outputs/launches/x/notes.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("workstream not on the job card", out.stderr)

    def test_a_card_missing_its_scope_lines_is_blocked(self):
        (self.root / "state" / "job-card.md").write_text("enforce: on\njob: x\naudience: y\nstop: z\nstreams: drafts\napproved: go\n")
        out = self.write("drafts/brief.md")
        self.assertIn("read", out.stderr)
        self.assertIn("keep", out.stderr)

    def test_ungated_writes_pass_without_a_card(self):
        for path in ("outputs/daily/x.md", "outputs/usage/x.md", "registers/todos.csv", "state/notes.md"):
            self.assertEqual(self.write(path).returncode, 0, path)

    def test_the_second_subagent_needs_the_card_but_reviewers_do_not(self):
        agent = {"subagent_type": "general-purpose", "model": "sonnet", "prompt": "x"}
        self.assertEqual(self.hook("Agent", agent).returncode, 0)
        second = self.hook("Agent", agent)
        self.assertEqual(second.returncode, 2)
        self.assertIn("JOB CARD NEEDED", second.stderr)
        self.assertEqual(self.hook("Agent", {"subagent_type": "draft-reviewer", "prompt": "x"}).returncode, 0)
        self.card()
        self.assertEqual(self.hook("Agent", agent).returncode, 0)

    def test_scheduled_runs_are_exempt(self):
        out = self.hook("Write", {"file_path": str(self.root / "drafts/brief.md")}, env_extra={"PM_SCHEDULED_TASK": "inbox-watch"})
        self.assertEqual(out.returncode, 0)

    def test_wired_in_every_profile(self):
        for name in PROFILES:
            self.assertIn("check_job_card.py", json.dumps(json.loads((KIT / ".claude" / name).read_text())["hooks"]["PreToolUse"]), name)


if __name__ == "__main__":
    unittest.main()
