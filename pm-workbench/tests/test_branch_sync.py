"""branch_sync merges main and stacked parents into eligible branches without pushing, force-moving, or thrashing worktrees."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "tools" / "branch-sync"))
import branch_sync  # noqa: E402


GIT_ENV = dict(
    os.environ,
    GIT_AUTHOR_NAME="t",
    GIT_AUTHOR_EMAIL="t@t",
    GIT_COMMITTER_NAME="t",
    GIT_COMMITTER_EMAIL="t@t",
    PS_NO_GH="1",
)


def g(cwd, *a, date=None):
    env = dict(GIT_ENV)
    if date:
        env["GIT_COMMITTER_DATE"] = date
        env["GIT_AUTHOR_DATE"] = date
    return subprocess.run(["git", "-C", str(cwd), *a], capture_output=True, text=True, check=True, env=env).stdout.strip()


def commit(cwd, name, text, date=None):
    p = Path(cwd) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    g(cwd, "add", name)
    g(cwd, "commit", "-qm", "add " + name, date=date)


class Sync(unittest.TestCase):
    def setUp(self):
        self._old_no_gh = os.environ.get("PS_NO_GH")
        os.environ["PS_NO_GH"] = "1"
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.origin, self.clone = t / "origin.git", t / "clone"
        g(t, "init", "-q", "--bare", "-b", "main", str(self.origin))
        g(t, "clone", "-q", str(self.origin), str(self.clone))
        g(self.clone, "config", "user.name", "t")
        g(self.clone, "config", "user.email", "t@t")
        commit(self.clone, "a.txt", "one\n")
        g(self.clone, "push", "-q", "origin", "main")
        for b in ("feat/clean", "feat/clash", "feat/fresh", "backup/pre-rebase", "release/v1"):
            g(self.clone, "branch", b)
        for b, f, txt in (("feat/clean", "mine.txt", "x\n"), ("feat/clash", "a.txt", "mine\n"),
                          ("backup/pre-rebase", "bak.txt", "bak\n"), ("release/v1", "rel.txt", "r\n")):
            g(self.clone, "checkout", "-q", b)
            commit(self.clone, f, txt)
        g(self.clone, "checkout", "-q", "main")
        commit(self.clone, "a.txt", "main change\n")
        commit(self.clone, "b.txt", "b\n")
        g(self.clone, "push", "-q", "origin", "main")
        # Default config: NO pattern required!
        self.cfg = {"path": str(self.clone), "base": "main", "use_gh": False}

    def tearDown(self):
        if self._old_no_gh is None:
            os.environ.pop("PS_NO_GH", None)
        else:
            os.environ["PS_NO_GH"] = self._old_no_gh
        self.tmp.cleanup()

    def run_sync(self, dry=False, cfg=None):
        res = branch_sync.sync_repo(cfg or self.cfg, dry)
        self.assertEqual(res["error"], "")
        return {b["branch"]: b for b in res["branches"]}

    def test_default_syncs_all_eligible_branches_without_ideas_prefix_and_skips_backups(self):
        before = {b: g(self.clone, "rev-parse", b) for b in ("feat/clash", "backup/pre-rebase", "release/v1", "main")}
        r = self.run_sync()
        self.assertEqual(r["feat/clean"]["status"], "updated")
        self.assertEqual(r["feat/fresh"]["status"], "updated")  # fast-forwarded cleanly
        self.assertEqual(r["feat/clash"]["status"], "conflict")
        self.assertIn("a.txt", r["feat/clash"]["files"])
        self.assertNotIn("backup/pre-rebase", r)
        self.assertNotIn("release/v1", r)
        self.assertNotIn("main", r)
        self.assertEqual(g(self.clone, "rev-parse", "feat/clash"), before["feat/clash"])
        self.assertEqual(g(self.clone, "rev-parse", "backup/pre-rebase"), before["backup/pre-rebase"])
        self.assertEqual(g(self.clone, "rev-parse", "release/v1"), before["release/v1"])
        g(self.clone, "merge-base", "--is-ancestor", "origin/main", "feat/clean")
        g(self.clone, "merge-base", "--is-ancestor", "origin/main", "feat/fresh")
        self.assertEqual(g(self.clone, "worktree", "list").count("\n"), 0)
        self.assertEqual(g(self.origin, "branch", "--list", "feat/*"), "")  # nothing pushed
        # Second run sees already-updated branches as current
        r2 = self.run_sync()
        self.assertEqual(r2["feat/clean"]["status"], "current")
        self.assertEqual(r2["feat/fresh"]["status"], "current")

    def test_optional_pattern_and_exclude_filters_still_work(self):
        g(self.clone, "checkout", "-qb", "other/skip", "origin/main~2")
        commit(self.clone, "z.txt", "z\n")
        g(self.clone, "checkout", "-q", "main")
        r = self.run_sync(cfg={"path": str(self.clone), "base": "main", "patterns": ["feat/*"], "excludes": ["feat/fresh"], "use_gh": False})
        self.assertIn("feat/clean", r)
        self.assertNotIn("feat/fresh", r)
        self.assertNotIn("other/skip", r)

    def test_stacked_branches_sync_root_to_child_in_topological_order(self):
        # Build a 3-deep stack off pre-advance main: stack/01 -> stack/02 -> stack/03
        g(self.clone, "checkout", "-qb", "stack/01", "origin/main~2")
        commit(self.clone, "s1.txt", "s1\n")
        g(self.clone, "checkout", "-qb", "stack/02")
        commit(self.clone, "s2.txt", "s2\n")
        g(self.clone, "checkout", "-qb", "stack/03")
        commit(self.clone, "s3.txt", "s3\n")
        g(self.clone, "checkout", "-q", "main")

        res = branch_sync.sync_repo(self.cfg, dry=False)
        order = [b["branch"] for b in res["branches"] if b["branch"].startswith("stack/")]
        self.assertEqual(order, ["stack/01", "stack/02", "stack/03"])
        by_name = {b["branch"]: b for b in res["branches"]}
        self.assertIsNone(by_name["stack/01"]["parent"])
        self.assertEqual(by_name["stack/02"]["parent"], "stack/01")
        self.assertEqual(by_name["stack/03"]["parent"], "stack/02")
        for name in ("stack/01", "stack/02", "stack/03"):
            self.assertEqual(by_name[name]["status"], "updated")
            g(self.clone, "merge-base", "--is-ancestor", "origin/main", name)
        g(self.clone, "merge-base", "--is-ancestor", "stack/01", "stack/02")
        g(self.clone, "merge-base", "--is-ancestor", "stack/02", "stack/03")

    def test_stacked_descendants_skip_when_parent_conflicts(self):
        # stack/bad-root conflicts on a.txt; stack/child and stack/grandchild sit above it
        g(self.clone, "checkout", "-qb", "stack/bad-root", "origin/main~2")
        commit(self.clone, "a.txt", "conflicting root edit\n")
        g(self.clone, "checkout", "-qb", "stack/child")
        commit(self.clone, "child.txt", "c\n")
        g(self.clone, "checkout", "-qb", "stack/grandchild")
        commit(self.clone, "grand.txt", "g\n")
        g(self.clone, "checkout", "-q", "main")

        before_child = g(self.clone, "rev-parse", "stack/child")
        before_grand = g(self.clone, "rev-parse", "stack/grandchild")
        r = self.run_sync()
        self.assertEqual(r["stack/bad-root"]["status"], "conflict")
        self.assertEqual(r["stack/child"]["status"], "skipped")
        self.assertIn("parent stack/bad-root had conflicts", r["stack/child"]["note"])
        self.assertEqual(r["stack/grandchild"]["status"], "skipped")
        self.assertIn("parent stack/bad-root had conflicts", r["stack/grandchild"]["note"])
        self.assertEqual(g(self.clone, "rev-parse", "stack/child"), before_child)
        self.assertEqual(g(self.clone, "rev-parse", "stack/grandchild"), before_grand)

    def test_gh_open_pr_base_detects_stack_even_after_parent_rebased(self):
        # Simulate parent rebased so parent is no longer a git ancestor of child, while open PR says child -> parent
        g(self.clone, "checkout", "-qb", "pr/parent", "origin/main~2")
        commit(self.clone, "p.txt", "v1\n")
        g(self.clone, "checkout", "-qb", "pr/child")
        commit(self.clone, "c.txt", "child\n")
        # Amend parent so it is no longer a commit ancestor of pr/child
        g(self.clone, "checkout", "-q", "pr/parent")
        commit(self.clone, "p2.txt", "extra on parent\n")
        g(self.clone, "checkout", "-q", "main")

        orig_gh = branch_sync.gh_pr_info
        try:
            branch_sync.gh_pr_info = lambda repo, enabled=True: (
                {"pr/parent": "main", "pr/child": "pr/parent"},
                {"feat/fresh": {g(self.clone, "rev-parse", "feat/fresh")}},  # closed PR branch excluded
            )
            r = self.run_sync(cfg={"path": str(self.clone), "base": "main", "use_gh": True})
        finally:
            branch_sync.gh_pr_info = orig_gh

        self.assertNotIn("feat/fresh", r)  # closed PR at current tip skipped
        self.assertIsNone(r["pr/parent"]["parent"])
        self.assertEqual(r["pr/child"]["parent"], "pr/parent")
        self.assertEqual(r["pr/parent"]["status"], "updated")
        self.assertEqual(r["pr/child"]["status"], "updated")
        g(self.clone, "merge-base", "--is-ancestor", "pr/parent", "pr/child")
        g(self.clone, "merge-base", "--is-ancestor", "origin/main", "pr/child")

    def test_dirty_active_worktree_skips_only_that_branch_and_syncs_all_others(self):
        g(self.clone, "checkout", "-qb", "work/active-dirty", "origin/main~2")
        commit(self.clone, "work.txt", "v1\n")
        (self.clone / "work.txt").write_text("uncommitted edit in IDE\n")

        r = self.run_sync()
        # Dirty checked-out branch is skipped untouched
        self.assertEqual(r["work/active-dirty"]["status"], "skipped")
        self.assertIn("uncommitted changes", r["work/active-dirty"]["note"])
        self.assertEqual((self.clone / "work.txt").read_text(), "uncommitted edit in IDE\n")
        # Meanwhile non-checked-out branches STILL synced in memory without touching the dirty worktree!
        self.assertEqual(r["feat/clean"]["status"], "updated")
        self.assertEqual(r["feat/fresh"]["status"], "updated")
        self.assertEqual(r["feat/clash"]["status"], "conflict")
        g(self.clone, "merge-base", "--is-ancestor", "origin/main", "feat/clean")

    def test_checked_out_clean_branch_updates_in_place_and_conflict_leaves_tree_clean(self):
        g(self.clone, "checkout", "-q", "feat/clash")
        r = self.run_sync()
        self.assertEqual(r["feat/clash"]["status"], "conflict")
        self.assertEqual(g(self.clone, "status", "--porcelain"), "")

        g(self.clone, "checkout", "-q", "feat/clean")
        # Reset feat/clean back behind main to verify clean checked-out merge in place
        g(self.clone, " checkout", "-q", "main") if False else None
        g(self.clone, "checkout", "-qb", "feat/checked-clean", "origin/main~2")
        commit(self.clone, "cc.txt", "cc\n")
        r2 = self.run_sync()
        self.assertEqual(r2["feat/checked-clean"]["status"], "updated")
        self.assertTrue((self.clone / "b.txt").is_file())
        self.assertEqual(g(self.clone, "status", "--porcelain"), "")

    def test_dry_run_previews_clean_and_stack_conflicts_without_modifying_refs_or_objects(self):
        # Stack where root merges cleanly, child conflicts with main's a.txt!
        g(self.clone, "checkout", "-qb", "stack/ok", "origin/main~2")
        commit(self.clone, "ok.txt", "ok\n")
        g(self.clone, "checkout", "-qb", "stack/later-clash")
        commit(self.clone, "a.txt", "child conflict\n")
        g(self.clone, "checkout", "-q", "main")

        refs_before = g(self.clone, "for-each-ref", "--format=%(refname) %(objectname)")
        objs_dir = self.clone / ".git" / "objects"
        objs_before = sorted(str(p.relative_to(objs_dir)) for p in objs_dir.rglob("*") if p.is_file())

        r = self.run_sync(dry=True)
        self.assertEqual(r["feat/clean"]["status"], "would-update")
        self.assertEqual(r["feat/clash"]["status"], "conflict")
        self.assertEqual(r["stack/ok"]["status"], "would-update")
        self.assertEqual(r["stack/later-clash"]["status"], "conflict")
        self.assertIn("a.txt", r["stack/later-clash"]["files"])

        self.assertEqual(g(self.clone, "for-each-ref", "--format=%(refname) %(objectname)"), refs_before)
        objs_after = sorted(str(p.relative_to(objs_dir)) for p in objs_dir.rglob("*") if p.is_file())
        self.assertEqual(objs_after, objs_before)

    def test_stale_standalone_branch_is_skipped_by_default_unless_parent_of_active_or_all_ages(self):
        old_date = "2020-01-01T00:00:00+00:00"
        g(self.clone, "checkout", "-qb", "old/abandoned", "origin/main~2")
        commit(self.clone, "old.txt", "old\n", date=old_date)
        g(self.clone, "checkout", "-qb", "old/parent-of-active", "origin/main~2")
        commit(self.clone, "op.txt", "op\n", date=old_date)
        g(self.clone, "checkout", "-qb", "active/child")
        commit(self.clone, "ac.txt", "ac\n")
        g(self.clone, "checkout", "-q", "main")

        r = self.run_sync()
        self.assertNotIn("old/abandoned", r)
        self.assertIn("old/parent-of-active", r)
        self.assertIn("active/child", r)
        self.assertEqual(r["active/child"]["parent"], "old/parent-of-active")

        r_all = self.run_sync(cfg={"path": str(self.clone), "base": "main", "active_days": 0, "use_gh": False})
        self.assertIn("old/abandoned", r_all)

    def test_config_roundtrip_defaults_to_all_branches(self):
        p = Path(self.tmp.name) / "cfg.json"
        branch_sync.init_config([str(self.clone)], base="main", path=p)
        loaded = branch_sync.load_config(p)
        self.assertEqual(loaded[0]["patterns"], [])
        self.assertIsNone(branch_sync.load_config(Path(self.tmp.name) / "missing.json"))


class Archive(unittest.TestCase):
    """Retiring dead branches keeps every tip under refs/archive/<date>/ and never touches base or checked-out branches."""
    setUp = Sync.setUp
    tearDown = Sync.tearDown

    def heads(self):
        return set(g(self.clone, "for-each-ref", "--format=%(refname:short)", "refs/heads").split())

    def run_archive(self, globs, stale=None, keep=(), dry=False, day="2026-12-10"):
        branch_sync.LOG_DIR = Path(self.tmp.name) / "logs"
        return branch_sync.run_archive(self.clone, "main", globs, stale, list(keep), day, dry)

    def test_dry_run_changes_no_ref_and_writes_no_manifest(self):
        before = self.heads()
        text, entries = self.run_archive(["backup/*"], dry=True)
        self.assertEqual(self.heads(), before)
        self.assertEqual([e["status"] for e in entries], ["would-archive"])
        self.assertEqual(g(self.clone, "for-each-ref", "refs/archive"), "")
        self.assertFalse((Path(self.tmp.name) / "logs").exists())

    def test_archive_keeps_the_tip_writes_a_manifest_and_restores(self):
        sha = g(self.clone, "rev-parse", "backup/pre-rebase")
        _, entries = self.run_archive(["backup/*"])
        self.assertNotIn("backup/pre-rebase", self.heads())
        self.assertEqual(g(self.clone, "rev-parse", "refs/archive/2026-12-10/backup/pre-rebase"), sha)
        manifest = json.loads((Path(self.tmp.name) / "logs" / "branch-archive-2026-12-10.json").read_text())
        row = manifest["entries"][0]
        self.assertEqual((row["branch"], row["sha"], row["status"]), ("backup/pre-rebase", sha, "archived"))
        g(self.clone, "gc", "--prune=now", "-q")  # the commit survives a prune because the archive ref holds it
        subprocess.run(row["restore_cmd"], shell=True, check=True, capture_output=True)
        self.assertEqual(g(self.clone, "rev-parse", "backup/pre-rebase"), sha)

    def test_stale_before_retires_old_bases_but_never_main_keep_or_checked_out(self):
        wt = Path(self.tmp.name) / "wt"
        g(self.clone, "worktree", "add", "-q", str(wt), "feat/fresh")
        _, entries = self.run_archive([], stale=branch_sync.parse_day("2099-01-01"), keep=["feat/clean"])
        heads = self.heads()
        self.assertTrue({"main", "feat/clean", "feat/fresh"} <= heads)  # main base, kept, checked out
        self.assertFalse({"feat/clash", "backup/pre-rebase", "release/v1"} & heads)
        self.assertTrue(g(self.clone, "rev-parse", "--verify", "refs/archive/2026-12-10/feat/clash"))
        self.assertEqual(g(self.clone, "for-each-ref", "refs/archive/2026-12-10/main"), "")
        self.assertEqual(g(self.clone, "for-each-ref", "refs/archive/2026-12-10/feat/fresh"), "")

    def test_recent_bases_are_not_stale(self):
        self.run_archive([], stale=branch_sync.parse_day("2000-01-01"))
        self.assertIn("feat/clean", self.heads())

    def test_existing_archive_ref_at_another_commit_keeps_the_head(self):
        g(self.clone, "update-ref", "refs/archive/2026-12-10/backup/pre-rebase", g(self.clone, "rev-parse", "main"))
        _, entries = self.run_archive(["backup/*"])
        self.assertEqual(entries[0]["status"], "error")
        self.assertIn("backup/pre-rebase", self.heads())

    def test_archived_branches_no_longer_come_up_as_sync_candidates(self):
        self.run_archive(["feat/clash"])
        res = branch_sync.sync_repo(self.cfg, True)
        self.assertNotIn("feat/clash", {b["branch"] for b in res["branches"]})

    def test_cli_needs_one_repo_and_valid_dates(self):
        self.assertEqual(branch_sync.main(["--archive-refs", "x/*"]), 2)
        self.assertEqual(branch_sync.main(["--repo", str(self.clone), "--archive-stale-before", "nope"]), 2)


if __name__ == "__main__":
    unittest.main()
