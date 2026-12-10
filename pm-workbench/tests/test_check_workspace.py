"""check_workspace.py warns when a configured repo is missing or outside the workspace, and only warns."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "scripts" / "check_workspace.py"
sys.path.insert(0, str(KIT / "scripts"))
import check_workspace  # noqa: E402


class CheckWorkspace(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name).resolve()
        self.root = base / "live"
        self.elsewhere = base / "elsewhere"
        (self.root / "reference" / "context").mkdir(parents=True)
        self.elsewhere.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def policy(self, repos):
        (self.root / "reference" / "context" / "code-access.json").write_text(
            json.dumps({"preferred_repos": [], "repos": repos}), encoding="utf-8")

    def test_no_policy_file_means_nothing_to_check(self):
        self.assertEqual(check_workspace.repo_warnings(self.root), ([], 0))
        done = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0)
        self.assertIn("no repos to check", done.stdout)

    def test_real_sub_folder_passes(self):
        (self.root / "develop" / "web-app").mkdir(parents=True)
        self.policy({"web-app": {"slug": "org/web-app", "paths": ["develop/web-app"]}})
        self.assertEqual(check_workspace.repo_warnings(self.root), ([], 1))

    def test_repos_folder_passes_without_paths(self):
        (self.root / "repos" / "api").mkdir(parents=True)
        self.policy({"api": {"slug": "org/api"}})
        self.assertEqual(check_workspace.repo_warnings(self.root), ([], 1))

    def test_missing_path_warns(self):
        self.policy({"web-app": {"slug": "org/web-app", "paths": ["develop/web-app"]}})
        warnings, checked = check_workspace.repo_warnings(self.root)
        self.assertEqual(checked, 1)
        self.assertEqual(len(warnings), 1)
        self.assertIn("web-app", warnings[0])
        self.assertIn("no folder found", warnings[0])

    def test_symlink_to_a_checkout_elsewhere_warns_as_outside(self):
        target = self.elsewhere / "web-app"
        target.mkdir()
        (self.root / "develop").mkdir()
        (self.root / "develop" / "web-app").symlink_to(target)
        self.policy({"web-app": {"paths": ["develop/web-app"]}})
        warnings, _ = check_workspace.repo_warnings(self.root)
        self.assertEqual(len(warnings), 1)
        self.assertIn("outside the workspace", warnings[0])

    def test_absolute_path_outside_warns(self):
        (self.elsewhere / "web-app").mkdir()
        self.policy({"web-app": {"paths": [str(self.elsewhere / "web-app")]}})
        warnings, _ = check_workspace.repo_warnings(self.root)
        self.assertIn("outside the workspace", warnings[0])

    def test_one_good_path_clears_a_stale_one(self):
        (self.root / "develop" / "web-app").mkdir(parents=True)
        self.policy({"web-app": {"paths": ["/nowhere/web-app", "develop/web-app"]}})
        self.assertEqual(check_workspace.repo_warnings(self.root)[0], [])

    def test_placeholder_entry_is_skipped(self):
        self.policy({"<dir under repos/>": {"paths": ["<another absolute path>"]}})
        self.assertEqual(check_workspace.repo_warnings(self.root), ([], 0))

    def test_command_prints_warnings_and_exits_zero(self):
        self.policy({"web-app": {"paths": ["develop/web-app"]}})
        done = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0)
        self.assertIn("WARN web-app", done.stdout)


if __name__ == "__main__":
    unittest.main()
