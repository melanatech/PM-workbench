"""remind_kit_change.py asks for a change-ledger row after an edit to a kit file, and stops once the ledger is written."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
HOOK = KIT / ".claude" / "hooks" / "remind_kit_change.py"


class RemindKitChange(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def edit(self, rel, session="s1"):
        payload = {"session_id": session, "tool_name": "Edit", "tool_input": {"file_path": str(self.root / rel)}}
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), capture_output=True, text=True,
                              env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})

    def test_a_non_kit_file_is_ignored(self):
        for rel in ("outputs/weekly/update.md", "registers/todos.csv", "state/notes.md", "tests/test_x.py"):
            self.assertEqual(self.edit(rel).returncode, 0, rel)

    def test_each_kit_location_asks_for_a_row(self):
        for session, rel in enumerate((".claude/hooks/x.py", ".claude/workflows/x.md", "scripts/x.py", "CLAUDE.md", "AGENTS.md")):
            result = self.edit(rel, session=f"s{session}")
            self.assertEqual(result.returncode, 2, rel)
            self.assertIn("state/kit-changes.csv", result.stderr)
            self.assertIn("kit_change_impact.py add", result.stderr)
            self.assertIn("judgment only", result.stderr)

    def test_reminder_repeats_every_fifth_edit_until_the_ledger_is_written(self):
        codes = [self.edit(f"scripts/file{n}.py").returncode for n in range(1, 7)]
        self.assertEqual(codes, [2, 0, 0, 0, 2, 0])
        (self.root / "state").mkdir(exist_ok=True)
        (self.root / "state" / "kit-changes.csv").write_text("date,id,summary,class,signal,baseline_value,commit\n", encoding="utf-8")
        self.assertEqual(self.edit("scripts/file7.py").returncode, 0)
        for n in range(8, 14):
            self.assertEqual(self.edit(f"scripts/file{n}.py").returncode, 0, "edits shortly after a ledger write belong to that row")

    def test_a_later_pass_asks_again(self):
        self.assertEqual(self.edit("scripts/a.py").returncode, 2)
        (self.root / "state").mkdir(exist_ok=True)
        ledger = self.root / "state" / "kit-changes.csv"
        ledger.write_text("date,id,summary,class,signal,baseline_value,commit\n", encoding="utf-8")
        self.assertEqual(self.edit("scripts/b.py").returncode, 0)
        marker = self.root / "state" / "hooks" / "kit-change-pending.json"
        data = json.loads(marker.read_text(encoding="utf-8"))
        data["s1"]["covered_until"] = 1  # the cover period has passed
        marker.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.edit("scripts/c.py").returncode, 2)

    def test_editing_the_ledger_clears_the_reminder(self):
        self.assertEqual(self.edit("scripts/a.py").returncode, 2)
        self.assertEqual(self.edit("state/kit-changes.csv").returncode, 0)
        self.assertEqual(self.edit("scripts/b.py").returncode, 0)

    def test_a_broken_payload_fails_open(self):
        result = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True,
                                env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})
        self.assertEqual(result.returncode, 0)

    def test_it_is_wired_in_the_full_profiles(self):
        for name in ("settings.json", "settings.full.json"):
            data = json.loads((KIT / ".claude" / name).read_text(encoding="utf-8"))
            groups = [group for group in data["hooks"]["PostToolUse"]
                      if any("remind_kit_change.py" in hook["command"] for hook in group["hooks"])]
            self.assertEqual(len(groups), 1, name)
            self.assertEqual(groups[0]["matcher"], "Write|Edit|MultiEdit")


if __name__ == "__main__":
    unittest.main()
