"""The job card, restored 2026-12-01: a big job states its scope and gets the PM's OK before it writes or fans out."""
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

    def job_card(self, name, approved="PM said go, 2026-12-04", streams="vision-plan-revision"):
        folder = self.root / "state" / "job-cards"
        folder.mkdir(exist_ok=True)
        text = CARD.format(approved=approved).replace("streams: roadmap-grooming, prds", f"streams: {streams}")
        (folder / f"{name}.md").write_text(text)

    def cli(self):
        return subprocess.run([sys.executable, str(self.root / "scripts" / "job_card.py"), "--root", str(self.root), "check"],
                              capture_output=True, text=True)

    def test_two_cards_coexist_an_approved_job_and_a_pending_one(self):
        self.job_card("job-a", streams="roadmap-grooming, prds")
        self.job_card("job-b", approved="pending", streams="launches")
        self.assertEqual(self.write("outputs/roadmap-grooming/plan.md").returncode, 0)
        self.assertEqual(self.write("outputs/prds/x/prd.md").returncode, 0)
        out = self.write("outputs/launches/x/notes.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("job-cards/job-b.md covers this path but is not usable yet", out.stderr)
        self.assertIn("not approved", out.stderr)
        self.assertIn("job-cards/job-a.md (roadmap-grooming, prds)", out.stderr)
        agent = {"subagent_type": "general-purpose", "model": "sonnet", "prompt": "x"}
        self.assertEqual(self.hook("Agent", agent).returncode, 0)
        self.assertEqual(self.hook("Agent", agent).returncode, 0)

    def test_a_pending_card_alone_still_blocks_its_own_streams_and_dispatches(self):
        self.job_card("job-b", approved="pending", streams="launches")
        out = self.write("outputs/launches/x/notes.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("not approved", out.stderr)
        agent = {"subagent_type": "general-purpose", "model": "sonnet", "prompt": "x"}
        self.hook("Agent", agent)
        self.assertEqual(self.hook("Agent", agent).returncode, 2)

    def test_the_legacy_card_and_a_job_card_cover_each_other_s_streams(self):
        self.card()
        self.job_card("job-b", streams="launches")
        self.assertEqual(self.write("outputs/roadmap-grooming/plan.md").returncode, 0)
        self.assertEqual(self.write("outputs/launches/x/notes.md").returncode, 0)
        out = self.write("outputs/external/x.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("workstream not on any approved job card", out.stderr)

    def test_an_incomplete_card_does_not_block_an_approved_one(self):
        self.job_card("job-a", streams="drafts")
        (self.root / "state" / "job-cards" / "job-b.md").write_text("enforce: on\njob: x\nstreams: drafts\napproved: go\n")
        self.assertEqual(self.write("drafts/brief.md").returncode, 0)

    def test_streams_split_on_commas_and_semicolons(self):
        sys.path.insert(0, str(KIT / "scripts"))
        import job_card
        card = job_card.parse_card("streams: roadmap-grooming; prds, launches ;external\n")
        self.assertEqual(card.streams, ("roadmap-grooming", "prds", "launches", "external"))
        self.job_card("job-a", streams="roadmap-grooming; prds")
        self.assertEqual(self.write("outputs/prds/x/prd.md").returncode, 0)
        self.assertEqual(self.write("outputs/roadmap-grooming/plan.md").returncode, 0)

    def test_load_cards_reads_the_legacy_card_and_every_job_card(self):
        sys.path.insert(0, str(KIT / "scripts"))
        import job_card
        self.card()
        self.job_card("job-a")
        self.job_card("job-b", approved="pending")
        cards = job_card.load_cards(self.root)
        self.assertEqual([c.source for c in cards], ["state/job-card.md", "state/job-cards/job-a.md", "state/job-cards/job-b.md"])
        self.assertEqual(job_card.load_card(self.root).source, "state/job-card.md")

    def test_cli_is_ok_with_one_approved_card_and_names_files_otherwise(self):
        self.job_card("job-b", approved="pending")
        out = self.cli()
        self.assertEqual(out.returncode, 2)
        self.assertIn("job-cards/job-b.md", out.stderr)
        self.job_card("job-a")
        out = self.cli()
        self.assertEqual(out.returncode, 0)
        self.assertIn("job-card: ok", out.stdout)

    def test_the_checkpoint_gate_is_active_when_any_card_is_active(self):
        sys.path.insert(0, str(KIT / "scripts"))
        import job_card
        self.job_card("job-a")
        self.job_card("job-b", approved="pending")
        (self.root / "state" / "job-cards" / "job-a.md").write_text(
            (self.root / "state" / "job-cards" / "job-a.md").read_text() + "draft: drafts/a.md\n")
        cards = job_card.load_cards(self.root)
        self.assertEqual([c.source for c in job_card.active_cards(cards, self.root)], ["state/job-cards/job-a.md"])

    def sized(self, name, size, streams, approved="PM said go, 2026-12-11", extra=""):
        folder = self.root / "state" / "job-cards"
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.md").write_text(f"enforce: on\nsize: {size}\njob: x\nstreams: {streams}\napproved: {approved}\n{extra}")
        return folder / f"{name}.md"

    def test_a_small_card_needs_only_job_streams_and_approved(self):
        self.sized("fix", "small", "drafts/brief.md")
        self.assertEqual(self.write("drafts/brief.md").returncode, 0)
        out = self.write("drafts/other.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("workstream not on the job card", out.stderr)

    def test_a_small_card_still_needs_the_user_s_ok(self):
        self.sized("fix", "small", "drafts/brief.md", approved="pending")
        self.assertIn("not approved", self.write("drafts/brief.md").stderr)

    def test_a_small_card_with_more_than_three_streams_is_refused(self):
        self.sized("fix", "small", "drafts/a.md, drafts/b.md, drafts/c.md, drafts/d.md")
        out = self.write("drafts/a.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("at most 3", out.stderr)

    def test_a_small_card_expires_after_two_hours(self):
        path = self.sized("fix", "small", "drafts/brief.md")
        old = time.time() - 3 * 3600
        os.utime(path, (old, old))
        out = self.write("drafts/brief.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("expired", out.stderr)

    def test_a_small_card_never_covers_a_fan_out(self):
        self.sized("fix", "small", "drafts/brief.md")
        agent = {"subagent_type": "general-purpose", "model": "sonnet", "prompt": "x"}
        self.hook("Agent", agent)
        out = self.hook("Agent", agent)
        self.assertEqual(out.returncode, 2)
        self.assertIn("small job does not fan out", out.stderr)

    def test_a_plan_card_skips_audience_and_stop_but_needs_read_and_keep(self):
        self.sized("p", "plan", "drafts/plan.md")
        out = self.write("drafts/plan.md")
        self.assertEqual(out.returncode, 2)
        self.assertIn("read", out.stderr)
        self.assertIn("job card missing: read, keep\n", out.stderr)
        self.sized("p", "plan", "drafts/plan.md", extra="read: the brief\nkeep: dates\n")
        self.assertEqual(self.write("drafts/plan.md").returncode, 0)

    def test_a_missing_size_counts_as_work_and_an_unknown_one_is_refused(self):
        sys.path.insert(0, str(KIT / "scripts"))
        import job_card
        self.assertEqual(job_card.parse_card("job: x\n").kind, "work")
        self.sized("w", "", "drafts/brief.md")
        self.assertIn("audience", self.write("drafts/brief.md").stderr)
        self.sized("w", "huge", "drafts/brief.md")
        self.assertIn("use work, plan or small", self.write("drafts/brief.md").stderr)

    def test_size_sets_the_checkpoint_and_small_cards_are_never_active(self):
        sys.path.insert(0, str(KIT / "scripts"))
        import job_card
        self.assertEqual(job_card.checkpoint_budget(job_card.parse_card("size: plan\n")), 20)
        self.assertEqual(job_card.checkpoint_budget(job_card.parse_card("size: work\n")), 10)
        self.assertEqual(job_card.checkpoint_budget(job_card.parse_card("size: plan\ncheckpoint: 5\n")), 5)
        self.assertIsNone(job_card.checkpoint_budget(job_card.parse_card("size: small\ncheckpoint: 5\n")))
        self.sized("fix", "small", "drafts/brief.md", extra="draft: drafts/brief.md\n")
        self.assertEqual(job_card.active_cards(job_card.load_cards(self.root), self.root), [])

    def test_code_paths_need_a_card(self):
        for path in ("scripts/tool.py", "tests/test_x.py", ".claude/hooks/h.py", ".claude/workflows/w.md",
                     ".claude/skills/s/SKILL.md", ".claude/agents/a.md", "repos/web/app.js", "prototypes/p/index.html"):
            out = self.write(path)
            self.assertEqual(out.returncode, 2, path)
            self.assertIn("job-card.md is missing", out.stderr)
        self.sized("code", "small", "scripts/tool.py")
        self.assertEqual(self.write("scripts/tool.py").returncode, 0)
        self.assertEqual(self.write("tests/test_x.py").returncode, 2)

    def test_wired_in_every_profile(self):
        for name in PROFILES:
            self.assertIn("check_job_card.py", json.dumps(json.loads((KIT / ".claude" / name).read_text())["hooks"]["PreToolUse"]), name)


if __name__ == "__main__":
    unittest.main()
