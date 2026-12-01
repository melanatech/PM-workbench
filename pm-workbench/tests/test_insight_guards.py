"""Guards from the 2026-12 usage reviews: a done claim needs a check, and a value the PM set is not changed unasked."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
DONE = KIT / ".claude" / "hooks" / "check_done_claims.py"
SETV = KIT / ".claude" / "hooks" / "guard_set_values.py"
PROFILES = ("settings.json", "settings.core.json", "settings.full.json")


def transcript(path, reply, calls=()):
    rows = [{"type": "user", "message": {"content": [{"type": "text", "text": "fix it"}]}}]
    if calls:
        rows.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": n, "input": i} for n, i in calls]}})
    rows.append({"type": "assistant", "message": {"content": [{"type": "text", "text": reply}]}})
    path.write_text("\n".join(json.dumps(r) for r in rows))


class DoneClaims(unittest.TestCase):
    def run_hook(self, reply, calls=(), again=False):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp) / "t.jsonl"
            transcript(t, reply, calls)
            env = {**os.environ, "CLAUDE_PROJECT_DIR": tmp}
            first = subprocess.run([sys.executable, str(DONE)], input=json.dumps({"transcript_path": str(t)}),
                                   capture_output=True, text=True, env=env)
            if not again:
                return first
            return first, subprocess.run([sys.executable, str(DONE)], input=json.dumps({"transcript_path": str(t)}),
                                         capture_output=True, text=True, env=env)

    def blocked(self, out):
        return out.stdout.strip() and json.loads(out.stdout).get("decision") == "block"

    def test_an_unchecked_done_claim_is_sent_back_once(self):
        first, second = self.run_hook("I've fixed the counts on the page.", again=True)
        self.assertTrue(self.blocked(first))
        self.assertFalse(self.blocked(second))

    def test_a_claim_with_a_check_in_the_same_turn_passes(self):
        self.assertFalse(self.blocked(self.run_hook("All fixed: 12 tests pass.", [("Bash", {"command": "python3 -m unittest tests.x"})])))
        self.assertFalse(self.blocked(self.run_hook("It's pushed.", [("Bash", {"command": "git status -sb"})])))
        self.assertFalse(self.blocked(self.run_hook("Fixed the page.", [("Edit", {"file_path": "a.md"}), ("Read", {"file_path": "a.md"})])))

    def test_a_hedged_claim_or_no_claim_passes(self):
        self.assertFalse(self.blocked(self.run_hook("I fixed the file, but the push is not verified.")))
        self.assertFalse(self.blocked(self.run_hook("Here is the plan for the review.")))

    def test_the_hook_is_wired_in_every_profile(self):
        for name in PROFILES:
            self.assertIn("check_done_claims.py", json.dumps(json.loads((KIT / ".claude" / name).read_text())["hooks"]["Stop"]), name)


class SetValues(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "reference" / "context").mkdir(parents=True)
        (self.root / "reference" / "context" / "set-values.json").write_text(json.dumps({"values": [
            {"key": "PROJ-7", "field": "quarter", "value": "Q4", "note": "planning call"},
            {"key": "PROJ-9", "field": "status", "value": "Done"}]}))

    def tearDown(self):
        self._tmp.cleanup()

    def hook(self, tool_input, tool="mcp__plugin_atlassian_atlassian__editJiraIssue"):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        return subprocess.run([sys.executable, str(SETV)], input=json.dumps({"tool_name": tool, "tool_input": tool_input}),
                              capture_output=True, text=True, env=env)

    def test_moving_a_set_quarter_is_blocked_and_keeping_it_passes(self):
        out = self.hook({"issueIdOrKey": "PROJ-7", "fields": {"Target quarter": "Q1"}})
        self.assertEqual(out.returncode, 2)
        self.assertIn("quarter = Q4", out.stderr)
        self.assertEqual(self.hook({"issueIdOrKey": "PROJ-7", "fields": {"Target quarter": "Q4"}}).returncode, 0)

    def test_reopening_a_done_item_is_blocked(self):
        out = self.hook({"issueIdOrKey": "PROJ-9", "transitionName": "Reopen"}, tool="mcp__plugin_atlassian_atlassian__transitionJiraIssue")
        self.assertEqual(out.returncode, 2)

    def test_an_approved_change_and_an_unlisted_item_pass(self):
        self.assertEqual(self.hook({"issueIdOrKey": "PROJ-7", "fields": {"Target quarter": "Q1"}, "change_approved": "PROJ-7 quarter"}).returncode, 0)
        self.assertEqual(self.hook({"issueIdOrKey": "PROJ-8", "fields": {"Target quarter": "Q1"}}).returncode, 0)

    def test_reads_are_not_checked(self):
        self.assertEqual(self.hook({"issueIdOrKey": "PROJ-7"}, tool="mcp__plugin_atlassian_atlassian__getJiraIssue").returncode, 0)


if __name__ == "__main__":
    unittest.main()
