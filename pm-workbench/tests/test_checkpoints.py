"""Show-your-work gate: the draft grows during a big job, reads stop at the budget, and commentary is called out."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
HOOK = KIT / ".claude" / "hooks" / "gate_checkpoints.py"
PROFILES = ("settings.json", "settings.core.json", "settings.full.json")
CARD = """enforce: on
job: Draft the roadmap
audience: the PM
due: none
stop: Do not start a workstream that is not listed
streams: strategy
read: the PM's uploads
keep: quarters
assumptions: none
approved: {approved}
draft: outputs/strategy/roadmap.md
checkpoint: {budget}
status: {status}
"""
LONG = "x" * 200


def typed(text="go"):
    return {"type": "user", "timestamp": "t1", "message": {"content": [{"type": "text", "text": text}]}}


def assistant(*blocks):
    return {"type": "assistant", "message": {"content": list(blocks)}}


def text(t):
    return {"type": "text", "text": t}


def tool(name="Read", **inp):
    return {"type": "tool_use", "name": name, "input": inp}


class Case(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "scripts").mkdir()
        shutil.copy(KIT / "scripts" / "job_card.py", self.root / "scripts")
        (self.root / "state").mkdir()
        (self.root / "outputs" / "strategy").mkdir(parents=True)
        self.addCleanup(self._tmp.cleanup)

    def card(self, approved="PM, go", budget="4", status="active"):
        (self.root / "state" / "job-card.md").write_text(CARD.format(approved=approved, budget=budget, status=status))

    def run_hook(self, mode, data, env=None):
        e = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}
        e.pop("PM_SCHEDULED_TASK", None)
        e.update(env or {})
        return subprocess.run([sys.executable, str(HOOK), mode], input=json.dumps({"session_id": "s1", **data}),
                              capture_output=True, text=True, env=e)

    def read(self, n=1, **extra):
        out = None
        for _ in range(n):
            out = self.run_hook("pre", {"tool_name": "Read", "tool_input": {"file_path": "/x/a.md"}, **extra})
        return out

    def write_draft(self, text_=LONG, tool_name="Write", extra=None):
        path = self.root / "outputs" / "strategy" / "roadmap.md"
        path.write_text(text_)
        return self.run_hook("post", {"tool_name": tool_name, "tool_input": {"file_path": str(path), "content": text_}, **(extra or {})})

    def transcript(self, rows):
        path = self.root / "t.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows))
        return str(path)


class BudgetTests(Case):
    def test_reads_pass_until_the_budget_then_the_next_is_blocked(self):
        self.card(budget="4")
        self.assertEqual(self.read(4).returncode, 0)
        out = self.read()
        self.assertEqual(out.returncode, 2)
        self.assertIn("CHECKPOINT", out.stderr)
        self.assertIn("outputs/strategy/roadmap.md", out.stderr)

    def test_the_first_budget_starts_at_approval_so_the_outline_comes_first(self):
        self.card(budget="3")
        self.read(3)
        self.assertEqual(self.read().returncode, 2)

    def test_a_draft_write_resets_the_count(self):
        self.card(budget="3")
        self.read(3)
        self.write_draft()
        self.assertEqual(self.read(3).returncode, 0)
        self.assertEqual(self.read().returncode, 2)

    def test_a_tiny_write_does_not_count_as_progress(self):
        self.card(budget="3")
        self.read(3)
        self.write_draft("ok", tool_name="Write")
        self.assertEqual(self.read().returncode, 2)

    def test_a_write_by_shell_is_caught_by_the_file_time(self):
        self.card(budget="3")
        self.read(3)
        time.sleep(0.05)
        (self.root / "outputs" / "strategy" / "roadmap.md").write_text(LONG)
        self.assertEqual(self.read().returncode, 0)

    def test_a_read_that_names_the_draft_is_never_blocked(self):
        self.card(budget="3")
        self.read(3)
        out = self.run_hook("pre", {"tool_name": "Read", "tool_input": {"file_path": str(self.root / "outputs/strategy/roadmap.md")}})
        self.assertEqual(out.returncode, 0)

    def test_writes_questions_and_the_reply_are_never_blocked(self):
        self.card(budget="3")
        self.read(3)
        for name in ("Write", "Edit", "MultiEdit"):
            self.assertEqual(self.run_hook("pre", {"tool_name": name, "tool_input": {"file_path": "/x/y.md"}}).returncode, 0)
        self.assertEqual(self.run_hook("pre", {"tool_name": "AskUserQuestion", "tool_input": {}}).returncode, 0)

    def test_mcp_and_shell_reads_count(self):
        self.card(budget="3")
        for name in ("Bash", "mcp__x__fetch", "WebFetch"):
            self.run_hook("pre", {"tool_name": name, "tool_input": {"command": "ls"}})
        self.assertEqual(self.read().returncode, 2)


class WhenItAppliesTests(Case):
    def test_no_card_means_no_gate(self):
        self.assertEqual(self.read(30).returncode, 0)

    def test_a_card_without_a_draft_line_never_gates_reads(self):
        (self.root / "state" / "job-card.md").write_text(CARD.format(approved="go", budget="3", status="active").replace("draft: outputs/strategy/roadmap.md\n", ""))
        self.assertEqual(self.read(10).returncode, 0)

    def test_an_unapproved_card_does_not_gate(self):
        self.card(approved="pending", budget="3")
        self.assertEqual(self.read(10).returncode, 0)

    def test_done_and_paused_end_it(self):
        for status in ("done", "paused"):
            self.card(budget="3", status=status)
            self.assertEqual(self.read(10, session_id=status).returncode, 0, status)

    def test_a_stale_card_ends_it(self):
        self.card(budget="3")
        old = time.time() - 13 * 3600
        os.utime(self.root / "state" / "job-card.md", (old, old))
        self.assertEqual(self.read(10).returncode, 0)

    def test_a_small_card_never_gates_reads(self):
        (self.root / "state" / "job-card.md").write_text(
            CARD.format(approved="go", budget="3", status="active") + "size: small\n")
        self.assertEqual(self.read(6).returncode, 0)

    def test_checkpoint_off_disables_the_gate(self):
        self.card(budget="off")
        self.assertEqual(self.read(30).returncode, 0)

    def test_the_budget_is_clamped(self):
        self.card(budget="1")
        self.assertEqual(self.read(3).returncode, 0)   # 1 becomes the floor of 3
        self.assertEqual(self.read().returncode, 2)

    def test_scheduled_runs_are_exempt(self):
        self.card(budget="3")
        self.assertEqual(self.read(10, ).returncode, 2)
        out = self.run_hook("pre", {"tool_name": "Read", "tool_input": {}}, env={"PM_SCHEDULED_TASK": "inbox-watch"})
        self.assertEqual(out.returncode, 0)

    def test_read_only_subagents_are_exempt_and_others_count_on_their_own(self):
        self.card(budget="3")
        self.assertEqual(self.read(10, agent_type="session-reader", agent_id="a1").returncode, 0)
        self.assertEqual(self.read(3, agent_type="general-purpose", agent_id="a2").returncode, 0)
        self.assertEqual(self.read(agent_type="general-purpose", agent_id="a2").returncode, 2)
        self.assertEqual(self.read(3).returncode, 0)   # the main chat has its own count

    def test_a_missing_or_broken_card_or_payload_fails_open(self):
        (self.root / "state" / "job-card.md").write_text("garbage {{{")
        self.assertEqual(self.read(10).returncode, 0)
        out = subprocess.run([sys.executable, str(HOOK), "pre"], input="not json", capture_output=True, text=True,
                             env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})
        self.assertEqual(out.returncode, 0)

    def test_another_chats_card_does_not_lock_an_unrelated_session(self):
        self.card(budget="3")
        t_owner = self.root / "owner.jsonl"
        t_owner.write_text(
            json.dumps(
                assistant(
                    tool(name="Write", file_path=str(self.root / "state" / "job-card.md"), content=CARD),
                )
            )
            + "\n"
        )
        t_other = self.root / "other.jsonl"
        t_other.write_text(json.dumps(typed("fix a hook script")) + "\n")

        # Unrelated session with its own transcript is never blocked by owner's card.
        self.assertEqual(self.read(10, session_id="s-other", transcript_path=str(t_other)).returncode, 0)
        # Owning session IS enforced at budget=3.
        self.assertEqual(self.read(3, session_id="s-owner", transcript_path=str(t_owner)).returncode, 0)
        self.assertEqual(self.read(1, session_id="s-owner", transcript_path=str(t_owner)).returncode, 2)


class NoteTests(Case):
    def test_a_draft_write_tells_the_agent_to_send_one_line(self):
        self.card()
        out = self.write_draft()
        ctx = json.loads(out.stdout)["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "PostToolUse")
        self.assertIn("Draft: [outputs/strategy/roadmap.md]", ctx["additionalContext"])
        self.assertIn("one line", ctx["additionalContext"])

    def test_the_note_is_rate_limited(self):
        self.card()
        self.assertTrue(self.write_draft().stdout)
        self.assertEqual(self.write_draft().stdout, "")

    def test_a_subagent_write_resets_its_count_but_sends_no_note(self):
        self.card(budget="3")
        self.read(3, agent_type="general-purpose", agent_id="a2")
        self.assertEqual(self.write_draft(extra={"agent_id": "a2", "agent_type": "general-purpose"}).stdout, "")
        self.assertEqual(self.read(3, agent_type="general-purpose", agent_id="a2").returncode, 0)

    def test_an_ordinary_tool_call_says_nothing(self):
        self.card()
        self.assertEqual(self.run_hook("post", {"tool_name": "Read", "tool_input": {}}).stdout, "")


class NarrationTests(Case):
    def rows(self, *lines, final=True):
        body = [assistant(text(t), tool()) for t in lines]
        if final:
            body.append(assistant(text("Here is the answer.")))
        return [typed(), *body]

    def test_commentary_between_tool_calls_is_called_out_once_per_turn(self):
        t = self.transcript(self.rows("Now I'll read the roadmap.", "Next I'll check the registers.", "Let me open the PRD."))
        out = self.run_hook("post", {"tool_name": "Read", "tool_input": {}, "transcript_path": t})
        self.assertIn("3 lines of commentary", json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"])
        again = self.run_hook("post", {"tool_name": "Read", "tool_input": {}, "transcript_path": t})
        self.assertEqual(again.stdout, "")

    def test_draft_blocked_and_question_lines_are_not_commentary(self):
        t = self.transcript(self.rows("Draft: [x](x) — outline written. Feedback useful on: scope.", "Blocked: the page needs a login.",
                                      "Question: which quarter?"))
        self.assertEqual(self.run_hook("post", {"tool_name": "Read", "tool_input": {}, "transcript_path": t}).stdout, "")

    def test_the_final_reply_is_never_commentary(self):
        t = self.transcript(self.rows(final=True))
        self.assertEqual(self.run_hook("post", {"tool_name": "Read", "tool_input": {}, "transcript_path": t}).stdout, "")

    def test_two_lines_are_tolerated(self):
        t = self.transcript(self.rows("Reading it.", "Checking again."))
        self.assertEqual(self.run_hook("post", {"tool_name": "Read", "tool_input": {}, "transcript_path": t}).stdout, "")

    def test_a_new_prompt_gets_a_reminder_when_the_last_reply_was_chatty(self):
        t = self.transcript(self.rows("a", "b", "c", "d") + [typed("next")])
        out = self.run_hook("prompt", {"transcript_path": t})
        self.assertIn("4 lines of commentary", json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"])

    def test_a_quiet_last_reply_gets_no_reminder(self):
        t = self.transcript(self.rows("one") + [typed("next")])
        self.assertEqual(self.run_hook("prompt", {"transcript_path": t}).stdout, "")

    def test_a_subagent_is_never_judged_for_commentary(self):
        t = self.transcript(self.rows("a", "b", "c", "d"))
        out = self.run_hook("post", {"tool_name": "Read", "tool_input": {}, "transcript_path": t, "agent_id": "a1"})
        self.assertEqual(out.stdout, "")

    def test_pushback_prompt_triggers_circuit_breaker(self):
        out = self.run_hook("prompt", {"prompt": "this output is not good, stop anchoring on CES and quoting registers"})
        ctx = json.loads(out.stdout)["hookSpecificOutput"]["additionalContext"]
        self.assertIn("CIRCUIT BREAKER", ctx)
        self.assertIn("Do NOT generate another full draft", ctx)

    def test_ordinary_prompt_does_not_trigger_circuit_breaker(self):
        out = self.run_hook("prompt", {"prompt": "help me fill in the November MBR slide updates"})
        self.assertEqual(out.stdout, "")


class WindowsLockTests(unittest.TestCase):
    """gate_checkpoints.py imports and locks on a system with no fcntl (Windows), through msvcrt."""

    def load_without_fcntl(self, busy_attempts=0):
        import importlib.util
        import types
        from unittest import mock
        fake = types.ModuleType("msvcrt")
        fake.LK_NBLCK, fake.LK_UNLCK = 2, 0
        fake.calls, fake.busy = [], busy_attempts

        def locking(fileno, mode, nbytes):
            if mode == fake.LK_NBLCK and fake.busy > 0:
                fake.busy -= 1
                raise OSError("locked by another process")
            fake.calls.append((mode, nbytes))
        fake.locking = locking
        patcher = mock.patch.dict(sys.modules, {"fcntl": None, "msvcrt": fake})
        patcher.start()
        self.addCleanup(patcher.stop)
        spec = importlib.util.spec_from_file_location("gate_checkpoints_without_fcntl", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module, fake

    def test_the_hook_imports_without_fcntl_and_locks_through_msvcrt(self):
        module, fake = self.load_without_fcntl()
        self.assertIsNone(module.fcntl)
        with tempfile.TemporaryDirectory() as folder:
            with module.locked(folder):
                self.assertEqual(fake.calls, [(fake.LK_NBLCK, 1)])
        self.assertEqual(fake.calls, [(fake.LK_NBLCK, 1), (fake.LK_UNLCK, 1)])

    def test_a_busy_lock_is_retried_until_it_is_free(self):
        from unittest import mock
        module, fake = self.load_without_fcntl(busy_attempts=2)
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(module.time, "sleep") as sleep:
            with module.locked(folder):
                pass
        self.assertEqual(sleep.call_count, 2)

    @unittest.skipUnless(sys.platform != "win32", "flock exists only off Windows")
    def test_macos_and_linux_still_use_flock(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gate_checkpoints_with_fcntl", HOOK)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertIsNotNone(module.fcntl)


class WiringTests(unittest.TestCase):
    def test_every_profile_registers_all_three_modes(self):
        for name in PROFILES:
            hooks = json.loads((KIT / ".claude" / name).read_text())["hooks"]
            with self.subTest(profile=name):
                for event, mode in (("PreToolUse", "pre"), ("PostToolUse", "post"), ("UserPromptSubmit", "prompt")):
                    hits = [h["command"] for e in hooks.get(event, []) for h in e["hooks"] if "gate_checkpoints" in h["command"]]
                    self.assertEqual(len(hits), 1, event)
                    self.assertTrue(hits[0].rstrip().endswith(" " + mode), hits[0])

    def test_the_pre_matcher_covers_reads_shell_web_agents_and_mcp(self):
        hooks = json.loads((KIT / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"]
        entry = next(e for e in hooks if "gate_checkpoints" in json.dumps(e))
        for name in ("Read", "Grep", "Glob", "Bash", "WebFetch", "WebSearch", "Agent", "Task", "mcp__x__y"):
            self.assertRegex(name, entry["matcher"])
        self.assertNotRegex("Write", "^(?:%s)$" % entry["matcher"])

    def test_the_template_and_card_module_know_the_new_fields(self):
        template = (KIT / "reference" / "templates" / "job-card.md").read_text()
        for field in ("draft:", "checkpoint:", "status:", "size:"):
            self.assertIn(field, template)


if __name__ == "__main__":
    unittest.main()
