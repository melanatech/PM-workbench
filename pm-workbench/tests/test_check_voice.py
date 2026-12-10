"""Voice check: team-facing drafts are judged, not scanned for a phrase list."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))
import check_voice  # noqa: E402

HOOK = KIT / ".claude" / "hooks" / "check_voice.py"
STIFF = (
    "The product is the answer, not the pipe. "
    "What follows is the framing for how to think about the bet. "
    "Key takeaways are listed below so the reader can align on the narrative."
)


class ScopeTests(unittest.TestCase):
    def test_prds_briefs_and_shares_are_in(self):
        for rel in (
            "outputs/prds/reporting/prd.md",
            "drafts/reporting-product-brief.md",
            "outputs/weekly/2026-11-05-leadership-update.md",
            "outputs/external/share.md",
            "outputs/strategy/readout.html",
        ):
            self.assertTrue(check_voice.is_team_facing(rel), rel)

    def test_technical_files_are_out(self):
        for rel in (
            "scripts/check_voice.py",
            "learning/area.md",
            ".claude/workflows/prd-package.md",
            "registers/decisions.csv",
            "outputs/prds/reporting/notes.json",
        ):
            self.assertFalse(check_voice.is_team_facing(rel), rel)

    def test_audience_frontmatter_is_in(self):
        text = "---\naudience: external\n---\nHello\n"
        self.assertTrue(check_voice.is_team_facing("notes/share.md", text))


class RubricTests(unittest.TestCase):
    def test_live_section_is_the_rubric(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            style = root / "reference" / "context"
            style.mkdir(parents=True)
            (style / "writing-style.md").write_text(
                "## External writing (shares)\n\nSound like this person when writing for the team.\n\n## Examples\n\nIgnore.\n",
                encoding="utf-8",
            )
            rubric = check_voice.rubric_for(root)
            self.assertIn("Sound like this person when writing for the team.", rubric)
            self.assertNotIn("Ignore.", rubric)

    def test_missing_live_file_uses_the_kit_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            rubric = check_voice.rubric_for(Path(tmp))
            self.assertIn("lead with what you want them to look at.", rubric)


class ContrastTests(unittest.TestCase):
    def test_phrase_hit_goes_to_the_judge_and_the_judge_decides(self):
        draft = (
            "What I need decided is the first scope.\n\n"
            "It is roles, not queries. The table assigns work.\n"
        )
        seen = {}

        def ask(prompt):
            seen["prompt"] = prompt
            return '{"pass": true}'

        verdict = check_voice.evaluate(draft, check_voice.DEFAULT_RUBRIC, ask=ask)
        self.assertTrue(verdict.ok)
        self.assertIn("roles, not queries", seen["prompt"])
        self.assertIn("hints only", seen["prompt"])

    def test_patterns_only_lists_hints_without_failing(self):
        draft = "It is roles, not queries. The table assigns work.\n"
        verdict = check_voice.evaluate(draft, check_voice.DEFAULT_RUBRIC, patterns_only=True)
        self.assertTrue(verdict.ok)
        self.assertTrue(any("X, not Y" in n.why for n in verdict.hints))
        self.assertIn("not failures", check_voice.report("d.md", verdict, patterns_only=True))

    def test_rather_than_and_re_litigate_fail(self):
        draft = (
            "This server extends the billing service rather than standing alone.\n"
            "Extension is settled — don't re-litigate it. Discuss store scope.\n"
        )
        notes = check_voice.contrast_notes(draft)
        whys = " ".join(n.why for n in notes)
        self.assertIn("rather than", whys)
        self.assertIn("re-litigate", whys)

    def test_quoted_product_line_is_skipped(self):
        draft = (
            'The Connect page shows this copy:\n'
            '"not available to you yet"\n'
            "The merchant sees that state on connect.\n"
        )
        self.assertEqual(check_voice.contrast_notes(draft), [])

    def test_ordinary_negation_passes_contrast(self):
        draft = (
            "What I need decided is which scope we build first.\n"
            "Three committed reports don't wait. The server says so when data can't answer.\n"
        )
        self.assertEqual(check_voice.contrast_notes(draft), [])

    def test_announcement_and_filler_fail(self):
        draft = (
            "Here's the thing. We should unlock a seamless reporting experience.\n"
            "Bottom line: leverage the datasheet.\n"
        )
        notes = check_voice.ai_speak_notes(draft)
        whys = " ".join(n.why for n in notes)
        self.assertIn("announcement", whys)
        self.assertIn("brochure", whys)

    def test_listed_product_name_passes_but_the_adjective_still_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            style = root / "reference" / "context"
            style.mkdir(parents=True)
            (style / "writing-style.md").write_text(
                "## Product names\n\n- Fable\n- Unlock Pay\n\n## Examples\n\n- Robust\n",
                encoding="utf-8",
            )
            names = check_voice.product_names(root)
            self.assertEqual(names, ("Fable", "Unlock Pay"))
            self.assertEqual(
                check_voice.ai_speak_notes("Unlock Pay ships in Q1.\n", names), []
            )
            notes = check_voice.ai_speak_notes("This will unlock growth.\n", names)
            self.assertTrue(any("brochure" in n.why for n in notes))

    def test_voice_check_skips_a_listed_product_name_but_flags_the_adjective(self):
        import voice_check

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            style = root / "reference" / "context"
            style.mkdir(parents=True)
            (style / "writing-style.md").write_text("## Product names\n\n- Robust\n", encoding="utf-8")
            names = check_voice.product_names(root)
            self.assertEqual(names, ("Robust",))

            # The product name passes, in the banned-word pass and the brochure-filler pass.
            self.assertEqual(voice_check.mechanical_findings("The Harbor Robust launch is led by one person.\n", names), [])
            # The lowercase adjective is still flagged by both passes.
            adjective = "We want a robust experience for merchants.\n"
            whys = " ".join(voice_check.mechanical_findings(adjective, names))
            self.assertIn("banned word: robust", whys)
            self.assertIn("brochure filler", whys)
            # Without the list, the capitalized name is flagged as before.
            self.assertTrue(voice_check.mechanical_findings("The Harbor Robust launch is led by one person.\n"))
            # Other banned words are unchanged with the list loaded.
            for word in ("seamless", "streamline", "leverage", "comprehensive"):
                found = voice_check.mechanical_findings(f"We will {word} the plan.\n", names)
                self.assertTrue(any(f"banned word: {word}" in f for f in found), word)

            # End to end: check_one reads the list from the workspace.
            draft = root / "drafts" / "plan.md"
            draft.parent.mkdir()
            draft.write_text("The Harbor Robust launch is led by one person.\n", encoding="utf-8")
            bad = root / "drafts" / "bad.md"
            bad.write_text("We want a robust experience for merchants.\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"CHECK_VOICE_REPLY": '{"pass": true}'}):
                self.assertEqual(voice_check.check_one(root, "drafts/plan.md"), 0)
                self.assertEqual(voice_check.check_one(root, "drafts/bad.md"), 1)

    def test_patterns_only_skips_model(self):
        seen = {}

        def ask(_prompt):
            seen["asked"] = True
            return '{"pass": false, "notes": [{"quote": "x", "why": "should not run"}]}'

        draft = (
            "What I need decided is which scope we build first.\n"
            "I recommend Transactions, Orders and Product Sales for the first build.\n"
        )
        verdict = check_voice.evaluate(
            draft, check_voice.DEFAULT_RUBRIC, ask=ask, patterns_only=True
        )
        self.assertTrue(verdict.ok)
        self.assertFalse(seen.get("asked"))
        message = check_voice.report("outputs/prds/x/prd.md", verdict, patterns_only=True)
        self.assertIn("phrase check passed:", message)
        self.assertIn("model voice judge not run", message)
        self.assertNotIn("voice check passed:", message)


class JudgeTests(unittest.TestCase):
    def test_fail_quotes_the_draft(self):
        def ask(prompt):
            self.assertIn("person on the team", prompt)
            self.assertIn("The product is the answer", prompt)
            return json.dumps({
                "pass": False,
                "notes": [{"quote": "The product is the answer, not the pipe.", "why": "the sentence sets up its opposite"}],
            })

        verdict = check_voice.evaluate(STIFF, check_voice.DEFAULT_RUBRIC, ask=ask)
        self.assertFalse(verdict.ok)
        self.assertTrue(any("not the pipe" in n.quote for n in verdict.notes))
        message = check_voice.report("outputs/prds/x/prd.md", verdict)
        self.assertIn("not the pipe", message)
        self.assertIn("once more to confirm", message)

    def test_one_pass_returns_every_note(self):
        notes = [{"quote": f"Sentence {n}.", "why": "memo"} for n in range(8)]
        draft = (
            "What I need decided is the first reporting scope for the MCP build.\n"
            "I recommend Transactions, Orders and Product Sales for that first cut.\n"
        )

        def ask(prompt):
            self.assertIn("List every problem", prompt)
            self.assertNotIn("At most 6", prompt)
            return json.dumps({"pass": False, "notes": notes})

        verdict = check_voice.evaluate(draft, check_voice.DEFAULT_RUBRIC, ask=ask)
        self.assertEqual(len(verdict.notes), 8)

    def test_a_spent_counter_still_judges(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            (state / ".voice-check-2026-11-05.count").write_text("30", encoding="utf-8")
            seen = {}

            def ask(prompt):
                seen["asked"] = True
                return '{"pass": true}'

            verdict = check_voice.judge("We should ship the read-only connection for three reports.", root, ask=ask, relative="outputs/prds/x/prd.md")
            self.assertTrue(seen.get("asked"))
            self.assertTrue(verdict.ok)

    def test_unavailable_says_to_save(self):
        verdict = check_voice.Verdict(False, [], unavailable="the judge returned nothing")
        message = check_voice.report("outputs/prds/x/prd.md", verdict)
        self.assertTrue(message.startswith("voice judge did not run:"))
        self.assertIn("the judge returned nothing", message)
        self.assertIn("Save the file", message)
        self.assertIn("not a voice failure", message)
        self.assertNotIn("voice check passed:", message)
        self.assertNotIn("voice check did not run", message)

    def test_full_model_pass_says_voice_check_passed(self):
        verdict = check_voice.evaluate(
            "We should ship the read-only connection for three reports.",
            check_voice.DEFAULT_RUBRIC,
            ask=lambda _p: '{"pass": true}',
        )
        self.assertTrue(verdict.ok)
        message = check_voice.report("outputs/prds/x/prd.md", verdict)
        self.assertEqual(message, "voice check passed: outputs/prds/x/prd.md")

    def test_the_judge_call_is_not_saved_as_a_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / "argv.txt"
            fake = Path(tmp) / "fake_claude.py"
            fake.write_text(
                "#!/usr/bin/env python3\nimport os, sys\n"
                f"open({str(record)!r}, 'w').write(' '.join(sys.argv[1:]) + '\\n'"
                "+ os.getcwd() + '\\n' + os.environ.get('SESSION_MEMORY_INTERNAL', '') + '\\n')\n"
                "print('{\"pass\": true}')\n"
            )
            fake.chmod(0o755)
            # ALT_MODEL_NO_COOLDOWN: a real "claude-judge" cooldown in state/hooks (written when the live budget is
            # spent) would skip the fake claude and leave argv.txt unwritten.
            with mock.patch.dict(os.environ, {"VOICE_CHECK_CLAUDE": str(fake), "VOICE_CHECK_ALT": "0",
                                              "VOICE_CHECK_CURSOR": "0", "ALT_MODEL_NO_COOLDOWN": "1"}):
                for leaked in ("CHECK_VOICE_REPLY", "VOICE_CHECK_CWD"):
                    os.environ.pop(leaked, None)
                self.assertIsNotNone(check_voice.ask_model("Judge this."))
            argv, cwd, internal = record.read_text().splitlines()
            flags = argv.split()
            for flag in ("--no-session-persistence", "--tools", "--strict-mcp-config",
                         "--disable-slash-commands", "--system-prompt"):
                self.assertIn(flag, flags)
            self.assertIn("claude-lean-call", cwd)
            self.assertNotEqual(os.path.abspath(cwd), os.path.abspath(tmp))
            self.assertEqual(internal, "1")

    def test_a_failed_judge_call_reports_the_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fake_claude.py"
            fake.write_text(
                "#!/usr/bin/env python3\nimport sys\n"
                "print('API Error: 422 ExceededBudget: User=someone over budget')\n"
                "sys.exit(1)\n"
            )
            fake.chmod(0o755)
            with mock.patch.dict(os.environ, {"VOICE_CHECK_CLAUDE": str(fake), "VOICE_CHECK_ALT": "0",
                                              "VOICE_CHECK_CURSOR": "0", "ALT_MODEL_NO_COOLDOWN": "1"}):
                os.environ.pop("CHECK_VOICE_REPLY", None)
                raw = check_voice.ask_model("Judge this.")
            verdict = check_voice._parse(raw)
            self.assertIn("ExceededBudget", verdict.unavailable or "")
            message = check_voice.report("outputs/prds/x/prd.md", verdict)
            self.assertIn("ExceededBudget", message)
            self.assertNotIn("the judge returned nothing", message)

    def test_pass_is_quiet(self):
        verdict = check_voice.evaluate("We should ship the read-only connection for three reports.", check_voice.DEFAULT_RUBRIC, ask=lambda _p: '{"pass": true}')
        self.assertTrue(verdict.ok)

    def test_code_fence_is_not_what_gets_judged(self):
        seen = {}

        def ask(prompt):
            seen["prompt"] = prompt
            return '{"pass": true}'

        text = "The customer opens the report and reads the table.\n\n```\n{\"not\": \"a sentence\"}\n```\n"
        check_voice.evaluate(text, check_voice.DEFAULT_RUBRIC, ask=ask)
        self.assertNotIn('{"not": "a sentence"}', seen["prompt"])
        self.assertIn("The customer opens the report and reads the table.", seen["prompt"])


class AltModelJudgeTests(unittest.TestCase):
    """The voice-check lane in routes.json judges first; the Claude judge is the fallback."""

    def test_the_alt_model_answers_when_it_returns_json(self):
        import alt_model
        with mock.patch.object(alt_model, "resolve", return_value="gpt-x-sol"), \
                mock.patch.object(alt_model, "ask", return_value=('{"pass": true}', {})), \
                mock.patch.dict(os.environ, {}, clear=False):
            for var in ("CHECK_VOICE_REPLY", "VOICE_CHECK_MODEL", "VOICE_CHECK_ALT"):
                os.environ.pop(var, None)
            self.assertEqual(check_voice.ask_model("Judge this."), '{"pass": true}')

    def test_a_missing_or_failing_alt_model_falls_back_to_claude(self):
        import alt_model
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "fake_claude.py"
            fake.write_text("#!/usr/bin/env python3\nprint('{\"pass\": false, \"notes\": []}')\n")
            fake.chmod(0o755)
            with mock.patch.object(alt_model, "resolve", side_effect=RuntimeError("down")), \
                    mock.patch.dict(os.environ, {"VOICE_CHECK_CLAUDE": str(fake), "VOICE_CHECK_CURSOR": "0",
                                                 "ALT_MODEL_NO_COOLDOWN": "1"}):
                for var in ("CHECK_VOICE_REPLY", "VOICE_CHECK_MODEL", "VOICE_CHECK_ALT", "VOICE_CHECK_CWD"):
                    os.environ.pop(var, None)
                self.assertIn("pass", check_voice.ask_model("Judge this."))

    def test_pinning_a_model_skips_the_alt_lane(self):
        with mock.patch.dict(os.environ, {"VOICE_CHECK_MODEL": "sonnet"}):
            os.environ.pop("CHECK_VOICE_REPLY", None)
            self.assertIsNone(check_voice._ask_alt_model("Judge this."))


class CursorFallbackTests(unittest.TestCase):
    """Claude is the judge until it fails, times out or is out of budget; then the same prompt goes to Cursor."""

    DRAFT = "We should ship the read-only connection for three reports.\n"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "drafts").mkdir()
        (self.root / "drafts" / "plan.md").write_text(self.DRAFT, encoding="utf-8")

    def _script(self, name, body):
        path = self.root / name
        path.write_text("#!/usr/bin/env python3\nimport sys, time\n" + body)
        path.chmod(0o755)
        return str(path)

    def _claude(self, kind):
        body = {
            "budget": "print('API Error: 422 ExceededBudget: over budget')\nsys.exit(1)\n",
            "hang": "time.sleep(30)\n",
            "limit_text": "print(\"You've hit your limit. Resets 3pm.\")\n",
            "pass": "print('{\"pass\": true}')\n",
        }[kind]
        return self._script("fake_claude.py", body)

    def _cursor(self, reply=None):
        """A fake agent CLI: lists a luna model, then answers with `reply` (or exits 1 when None)."""
        answer = "sys.exit(1)\n" if reply is None else f"print({reply!r})\n"
        return self._script(
            "fake_agent.py",
            "if '--list-models' in sys.argv:\n    print('gpt-5.6-luna-high - Luna')\n    sys.exit(0)\n"
            "open(sys.argv[0] + '.called', 'w').write(sys.argv[-1])\n" + answer,
        )

    def _env(self, claude, agent):
        env = {"VOICE_CHECK_CLAUDE": claude, "ALT_MODEL_AGENT": agent, "VOICE_CHECK_ALT": "0",
               "ALT_MODEL_NO_COOLDOWN": "1", "VOICE_CHECK_CLAUDE_TIMEOUT": "1"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for var in ("CHECK_VOICE_REPLY", "CHECK_VOICE_DISABLE", "VOICE_CHECK_MODEL", "VOICE_CHECK_CURSOR"):
            os.environ.pop(var, None)

    def _marks(self):
        path = self.root / "state" / "hooks" / "voice-checks.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def test_budget_error_uses_cursor_and_records_a_pass(self):
        import voice_check
        self._env(self._claude("budget"), self._cursor('{"pass": true}'))
        self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 0)
        mark = self._marks()["drafts/plan.md"]
        self.assertEqual(mark["status"], "pass")
        self.assertEqual(mark["hash"], voice_check.file_digest(self.root / "drafts" / "plan.md"))
        self.assertIn("Judge this team-facing draft", (self.root / "fake_agent.py.called").read_text())

    def test_a_hung_claude_times_out_fast_and_uses_cursor(self):
        import time
        import voice_check
        self._env(self._claude("hang"), self._cursor('{"pass": true}'))
        started = time.time()
        self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 0)
        self.assertLess(time.time() - started, 20)
        self.assertEqual(self._marks()["drafts/plan.md"]["status"], "pass")

    def test_a_limit_message_with_exit_zero_is_not_a_verdict(self):
        import voice_check
        self._env(self._claude("limit_text"), self._cursor('{"pass": true}'))
        self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 0)
        self.assertEqual(self._marks()["drafts/plan.md"]["status"], "pass")

    def test_a_cursor_fail_verdict_records_a_fail(self):
        import voice_check
        reply = '{"pass": false, "notes": [{"quote": "ship", "why": "memo"}]}'
        self._env(self._claude("budget"), self._cursor(reply))
        self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 1)
        self.assertEqual(self._marks()["drafts/plan.md"]["status"], "fail")

    def test_claude_used_first_and_cursor_not_called_when_it_answers(self):
        import voice_check
        self._env(self._claude("pass"), self._cursor('{"pass": false, "notes": []}'))
        self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 0)
        self.assertFalse((self.root / "fake_agent.py.called").exists())

    def test_both_routes_failing_records_no_pass_and_names_both(self):
        import voice_check
        self._env(self._claude("budget"), self._cursor(None))
        self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 2)
        mark = self._marks()["drafts/plan.md"]
        self.assertEqual(mark["status"], "unavailable")
        self.assertIn("claude:", mark["note"])
        self.assertIn("cursor:", mark["note"])
        self.assertNotIn("pass", [m["status"] for m in self._marks().values()])

    def test_cursor_reply_without_a_verdict_records_no_pass(self):
        import voice_check
        for reply in ("Sorry, I cannot help with that.", "{}", '{"ok": true}'):
            with self.subTest(reply=reply):
                self._env(self._claude("budget"), self._cursor(reply))
                self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 2)
                self.assertEqual(self._marks()["drafts/plan.md"]["status"], "unavailable")

    def _killed_agent(self, then_reply=None):
        """A fake agent CLI that SIGKILLs itself (as macOS does under memory pressure); from the second run it
        answers with `then_reply` when given."""
        answer = f"print({then_reply!r})\n" if then_reply else "os.kill(os.getpid(), 9)\n"
        return self._script(
            "fake_agent.py",
            "import os\nif '--list-models' in sys.argv:\n    print('gpt-5.6-luna-high - Luna')\n    sys.exit(0)\n"
            "marker = sys.argv[0] + '.ran'\nfirst = not os.path.exists(marker)\nopen(marker, 'w').write('x')\n"
            "if first:\n    os.kill(os.getpid(), 9)\n" + answer,
        )

    def test_a_killed_cursor_run_is_retried_once_and_can_pass(self):
        import alt_model
        import voice_check
        self._env(self._claude("budget"), self._killed_agent('{"pass": true}'))
        with mock.patch.object(alt_model, "CURSOR_RETRY_PAUSE_S", 0):
            self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 0)
        self.assertEqual(self._marks()["drafts/plan.md"]["status"], "pass")

    def test_a_cursor_run_killed_twice_names_the_signal_and_records_no_pass(self):
        import alt_model
        import voice_check
        self._env(self._claude("budget"), self._killed_agent())
        with mock.patch.object(alt_model, "CURSOR_RETRY_PAUSE_S", 0):
            self.assertEqual(voice_check.check_one(self.root, "drafts/plan.md"), 2)
        note = self._marks()["drafts/plan.md"]["note"]
        self.assertEqual(self._marks()["drafts/plan.md"]["status"], "unavailable")
        self.assertIn("SIGKILL", note)
        self.assertNotIn("exited -9", note)

    def test_agent_facing_files_are_skipped_with_no_record(self):
        import voice_check
        self._env(self._claude("pass"), self._cursor('{"pass": true}'))
        for rel in (".claude/workflows/ship-signal.md", ".claude/skills/x/SKILL.md", "AGENTS.md",
                    ".cursor/rules/x.mdc", "docs/SKILL.md", "TOOLS.md", "reference/context/starter-files.md",
                    "reference/templates/ship-signal/readout.md", "reference/templates/ship-signal/baseline.md",
                    "company-staging/ship-signal-distillery.md"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.DRAFT, encoding="utf-8")
            with self.subTest(rel=rel), mock.patch("builtins.print") as printed:
                self.assertEqual(voice_check.check_one(self.root, rel), 0)
                self.assertIn("agent-facing, not voice-checked", printed.call_args_list[0].args[0])
        self.assertEqual(self._marks(), {})
        self.assertFalse((self.root / "fake_agent.py.called").exists())

    def test_agent_facing_check_survives_a_symlinked_claude_folder(self):
        import voice_check
        self._env(self._claude("pass"), self._cursor('{"pass": true}'))
        with tempfile.TemporaryDirectory() as elsewhere:
            (Path(elsewhere) / "workflows").mkdir()
            (Path(elsewhere) / "workflows" / "flow.md").write_text(self.DRAFT, encoding="utf-8")
            (self.root / ".claude").symlink_to(elsewhere)
            with mock.patch("builtins.print") as printed:
                self.assertEqual(voice_check.check_one(self.root, ".claude/workflows/flow.md"), 0)
            self.assertIn("agent-facing, not voice-checked", printed.call_args_list[0].args[0])
        self.assertEqual(self._marks(), {})

    def test_any_other_path_is_not_a_human_facing_output_and_is_not_judged(self):
        import voice_check
        self._env(self._claude("pass"), self._cursor('{"pass": true}'))
        for rel in ("notes/skills-overview.md", "learning/summary.md"):
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.DRAFT, encoding="utf-8")
            with self.subTest(rel=rel), mock.patch("builtins.print") as printed:
                self.assertEqual(voice_check.check_one(self.root, rel), 0)
                self.assertIn("not a human-facing output", printed.call_args_list[0].args[0])
        self.assertEqual(self._marks(), {})
        self.assertFalse((self.root / "fake_agent.py.called").exists())

    def test_getting_started_is_judged_and_tools_is_skipped(self):
        import voice_check
        self._env(self._claude("pass"), self._cursor('{"pass": true}'))
        for rel in ("GETTING-STARTED.md", "TOOLS.md"):
            (self.root / rel).write_text(self.DRAFT, encoding="utf-8")
        self.assertEqual(voice_check.check_one(self.root, "GETTING-STARTED.md"), 0)
        with mock.patch("builtins.print") as printed:
            self.assertEqual(voice_check.check_one(self.root, "TOOLS.md"), 0)
        self.assertIn("agent-facing, not voice-checked", printed.call_args_list[0].args[0])
        self.assertEqual(list(self._marks()), ["GETTING-STARTED.md"])
        self.assertEqual(self._marks()["GETTING-STARTED.md"]["status"], "pass")

    def test_outputs_drafts_and_audience_files_are_judged(self):
        for rel in ("drafts/plan.md", "outputs/prds/x/prd.md", "outputs/weekly/2026-12-09/update.md"):
            with self.subTest(rel=rel):
                self.assertEqual(check_voice.agent_facing_reason(rel), "")
        self.assertEqual(check_voice.agent_facing_reason("notes/x.md", "audience: team\n\nText"), "")
        for rel in ("GETTING-STARTED.md", "README.md", "docs/guides/BENEFITS.md", "kit/SETUP.md"):
            with self.subTest(rel=rel):
                self.assertEqual(check_voice.agent_facing_reason(rel), "")
        self.assertIn("agent-facing", check_voice.agent_facing_reason("TOOLS.md"))
        # An agent path wins over a human-facing file name.
        self.assertIn("agent-facing", check_voice.agent_facing_reason(".claude/skills/x/README.md"))
        self.assertIn("agent-facing", check_voice.agent_facing_reason("reference/templates/ship-signal/README.md"))
        # A kit path wins over an audience line: a template is never judged.
        self.assertIn("agent-facing", check_voice.agent_facing_reason(
            "reference/templates/ship-signal/readout.md", "audience: team\n"))

    def test_a_reply_with_no_pass_key_is_unavailable_not_a_verdict(self):
        for raw in ('{}', '{"notes": []}'):
            verdict = check_voice._parse(raw)
            self.assertFalse(verdict.ok)
            self.assertIn("no verdict", verdict.unavailable)


class PatternsOnlyCliAndHookStatusTests(unittest.TestCase):
    def test_cli_patterns_only_prints_phrase_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            draft = root / "outputs" / "prds" / "x" / "prd.md"
            draft.parent.mkdir(parents=True)
            draft.write_text(
                "What I need decided is which scope we build first.\n"
                "I recommend Transactions, Orders and Product Sales for the first build.\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(KIT / "scripts" / "check_voice.py"),
                    "--patterns-only",
                    "--root",
                    str(root),
                    str(draft),
                ],
                capture_output=True,
                text=True,
                cwd=str(KIT),
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            line = (result.stdout or "").strip().splitlines()[0]
            self.assertTrue(line.startswith("phrase check passed:"), line)
            self.assertIn("model voice judge not run", line)
            self.assertNotIn("voice check passed:", line)

    def test_hook_records_phrase_pass_not_pass(self):
        # The shared gate library.
        import importlib.util

        common_path = KIT / "scripts" / "gates" / "common.py"
        if not common_path.is_file():
            self.skipTest("scripts/gates/common.py not present")
        spec = importlib.util.spec_from_file_location("gates_common", common_path)
        self.assertIsNotNone(spec and spec.loader)
        hooks = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hooks)
        if not hasattr(hooks, "run_voice_check"):
            self.skipTest("workspace hooks have no run_voice_check")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script_dir = root / "scripts"
            script_dir.mkdir()
            shutil.copy(KIT / "scripts" / "check_voice.py", script_dir / "check_voice.py")
            draft = root / "outputs" / "prds" / "x" / "prd.md"
            draft.parent.mkdir(parents=True)
            draft.write_text(
                "What I need decided is which scope we build first.\n"
                "I recommend Transactions, Orders and Product Sales for the first build.\n",
                encoding="utf-8",
            )
            status, message = hooks.run_voice_check(root, draft)
            self.assertEqual(status, "phrase-pass")
            self.assertIn("phrase check passed:", message)
            self.assertNotEqual(status, "pass")
            record = hooks.record_gate(
                root, {}, draft, "n/a", "n/a", [], voice=status
            )
            self.assertTrue(record["ok"])
            self.assertEqual(record["voice"], "phrase-pass")


class HookTests(unittest.TestCase):
    def _run(self, relative, tool, fields, reply):
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["CLAUDE_PROJECT_DIR"] = tmp
            env["CHECK_VOICE_REPLY"] = reply
            payload = {
                "tool_name": tool,
                "tool_input": {"file_path": str(Path(tmp) / relative), **fields},
            }
            return subprocess.run(
                [sys.executable, str(HOOK)],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )

    def test_write_of_a_stiff_prd_is_blocked(self):
        result = self._run(
            "outputs/prds/reporting/prd.md",
            "Write",
            {"content": STIFF},
            json.dumps({"pass": False, "notes": [{"quote": "The product is the answer, not the pipe.", "why": "reframe"}]}),
        )
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("not the pipe", result.stderr)

    def test_short_edit_is_allowed(self):
        result = self._run(
            "outputs/prds/reporting/prd.md",
            "Edit",
            {"old_string": "v1", "new_string": "version one"},
            json.dumps({"pass": False, "notes": [{"quote": "nope", "why": "should not run"}]}),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_script_write_is_allowed(self):
        result = self._run(
            "scripts/helper.py",
            "Write",
            {"content": STIFF},
            json.dumps({"pass": False, "notes": [{"quote": "nope", "why": "should not run"}]}),
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_unavailable_judge_allows_the_write(self):
        # Soft memo prose with no deterministic AI-speak hit: model unavailable → allow.
        soft = (
            "What I need decided is the first reporting scope for the MCP build. "
            "I recommend Transactions, Orders and Product Sales for that first cut. "
            "What follows is the framing for how to think about the bet. "
            "Key takeaways are listed below so the reader can align on the narrative."
        )
        result = self._run(
            "outputs/prds/reporting/prd.md",
            "Write",
            {"content": soft},
            "not json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("did not run", result.stderr)

    def test_phrase_hits_do_not_block_when_judge_unavailable(self):
        result = self._run(
            "outputs/prds/reporting/prd.md",
            "Write",
            {"content": STIFF},
            "not json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("did not run", result.stderr)


if __name__ == "__main__":
    unittest.main()
