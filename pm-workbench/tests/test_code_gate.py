"""The code-read gate and the clone sync: reads route to the index, loops are capped, clones start fresh."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
GATE = KIT / ".claude" / "hooks" / "gate_code_reads.py"
sys.path.insert(0, str(KIT / "scripts"))
sys.path.insert(0, str(KIT / ".claude" / "hooks"))
import repo_sync  # noqa: E402

POLICY = {"mcp_prefix": "mcp__index__", "budget": 3, "repos": {
    "indexed-fresh": {"mcp_repo_id": "acme/indexed-fresh", "index_as_of": "2999-01-01", "max_index_age_days": 30},
    "indexed-stale": {"mcp_repo_id": "acme/indexed-stale", "index_as_of": "2000-01-01", "slug": "acme/indexed-stale"},
    "local-only": {"mcp_repo_id": None, "paths": ["/work/local-only-copy"]}}}


def tool_use(name, **inp):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": name, "input": inp}]}}


def typed(text="go"):
    return {"type": "user", "message": {"content": [{"type": "text", "text": text}]}}


class GateCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.put_policy(POLICY)

    def put_policy(self, policy):
        p = self.dir / "reference" / "context"
        p.mkdir(parents=True, exist_ok=True)
        (p / "code-access.json").write_text(json.dumps(policy), encoding="utf-8")

    def run_gate(self, tool, history=(), transcript_name="t.jsonl", extra=None, **inp):
        t = self.dir / transcript_name
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text("\n".join(json.dumps(r) for r in [typed(), *history]))
        payload = {"tool_name": tool, "tool_input": inp, "transcript_path": str(t), **(extra or {})}
        return subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload), capture_output=True,
                              text=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.dir)})

    def greps(self, n, repo="local-only"):
        return [tool_use("Bash", command="grep -rn foo repos/%s/src" % repo) for _ in range(n)]


class RoutingTests(GateCase):
    def test_a_fresh_index_blocks_a_bash_grep_and_names_the_tool(self):
        r = self.run_gate("Bash", command="grep -rn foo repos/indexed-fresh/src")
        self.assertEqual(r.returncode, 2)
        self.assertIn("mcp__index__query_graph", r.stderr)
        self.assertIn("acme/indexed-fresh", r.stderr)

    def test_a_fresh_index_also_blocks_read_grep_and_glob(self):
        for tool, inp in (("Read", {"file_path": str(self.dir / "repos/indexed-fresh/a.ts")}),
                          ("Grep", {"pattern": "x", "path": str(self.dir / "repos/indexed-fresh")}),
                          ("Glob", {"pattern": "*.ts", "path": str(self.dir / "repos/indexed-fresh")})):
            with self.subTest(tool=tool):
                self.assertEqual(self.run_gate(tool, **inp).returncode, 2)

    def test_a_stale_index_is_not_trusted_and_falls_back_to_the_budget(self):
        r = self.run_gate("Bash", command="gh api repos/acme/indexed-stale/contents/src/a.ts")
        self.assertEqual(r.returncode, 0)
        r = self.run_gate("Bash", history=self.greps(3, "indexed-stale"), command="cat repos/indexed-stale/a.ts")
        self.assertEqual(r.returncode, 2)
        self.assertIn("days old", r.stderr)

    def test_gh_api_contents_is_a_code_read(self):
        r = self.run_gate("Bash", history=[tool_use("Bash", command="gh api repos/acme/indexed-stale/contents/a")] * 3,
                          command="gh api repos/acme/indexed-stale/git/trees/HEAD?recursive=1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("code-repo-explorer", r.stderr)


class BudgetTests(GateCase):
    def test_reads_under_the_budget_pass(self):
        self.assertEqual(self.run_gate("Bash", history=self.greps(2), command="grep -n x repos/local-only/a").returncode, 0)

    def test_the_read_after_the_budget_is_sent_to_the_explorer(self):
        r = self.run_gate("Bash", history=self.greps(3), command="grep -n x repos/local-only/a")
        self.assertEqual(r.returncode, 2)
        self.assertIn("code-repo-explorer", r.stderr)
        self.assertIn("3 code-read calls", r.stderr)

    def test_one_named_file_read_is_still_allowed_over_budget(self):
        r = self.run_gate("Read", history=self.greps(5), file_path=str(self.dir / "repos/local-only/a.ts"))
        self.assertEqual(r.returncode, 0)

    def test_a_new_pm_message_resets_the_count(self):
        history = [*self.greps(5), typed("next question")]
        self.assertEqual(self.run_gate("Bash", history=history, command="grep -n x repos/local-only/a").returncode, 0)

    def test_extra_paths_count_as_the_repo(self):
        r = self.run_gate("Bash", history=self.greps(3), command="ls /work/local-only-copy/src")
        self.assertEqual(r.returncode, 2)

    def test_subagents_are_never_gated(self):
        r = self.run_gate("Bash", history=self.greps(9), transcript_name="subagents/agent-1.jsonl",
                          command="grep -rn x repos/indexed-fresh")
        self.assertEqual(r.returncode, 0)
        r = self.run_gate("Bash", history=self.greps(9), extra={"agent_id": "a1"}, command="grep -rn x repos/indexed-fresh")
        self.assertEqual(r.returncode, 0)


class NotCodeReadsTests(GateCase):
    def test_git_metadata_and_workbench_scripts_are_not_code_reads(self):
        for cmd in ("git -C repos/local-only log -1 --format=%h | head -1",
                    "python3 scripts/repo_sync.py --root . --quiet",
                    "cd repos/local-only && git status | head"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.run_gate("Bash", history=self.greps(9), command=cmd).returncode, 0)

    def test_a_test_run_piped_to_tail_inside_a_configured_repo_is_not_a_read(self):
        for cmd in ("cd /work/local-only-copy/tools && python3 -m unittest test_hook test_gate 2>&1 | tail -25",
                    "cd repos/local-only && python3 -m pytest -q | head -20",
                    "python3 -m unittest discover -s repos/local-only/tests | wc -l"):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.run_gate("Bash", history=self.greps(9), command=cmd).returncode, 0)

    def test_a_heredoc_body_that_mentions_read_verbs_is_not_a_read(self):
        cmd = "cd repos/local-only/tools && python3 - <<'E'\nimport subprocess\nprint('cat ls grep repos/local-only')\nE\n"
        self.assertEqual(self.run_gate("Bash", history=self.greps(9), command=cmd).returncode, 0)

    def test_a_read_after_cd_into_the_repo_still_counts(self):
        r = self.run_gate("Bash", history=self.greps(3), command="cd repos/local-only && grep -rn foo src | head")
        self.assertEqual(r.returncode, 2)

    def test_a_pipeline_that_reads_the_repo_first_still_counts(self):
        r = self.run_gate("Bash", history=self.greps(3), command="grep -rn foo repos/local-only/src | head -5")
        self.assertEqual(r.returncode, 2)

    def test_commands_that_touch_nothing_in_a_configured_repo_pass(self):
        self.assertEqual(self.run_gate("Bash", history=self.greps(9), command="ls drafts | head").returncode, 0)

    def test_no_policy_file_means_no_gate(self):
        (self.dir / "reference" / "context" / "code-access.json").unlink()
        self.assertEqual(self.run_gate("Bash", command="grep -rn x repos/indexed-fresh").returncode, 0)

    def test_a_broken_policy_or_payload_fails_open(self):
        (self.dir / "reference" / "context" / "code-access.json").write_text("{nope")
        self.assertEqual(self.run_gate("Bash", command="grep -rn x repos/indexed-fresh").returncode, 0)
        r = subprocess.run([sys.executable, str(GATE)], input="not json", capture_output=True, text=True,
                           env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.dir)})
        self.assertEqual(r.returncode, 0)

    def test_decisions_are_logged(self):
        self.run_gate("Bash", command="grep -rn x repos/indexed-fresh")
        rows = [json.loads(l) for l in (self.dir / "state" / "hooks" / "hook-log.jsonl").read_text().splitlines()]
        self.assertEqual(rows[-1]["decision"], "mcp")
        self.assertEqual(rows[-1]["repo"], "indexed-fresh")


ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def git(cwd, *a):
    return subprocess.run(["git", "-C", str(cwd), *a], check=True, capture_output=True, text=True, env=ENV).stdout.strip()


class SyncCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "--bare", "-q", str(self.origin)], check=True, env=ENV)
        git(self.origin, "symbolic-ref", "HEAD", "refs/heads/main")
        self.seed = self.tmp / "seed"
        subprocess.run(["git", "init", "-q", str(self.seed)], check=True, env=ENV)
        git(self.seed, "checkout", "-q", "-b", "main")
        self.commit(self.seed, "a.txt", "one")
        git(self.seed, "remote", "add", "origin", str(self.origin))
        git(self.seed, "push", "-q", "-u", "origin", "main")
        self.repos = self.tmp / "live" / "repos"
        self.repos.mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.repos / "proj")], check=True, env=ENV)
        self.proj = self.repos / "proj"

    def commit(self, repo, name, text):
        (Path(repo) / name).write_text(text)
        git(repo, "add", name)
        git(repo, "commit", "-q", "-m", "c " + text)

    def advance(self, n):
        for i in range(n):
            self.commit(self.seed, "f%d.txt" % i, "x%d" % i)
        git(self.seed, "push", "-q", "origin", "main")


class SyncTests(SyncCase):
    def test_a_clean_clone_is_fast_forwarded(self):
        self.advance(3)
        r = repo_sync.sync_one(self.proj)
        self.assertEqual((r["status"], r["behind"]), ("updated", 3))
        self.assertEqual(git(self.proj, "rev-parse", "HEAD"), git(self.seed, "rev-parse", "HEAD"))

    def test_an_up_to_date_clone_is_reported_as_such(self):
        self.assertEqual(repo_sync.sync_one(self.proj)["status"], "up-to-date")

    def test_tracked_changes_are_never_overwritten(self):
        self.advance(2)
        (self.proj / "a.txt").write_text("my edit")
        r = repo_sync.sync_one(self.proj)
        self.assertEqual(r["status"], "skipped-local-changes")
        self.assertEqual((self.proj / "a.txt").read_text(), "my edit")

    def test_untracked_files_do_not_block_the_update(self):
        self.advance(1)
        (self.proj / "scratch.lock").write_text("x")
        self.assertEqual(repo_sync.sync_one(self.proj)["status"], "updated")
        self.assertTrue((self.proj / "scratch.lock").exists())

    def test_a_clone_with_its_own_commits_is_left_alone(self):
        self.commit(self.proj, "mine.txt", "mine")
        self.advance(1)
        self.assertEqual(repo_sync.sync_one(self.proj)["status"], "skipped-ahead")

    def test_a_symlink_is_never_touched(self):
        link = self.repos / "linked"
        link.symlink_to(self.proj)
        self.advance(2)
        self.assertEqual(repo_sync.sync_one(link)["status"], "skipped-symlink")
        self.assertEqual(git(self.proj, "rev-list", "--count", "HEAD..@{u}"), "0")  # not even fetched through the link

    def test_an_unreachable_remote_is_reported_not_raised(self):
        git(self.proj, "remote", "set-url", "origin", str(self.tmp / "gone.git"))
        self.assertEqual(repo_sync.sync_one(self.proj)["status"], "fetch-failed")

    def test_main_writes_state_and_prints_what_moved(self):
        self.advance(2)
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            repo_sync.main(["--root", str(self.tmp / "live"), "--quiet"])
        self.assertIn("proj: 2 commits pulled", buf.getvalue())
        state = json.loads((self.tmp / "live" / "state" / "repo-sync.json").read_text())
        self.assertEqual(state["repos"][0]["status"], "updated")

    def test_quiet_prints_nothing_when_nothing_moved(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            repo_sync.main(["--root", str(self.tmp / "live"), "--quiet"])
        self.assertEqual(buf.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
