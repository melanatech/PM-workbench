"""Usage review inputs: other tools' counts reach the pack, and configured monthly jobs run without failing the job."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))
import editor_insights  # noqa: E402
import usage_review_data  # noqa: E402


class OtherTools(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_no_inputs_says_none(self):
        text = "\n".join(usage_review_data.other_tools_section(self.root))
        self.assertIn("## Other tools", text)
        self.assertIn("None. state/usage-inputs/ has no files.", text)

    def test_an_input_file_appears_labelled_as_all_projects(self):
        folder = self.root / "state" / "usage-inputs"
        folder.mkdir(parents=True)
        (folder / "2026-12-sample-tool.md").write_text("# Sample tool, 2026-12\n\n- Sessions: 41\n- Tokens, year to date: 9,000,000\n", encoding="utf-8")
        text = "\n".join(usage_review_data.other_tools_section(self.root))
        self.assertIn("all projects on this machine", text)
        self.assertIn("### 2026-12-sample-tool.md", text)
        self.assertIn("- Sessions: 41", text)

    def test_a_long_file_is_capped_and_points_at_the_file(self):
        folder = self.root / "state" / "usage-inputs"
        folder.mkdir(parents=True)
        (folder / "big.md").write_text("\n".join(f"- row {n}" for n in range(100)), encoding="utf-8")
        text = "\n".join(usage_review_data.other_tools_section(self.root))
        self.assertIn("- row 79", text)
        self.assertNotIn("- row 80", text)
        self.assertIn("20 more lines not shown; open state/usage-inputs/big.md", text)

    def test_the_pack_includes_the_section(self):
        import datetime as dt
        folder = self.root / "state" / "usage-inputs"
        folder.mkdir(parents=True)
        (folder / "x.md").write_text("- Sessions: 7\n", encoding="utf-8")
        home = self.root / "home"
        home.mkdir()
        pack = usage_review_data.build(self.root, home, dt.datetime(2026, 11, 1), None)
        self.assertIn("## Other tools", pack)
        self.assertIn("- Sessions: 7", pack)
        self.assertLess(pack.index("## Other tools"), pack.index("## Previous review"))


class MonthlyJobs(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "reference" / "context").mkdir(parents=True)
        self._root_patch = mock.patch.object(editor_insights, "ROOT", self.root)
        self._root_patch.start()

    def tearDown(self):
        self._root_patch.stop()
        self._tmp.cleanup()

    def write_config(self, jobs):
        (self.root / "reference" / "context" / "monthly-jobs.json").write_text(json.dumps(jobs), encoding="utf-8")

    def test_no_config_is_no_jobs(self):
        self.assertEqual(editor_insights.monthly_jobs(False), [])

    def test_a_job_runs_from_the_workspace(self):
        self.write_config([{"name": "writes-input", "command": f"{sys.executable} -c \"open('ran.txt','w').write('yes')\""}])
        notes = editor_insights.monthly_jobs(False)
        self.assertEqual(notes, ["monthly job writes-input: ok."])
        self.assertEqual((self.root / "ran.txt").read_text(encoding="utf-8"), "yes")

    def test_a_failing_job_prints_its_line_and_the_run_still_passes(self):
        self.write_config([
            {"name": "breaks", "command": f"{sys.executable} -c \"import sys; print('no skill here'); sys.exit(3)\""},
            {"name": "missing-binary", "command": "no-such-binary-for-this-test --flag"},
            {"name": "fine", "command": f"{sys.executable} -c \"print('done')\""},
        ])
        with mock.patch.object(editor_insights, "claude", return_value=(True, "claude: ok")), \
                mock.patch.object(editor_insights, "codex", return_value=(True, "codex: ok")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = editor_insights.main(["--root", str(self.root)])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("monthly job breaks: failed (exit 3). no skill here", text)
        self.assertIn("monthly job missing-binary: failed (", text)
        self.assertIn("monthly job fine: ok. done", text)

    def test_only_skips_the_jobs_and_dry_run_prints_them(self):
        self.write_config([{"name": "j", "command": "echo hi"}])
        with mock.patch.object(editor_insights, "claude", return_value=(True, "claude: ok")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                editor_insights.main(["--root", str(self.root), "--only", "claude"])
            self.assertNotIn("monthly job", out.getvalue())
        self.assertEqual(editor_insights.monthly_jobs(True), ["monthly job j: echo hi"])

    def test_a_broken_config_is_one_line_not_a_crash(self):
        (self.root / "reference" / "context" / "monthly-jobs.json").write_text("{not json", encoding="utf-8")
        notes = editor_insights.monthly_jobs(False)
        self.assertEqual(len(notes), 1)
        self.assertIn("is not valid JSON", notes[0])

    def test_the_shipped_example_is_valid(self):
        data = json.loads((KIT / "reference" / "context" / "monthly-jobs.example.json").read_text(encoding="utf-8"))
        self.assertTrue(all(job["name"] and job["command"] for job in data))


if __name__ == "__main__":
    unittest.main()
