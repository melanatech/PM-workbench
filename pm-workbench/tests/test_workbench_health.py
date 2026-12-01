"""workbench_health.py counts a workflow from three sources: the run log, plain-language chats, and output files."""
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]


class HealthCounts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "live"
        self.home = Path(self._tmp.name) / "home"
        (self.root / "scripts").mkdir(parents=True)
        shutil.copy(KIT / "scripts" / "workbench_health.py", self.root / "scripts")
        flows = self.root / ".claude" / "workflows"
        flows.mkdir(parents=True)
        (flows / "routes.json").write_text(json.dumps({"clusters": {
            "capture": {"process-inbox": {"path": "x", "model": "sonnet", "evidence": ["intake_status\\.py"]}},
            "report": {"workbench-health": {"path": "x", "model": "sonnet"},
                       "strategy-refresh": {"path": "x", "model": "opus", "evidence": ["outputs/strategy/"]}},
            "brief": {"meeting-prep": {"path": "x", "model": "sonnet"}}}}))
        (self.root / ".claude" / "commands").mkdir()
        (self.root / "CLAUDE.md").write_text("# rules\n")
        (self.root / "BACKLOG.md").write_text("- [ ] one item\n")
        (self.root / "logs").mkdir()
        with open(self.root / "logs" / "run-log.csv", "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["timestamp", "workflow", "approx_duration_min", "success", "note"])
            for name in ("capture:process-inbox", "process-inbox", "capture/process-inbox", "scheduled:inbox-watch", "report/strategy-refresh"):
                w.writerow(["2026-11-01T10:00:00", name, "", "ok", ""])
        proj = self.home / ".claude" / "projects" / ("-" + str(self.root).strip(os.sep).replace(os.sep, "-"))
        proj.mkdir(parents=True)
        typed = {"type": "user", "entrypoint": "claude-vscode", "message": {"content": "how is the workbench doing?"}}
        read = {"type": "assistant", "timestamp": "2026-12-01T10:00:00Z", "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": str(self.root / ".claude/workflows/workbench-health.md")}}]}}
        (proj / "chat.jsonl").write_text(json.dumps(typed) + "\n" + json.dumps(read) + "\n" + json.dumps(read) + "\n")
        # A chat that never names the workflow but runs its script counts too.
        ran = {"type": "assistant", "timestamp": "2026-12-02T10:00:00Z", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "cd /x && python3 scripts/intake_status.py --root ."}}]}}
        mention = {"type": "assistant", "timestamp": "2026-12-02T10:00:00Z", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": "grep -n outputs/strategy/ notes.md"}}]}}
        (proj / "plain.jsonl").write_text(json.dumps(typed) + "\n" + json.dumps(ran) + "\n" + json.dumps(mention) + "\n")
        (self.root / "outputs" / "strategy").mkdir(parents=True)
        (self.root / "outputs" / "strategy" / "2026-11-11-strategy.md").write_text("x")

    def tearDown(self):
        self._tmp.cleanup()

    def table(self):
        out = subprocess.run([sys.executable, str(self.root / "scripts" / "workbench_health.py")], capture_output=True, text=True,
                             env={**os.environ, "HOME": str(self.home)})
        self.assertEqual(out.returncode, 0, out.stderr)
        rows = {}
        for line in out.stdout.splitlines():
            if line.startswith("| /"):
                cells = [c.strip() for c in line.strip("|").split("|")]
                rows[cells[0]] = cells[1:]
        return out.stdout, rows

    def test_every_spelling_of_a_workflow_counts_as_one_name(self):
        _, rows = self.table()
        self.assertEqual(rows["/capture:process-inbox"][0], "4")
        self.assertEqual(rows["/report:strategy-refresh"][0], "1")

    def test_a_plain_language_chat_counts_once_per_workflow(self):
        _, rows = self.table()
        self.assertEqual(rows["/report:workbench-health"][1], "1")

    def test_running_the_workflows_script_counts_and_mentioning_a_path_does_not(self):
        _, rows = self.table()
        self.assertEqual(rows["/capture:process-inbox"][1], "1")
        self.assertEqual(rows["/report:strategy-refresh"][1], "0")

    def test_output_files_count_and_mark_the_workflow_used(self):
        out, rows = self.table()
        self.assertEqual(rows["/report:strategy-refresh"][2], "1")
        never = out.split("## Never run")[1].splitlines()[0]
        self.assertNotIn("strategy-refresh", never)
        self.assertNotIn("workbench-health", never)
        self.assertIn("meeting-prep", never)


if __name__ == "__main__":
    unittest.main()
