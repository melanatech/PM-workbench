"""The guards for the failures the 2026-12-01 usage review found: script writes to registers, review loops,
oversized Haiku prompts, and bulk Jira or large Confluence writes without a preview."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
GUARD = KIT / ".claude" / "hooks" / "guard_runs.py"
REG_GUARD = KIT / "scripts" / "register_guard.py"
PROFILES = ("settings.json", "settings.core.json", "settings.full.json")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "registers").mkdir()
        rows = "id,name,status\n" + "".join(f"INIT-{i:03d},Item {i},open\n" for i in range(1, 21))
        (self.root / "registers" / "initiatives.csv").write_text(rows)
        (self.root / "registers" / "decisions.csv").write_text("id,decision\nDEC-001,a\nDEC-002,b\n")

    def tearDown(self):
        self._tmp.cleanup()

    def hook(self, tool, tool_input, session="s1"):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        return subprocess.run([sys.executable, str(GUARD)], input=json.dumps({"tool_name": tool, "tool_input": tool_input, "session_id": session}),
                              capture_output=True, text=True, env=env)

    def check(self, *extra):
        return subprocess.run([sys.executable, str(REG_GUARD), "check", "--root", str(self.root), *extra], capture_output=True, text=True)


class RegisterSnapshotAndRestore(Base):
    def test_a_script_that_empties_a_register_is_rolled_back(self):
        self.assertEqual(self.hook("Bash", {"command": "python3 scripts/fix.py registers/initiatives.csv"}).returncode, 0)
        snaps = list((self.root / "state" / "register-backups").iterdir())
        self.assertEqual(len(snaps), 1)
        (self.root / "registers" / "initiatives.csv").write_text("")  # the 2026-11 failure: the register emptied
        out = self.check()
        self.assertIn("RESTORED initiatives.csv", out.stdout)
        self.assertEqual(len((self.root / "registers" / "initiatives.csv").read_text().splitlines()), 21)
        self.assertTrue(list((self.root / "registers").glob("initiatives.damaged-*.csv")))

    def test_a_small_loss_is_reported_not_restored(self):
        self.hook("Bash", {"command": "python3 scripts/rotate.py registers/initiatives.csv"})
        lines = (self.root / "registers" / "initiatives.csv").read_text().splitlines()
        (self.root / "registers" / "initiatives.csv").write_text("\n".join(lines[:-3]) + "\n")
        out = self.check()
        self.assertEqual(out.returncode, 1)
        self.assertIn("not restored", out.stdout)
        self.assertEqual(len((self.root / "registers" / "initiatives.csv").read_text().splitlines()), 18)

    def test_a_changed_header_is_restored_and_dry_run_writes_nothing(self):
        self.hook("Bash", {"command": "sed -i '' 1d registers/decisions.csv"})
        (self.root / "registers" / "decisions.csv").write_text("DEC-001,a\nDEC-002,b\n")
        self.assertIn("WOULD RESTORE decisions.csv", self.check("--dry-run").stdout)
        self.assertEqual((self.root / "registers" / "decisions.csv").read_text().splitlines()[0], "DEC-001,a")
        self.assertIn("RESTORED decisions.csv", self.check().stdout)

    def test_reads_take_no_snapshot(self):
        for cmd in ("head registers/initiatives.csv", "wc -l registers/*.csv", "grep INIT-001 registers/initiatives.csv"):
            self.hook("Bash", {"command": cmd})
        self.assertFalse((self.root / "state" / "register-backups").exists())


class ReviewCap(Base):
    def review(self, draft="drafts/brief.md", session="s1"):
        return self.hook("Agent", {"subagent_type": "draft-reviewer", "model": "sonnet", "prompt": f"Review {draft}"}, session)

    def test_two_reviews_per_draft_per_chat_then_blocked(self):
        self.assertEqual(self.review().returncode, 0)
        self.assertEqual(self.review().returncode, 0)
        third = self.review()
        self.assertEqual(third.returncode, 2)
        self.assertIn("Review cap reached", third.stderr)

    def test_the_cap_is_per_draft_and_per_chat(self):
        self.review(); self.review()
        self.assertEqual(self.review(draft="drafts/other.md").returncode, 0)
        self.assertEqual(self.review(session="s2").returncode, 0)

    def test_files_named_as_sources_do_not_count_as_reviews(self):
        self.review(); self.review()
        other = self.hook("Agent", {"subagent_type": "draft-reviewer", "model": "sonnet",
                                    "prompt": "Review drafts/story.md. Check it against drafts/brief.md and drafts/story-number-ledger.md."})
        self.assertEqual(other.returncode, 0, other.stderr)

    def test_the_pm_can_lift_the_cap_for_a_while(self):
        self.review(); self.review()
        (self.root / "state").mkdir(exist_ok=True)
        soon = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        (self.root / "state" / "model-exceptions.json").write_text(json.dumps({"review_cap_until": soon}))
        self.assertEqual(self.review().returncode, 0)


class HaikuPromptSize(Base):
    def test_an_oversized_haiku_prompt_is_blocked_and_sonnet_is_not(self):
        big = "x" * 130_000
        blocked = self.hook("Agent", {"subagent_type": "general-purpose", "model": "haiku", "prompt": big})
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("Prompt is too long", blocked.stderr)
        self.assertEqual(self.hook("Agent", {"subagent_type": "general-purpose", "model": "sonnet", "prompt": big}).returncode, 0)
        self.assertEqual(self.hook("Agent", {"subagent_type": "general-purpose", "model": "haiku", "prompt": "small"}).returncode, 0)


class AtlassianPreview(Base):
    def test_a_bulk_jira_write_needs_a_saved_change_list(self):
        tool = "mcp__plugin_atlassian_atlassian__executeWrite"
        out = self.hook(tool, {"name": "bulkEditJiraIssues", "inputs": {"issues": ["A-1", "A-2"]}})
        self.assertEqual(out.returncode, 2)
        self.assertIn("dry_run", out.stderr)
        ok = self.hook(tool, {"name": "bulkEditJiraIssues", "inputs": {"issues": ["A-1"], "dry_run": "outputs/working/x.md"}})
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(self.hook(tool, {"name": "createJiraIssueLink", "inputs": {}}).returncode, 0)

    def test_a_large_confluence_update_needs_a_preview_first(self):
        tool = "mcp__plugin_atlassian_atlassian__updateConfluenceContent"
        body = {"format": "html", "value": "<p>" + "row " * 2000 + "</p>"}
        self.assertEqual(self.hook(tool, {"body": body}).returncode, 2)
        self.assertEqual(self.hook(tool, {"body": body, "dryRun": True}).returncode, 0)
        self.assertEqual(self.hook(tool, {"body": body, "versionMessage": "previewed: counts fix"}).returncode, 0)
        self.assertEqual(self.hook(tool, {"body": {"format": "html", "value": "<p>small</p>"}}).returncode, 0)


class Wiring(unittest.TestCase):
    def test_both_hooks_are_in_every_profile(self):
        for name in PROFILES:
            hooks = json.loads((KIT / ".claude" / name).read_text())["hooks"]
            self.assertIn("guard_runs.py", json.dumps(hooks["PreToolUse"]), name)
            self.assertIn("register_guard.py", json.dumps(hooks["PostToolUse"]), name)

    def test_the_roadmap_workflow_requires_stating_the_count_rule(self):
        text = (KIT / ".claude" / "workflows" / "roadmap-update.md").read_text()
        self.assertIn("roadmap-count-rule.md", text)
        self.assertIn("write the counting rule in the reply", text)


if __name__ == "__main__":
    unittest.main()
