"""An Opus main session plans and orchestrates; it does not edit work files or run mutating shell commands."""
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
HOOK = KIT / ".claude" / "hooks" / "enforce_orchestrator.py"
PROFILES = ("settings.json", "settings.core.json", "settings.full.json")


class OrchestratorGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "ws"
        self.home = base / "home"
        (self.root / "scripts").mkdir(parents=True)
        (self.root / "state").mkdir()
        self.home.mkdir()
        shutil.copy(KIT / "scripts" / "job_card.py", self.root / "scripts")
        shutil.copy(KIT / ".claude" / "hooks" / "_common.py", self.root / "_common.py")
        self.transcript = base / "chat.jsonl"
        self.model("claude-opus-5-5")

    def tearDown(self):
        self._tmp.cleanup()

    def model(self, name):
        rows = [{"type": "user", "message": {"content": "hi"}},
                {"type": "assistant", "message": {"model": name, "content": []}}]
        self.transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def run_hook(self, tool, tool_input, switch="1", **extra):
        data = {"tool_name": tool, "tool_input": tool_input, "session_id": "s1", "transcript_path": str(self.transcript), **extra}
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "HOME": str(self.home)}
        env.pop("PM_SCHEDULED_TASK", None)
        env.pop("PM_ORCHESTRATOR_ONLY", None)
        if switch is not None:
            env["PM_ORCHESTRATOR_ONLY"] = switch
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(data), capture_output=True, text=True, env=env)

    def write(self, path, **extra):
        return self.run_hook("Write", {"file_path": str(path), "content": "x"}, **extra)

    def bash(self, command, **extra):
        return self.run_hook("Bash", {"command": command}, **extra)

    def assertBlocked(self, out):
        self.assertEqual(out.returncode, 2, out.stdout + out.stderr)
        self.assertIn("ORCHESTRATOR", out.stderr)

    def assertAllowed(self, out):
        self.assertEqual(out.returncode, 0, out.stderr)

    def grant(self, hours=2):
        until = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
        (self.root / "state" / "model-exceptions.json").write_text(json.dumps({"inline_until": until, "reason": "test"}))

    def test_opus_main_session_is_blocked_on_work_writes(self):
        for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            out = self.run_hook(tool, {"file_path": str(self.root / "scripts" / "x.py")})
            self.assertBlocked(out)
        out = self.write(self.root / "outputs" / "daily" / "x.md")
        self.assertBlocked(out)
        self.assertIn("Task class:", out.stderr)
        self.assertIn("inline_until", out.stderr)

    def test_opus_main_session_is_blocked_on_mutating_bash(self):
        for command in ("echo hi > notes.txt", "cat a >> b", "rm -f x", "mv a b", "cp a b", "mkdir d", "touch f", "chmod +x f",
                        "ln -s a b", "ls | tee out.txt", "sed -i 's/a/b/' f", "git commit -m x", "git add .", "git push",
                        "git checkout main", "git reset --hard", "git stash", "git merge x", "git rebase main", "git apply p",
                        "npm install", "pnpm install", "pip install x", "python3 -c 'open(\"f\",\"w\")'", "python3 - <<'EOF'\nprint(1)\nEOF",
                        "python3 -m unittest tests.test_x", "python3 -m pytest", "npm test", "find . -delete",
                        "find . -exec rm {} ;", "ls && rm x", "cat $(rm x)"):
            self.assertBlocked(self.bash(command))

    def test_planning_files_are_allowed(self):
        self.assertAllowed(self.write(self.root / "state" / "job-card.md"))
        self.assertAllowed(self.write(self.root / "state" / "job-cards" / "job.md"))
        self.assertAllowed(self.write(self.home / ".claude" / "projects" / "-x-y" / "memory" / "note.md"))
        self.assertAllowed(self.write(self.home / ".claude" / "plans" / "p.md"))

    def test_the_draft_of_an_active_plan_card_is_allowed_but_not_a_work_card_s(self):
        cards = self.root / "state" / "job-cards"
        cards.mkdir()
        for name, size in (("plan", "plan"), ("work", "work")):
            (cards / f"{name}.md").write_text(f"enforce: on\nsize: {size}\njob: x\naudience: a\nstop: s\nstreams: drafts/{name}.md\n"
                                              f"read: r\nkeep: k\napproved: user, go\ndraft: drafts/{name}.md\n")
        self.assertAllowed(self.write(self.root / "drafts" / "plan.md"))
        self.assertBlocked(self.write(self.root / "drafts" / "work.md"))

    def test_read_only_bash_is_allowed(self):
        for command in ("cat state/job-card.md", "head -n 5 f", "tail f", "ls -la", "grep -rn foo .", "rg foo", "find . -name '*.py'",
                        "wc -l f", "diff a b", "git status", "git diff", "git log --oneline -5", "git show HEAD", "git branch",
                        "python3 scripts/job_card.py check", "ls 2>&1", "grep x f 2>/dev/null", "cat a | grep b | wc -l",
                        "git -C /tmp/x status", "echo done"):
            self.assertAllowed(self.bash(command))

    def test_subagents_are_never_blocked(self):
        for extra in ({"agent_id": "a1"}, {"subagent_id": "a1"}, {"agent_type": "general-purpose", "agent_id": "a2"}):
            self.assertAllowed(self.write(self.root / "scripts" / "x.py", **extra))
            self.assertAllowed(self.bash("rm -f x", **extra))

    def test_a_non_opus_main_session_is_never_blocked(self):
        self.model("claude-sonnet-5-5")
        self.assertAllowed(self.write(self.root / "scripts" / "x.py"))
        self.assertAllowed(self.bash("rm -f x"))

    def test_scheduled_runs_are_exempt(self):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "HOME": str(self.home), "PM_SCHEDULED_TASK": "1"}
        data = {"tool_name": "Bash", "tool_input": {"command": "rm x"}, "transcript_path": str(self.transcript)}
        out = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(data), capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0)

    def test_an_active_inline_exception_lifts_the_block_and_an_expired_one_does_not(self):
        self.grant()
        self.assertAllowed(self.write(self.root / "scripts" / "x.py"))
        self.assertAllowed(self.bash("rm -f x"))
        self.grant(hours=-1)
        self.assertBlocked(self.write(self.root / "scripts" / "x.py"))

    def test_writing_model_exceptions_is_blocked_even_with_a_grant(self):
        path = self.root / "state" / "model-exceptions.json"
        self.assertBlocked(self.write(path))
        self.grant()
        self.assertBlocked(self.write(path))
        self.assertBlocked(self.bash("echo '{}' > state/model-exceptions.json"))

    def test_an_unknown_model_fails_open_and_is_logged(self):
        self.transcript.write_text(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
        self.assertAllowed(self.write(self.root / "scripts" / "x.py"))
        missing = self.write(self.root / "scripts" / "x.py", transcript_path=str(self.transcript) + ".gone")
        self.assertAllowed(missing)
        rows = [json.loads(l) for l in (self.root / "state" / "hooks" / "orchestrator-log.jsonl").read_text().splitlines()]
        self.assertTrue(all(r["allowed"] and "unknown" in r["reason"] for r in rows))

    def test_garbage_input_fails_open(self):
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root), "HOME": str(self.home)}
        out = subprocess.run([sys.executable, str(HOOK)], input="not json", capture_output=True, text=True, env=env)
        self.assertEqual(out.returncode, 0)

    def test_other_tools_are_ignored_and_decisions_are_logged(self):
        self.assertAllowed(self.run_hook("Read", {"file_path": "x"}))
        self.write(self.root / "scripts" / "x.py")
        rows = [json.loads(l) for l in (self.root / "state" / "hooks" / "orchestrator-log.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertFalse(rows[0]["allowed"])

    def test_with_the_switch_off_an_opus_main_session_is_allowed(self):
        for switch in (None, "0", "off", ""):
            self.assertAllowed(self.run_hook("Write", {"file_path": str(self.root / "scripts" / "x.py"), "content": "x"}, switch=switch))
            self.assertAllowed(self.run_hook("Bash", {"command": "rm -f x"}, switch=switch))
            self.assertAllowed(self.run_hook("Bash", {"command": "echo hi > notes.txt"}, switch=switch))
        self.assertFalse((self.root / "state" / "hooks" / "orchestrator-log.jsonl").exists())

    def test_env_var_values_one_true_on_turn_the_block_on(self):
        for switch in ("1", "true", "on", "TRUE"):
            self.assertBlocked(self.run_hook("Bash", {"command": "rm -f x"}, switch=switch))

    def test_routes_json_orchestrator_only_true_turns_the_block_on(self):
        routes = self.root / ".claude" / "workflows" / "routes.json"
        routes.parent.mkdir(parents=True)
        routes.write_text(json.dumps({"orchestrator_only": False}))
        self.assertAllowed(self.run_hook("Write", {"file_path": str(self.root / "scripts" / "x.py")}, switch=None))
        routes.write_text(json.dumps({"orchestrator_only": True}))
        self.assertBlocked(self.run_hook("Write", {"file_path": str(self.root / "scripts" / "x.py")}, switch=None))
        self.assertBlocked(self.run_hook("Bash", {"command": "rm -f x"}, switch=None))

    def test_the_shipped_routes_json_has_the_switch_off(self):
        routes = json.loads((KIT / ".claude" / "workflows" / "routes.json").read_text())
        self.assertIs(routes["orchestrator_only"], False)
        self.assertIn("_orchestrator_only_note", routes)

    def test_the_hook_is_registered_in_every_profile(self):
        for name in PROFILES:
            groups = json.loads((KIT / ".claude" / name).read_text())["hooks"]["PreToolUse"]
            found = [g["matcher"] for g in groups if "enforce_orchestrator.py" in json.dumps(g)]
            self.assertEqual(len(found), 1, name)
            for tool in ("Write", "Edit", "MultiEdit", "NotebookEdit", "Bash"):
                self.assertIn(tool, found[0].split("|"), name)


if __name__ == "__main__":
    unittest.main()
