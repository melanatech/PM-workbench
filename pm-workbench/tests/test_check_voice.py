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
            with mock.patch.dict(os.environ, {"VOICE_CHECK_CLAUDE": str(fake), "VOICE_CHECK_ALT": "0"}):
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
            with mock.patch.dict(os.environ, {"VOICE_CHECK_CLAUDE": str(fake), "VOICE_CHECK_ALT": "0"}):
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
                    mock.patch.dict(os.environ, {"VOICE_CHECK_CLAUDE": str(fake)}):
                for var in ("CHECK_VOICE_REPLY", "VOICE_CHECK_MODEL", "VOICE_CHECK_ALT", "VOICE_CHECK_CWD"):
                    os.environ.pop(var, None)
                self.assertIn("pass", check_voice.ask_model("Judge this."))

    def test_pinning_a_model_skips_the_alt_lane(self):
        with mock.patch.dict(os.environ, {"VOICE_CHECK_MODEL": "sonnet"}):
            os.environ.pop("CHECK_VOICE_REPLY", None)
            self.assertIsNone(check_voice._ask_alt_model("Judge this."))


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
        # Live Cursor hooks live under the workspace .cursor/ (not always the kit).
        import importlib.util

        common_path = Path.cwd() / ".cursor" / "hooks" / "_common.py"
        if not common_path.is_file():
            self.skipTest("workspace .cursor/hooks/_common.py not present")
        spec = importlib.util.spec_from_file_location("cursor_hooks_common", common_path)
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
