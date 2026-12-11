"""push_kit.py: each internal-build check fails on a planted problem and passes on a clean tree.

The checks take a folder, so every test plants a small temp tree. Forbidden strings are built from pieces,
so this file does not trip the checks it tests. The company layer is read from ~/productivity-suite/company
when it exists; those tests skip without it. The last test builds the real internal tree and is skipped
unless the kit's private terms file is present (it is not in a built tree).
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))

import push_kit  # noqa: E402

COMPANY = push_kit.DEFAULT_INTERNAL_REPO / "company"
HAVE_COMPANY = (COMPANY / "transforms" / "apply_manifest.py").is_file()
CHAT = "Sl" "ack"
OLD_EDITOR = "Cur" "sor"
REMOVED_NAME = "daily" "-brief"
HOME_PATH = "/Users" + "/jdoe/work"
PERSON_EMAIL = "jdoe" + "@widgets.com"
INTERNAL_HOST = "https://tool." + "int.example.com/x"


def plant(case, files):
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


class FakeRunner:
    """Stands in for git. Records every command and runs nothing."""

    def __init__(self, branch="main"):
        self.calls = []
        self.branch = branch

    def __call__(self, command, cwd):
        self.calls.append((list(command), str(cwd)))
        out = ""
        if command[:3] == ["git", "symbolic-ref", "--short"]:
            out = self.branch
        elif command[:2] == ["git", "rev-parse"] and "--show-toplevel" in command:
            out = str(cwd)
        elif command[:2] == ["git", "rev-parse"]:
            out = "abc123"
        returncode = 1 if command[:3] == ["git", "diff", "--cached"] else 0  # something is staged
        return subprocess.CompletedProcess(command, returncode, out, "")

    def verbs(self):
        return [call[0][1] for call in self.calls]


class CommandLineTests(unittest.TestCase):
    def run_main(self, argv):
        runner = FakeRunner()
        with mock.patch.object(push_kit, "public_checks", return_value=[]) as public, \
                mock.patch.object(push_kit, "build_and_check", return_value=([], {})) as built:
            code = push_kit.main(argv, runner)
        return code, runner, public, built

    def test_no_tests_is_refused_before_anything_runs(self):
        for argv in (["--dry-run", "--no-tests"], ["--message", "x", "--no-tests"]):
            code, runner, public, built = self.run_main(argv)
            self.assertEqual(code, 2, argv)
            self.assertEqual(runner.calls, [])
            public.assert_not_called()
            built.assert_not_called()

    def test_the_short_test_list_is_for_a_dry_run_only(self):
        code, runner, public, built = self.run_main(["--skip-full-suite", "--message", "x"])
        self.assertEqual(code, 2)
        self.assertEqual(runner.calls, [])

    def test_a_push_needs_a_message(self):
        self.assertEqual(self.run_main([])[0], 2)

    def test_the_two_only_flags_exclude_each_other(self):
        self.assertEqual(self.run_main(["--dry-run", "--include-public", "--public-only", "--internal-only"])[0], 2)

    def test_the_public_repo_is_never_touched_without_include_public(self):
        code, runner, public, built = self.run_main(["--dry-run"])
        self.assertEqual(code, 0)
        public.assert_not_called()
        built.assert_called_once()
        code, runner, public, built = self.run_main(["--dry-run", "--internal-only"])
        public.assert_not_called()
        self.assertEqual(self.run_main(["--dry-run", "--public-only"])[0], 2)
        self.assertEqual(self.run_main(["--message", "x", "--public-only"])[0], 2)
        self.assertEqual(self.run_main(["--dry-run", "--include-public", "--internal-only"])[0], 2)

    def test_include_public_adds_the_public_checks(self):
        code, runner, public, built = self.run_main(["--dry-run", "--include-public"])
        self.assertEqual(code, 0)
        public.assert_called_once()
        built.assert_called_once()

    def test_a_default_push_commits_to_the_internal_repo_only(self):
        runner = FakeRunner()
        with mock.patch.object(push_kit, "public_checks") as public, \
                mock.patch.object(push_kit, "build_and_check", return_value=([], {})), \
                mock.patch.object(push_kit, "publish", return_value=[]) as publish:
            code = push_kit.main(["--message", "m"], runner)
        self.assertEqual(code, 0)
        public.assert_not_called()
        self.assertEqual(publish.call_args[0][4:6], (False, True))

    def test_an_abbreviated_no_tests_flag_is_not_accepted_as_something_else(self):
        with self.assertRaises(SystemExit):
            push_kit.parse_args(["--dry-run", "--no-test"])

    def test_a_failed_check_stops_before_any_commit(self):
        runner = FakeRunner()
        failing = [push_kit.Check("planted failure", ["problem"])]
        with mock.patch.object(push_kit, "public_checks", return_value=failing), \
                mock.patch.object(push_kit, "build_and_check", return_value=([], {})):
            code = push_kit.main(["--message", "m", "--include-public"], runner)
        self.assertEqual(code, 1)
        self.assertEqual(runner.calls, [])

    def test_a_dry_run_never_calls_git_even_when_every_check_passes(self):
        runner = FakeRunner()
        with mock.patch.object(push_kit, "public_checks", return_value=[push_kit.Check("ok")]), \
                mock.patch.object(push_kit, "build_and_check", return_value=([push_kit.Check("ok")], {})):
            code = push_kit.main(["--dry-run"], runner)
        self.assertEqual(code, 0)
        self.assertEqual(runner.calls, [])


class PublishTests(unittest.TestCase):
    def test_public_then_internal_with_the_public_hash_in_the_internal_message(self):
        kit = plant(self, {"a.txt": "kit"})
        repo = plant(self, {".git/HEAD": "ref"})
        built = plant(self, {"README.md": "built"})
        runner = FakeRunner()
        done = push_kit.publish(kit, repo, built, "the change", True, True, runner)
        self.assertEqual(len(done), 2)
        commits = [call[0] for call in runner.calls if call[0][1] == "commit"]
        self.assertEqual(commits[0][-1], "the change")
        self.assertIn("Public kit commit: abc123", commits[1][-1])
        self.assertEqual(runner.verbs().count("push"), 2)
        self.assertTrue((repo / "README.md").is_file())  # the built tree was copied in

    def test_public_only_never_touches_the_internal_repo(self):
        kit = plant(self, {"a.txt": "kit"})
        runner = FakeRunner()
        push_kit.publish(kit, Path("/nonexistent-internal-repo"), None, "m", True, False, runner)
        self.assertEqual(runner.verbs().count("push"), 1)
        self.assertTrue(all(call[1] != "/nonexistent-internal-repo" for call in runner.calls))

    def test_a_branch_other_than_main_stops_before_the_push(self):
        kit = plant(self, {"a.txt": "kit"})
        runner = FakeRunner(branch="topic")
        with self.assertRaises(push_kit.PushError):
            push_kit.publish(kit, kit, None, "m", True, False, runner)
        self.assertNotIn("push", runner.verbs())
        self.assertNotIn("commit", runner.verbs())

    def test_an_internal_repo_that_is_not_created_yet_is_reported(self):
        kit = plant(self, {"a.txt": "kit"})
        empty = plant(self, {"x.txt": "no git here"})
        runner = FakeRunner()
        with self.assertRaises(push_kit.PushError):
            push_kit.publish(kit, empty, plant(self, {"README.md": "b"}), "m", False, True, runner)
        self.assertNotIn("push", runner.verbs())


class FirstCommitTests(unittest.TestCase):
    """Real git, a local bare folder as the remote: the first commit in a repo with no commits yet."""

    def git(self, cwd, *args):
        done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_the_first_commit_in_a_new_repo_is_made_and_pushed(self):
        remote = plant(self, {})
        self.git(remote, "init", "--bare", "-b", "main")
        repo = plant(self, {"README.md": "first"})
        self.git(repo, "init", "-b", "main")
        self.git(repo, "remote", "add", "origin", str(remote))
        self.git(repo, "config", "user.email", "test@example.com")
        self.git(repo, "config", "user.name", "Test")
        commit = push_kit.commit_and_push(push_kit.run_command, repo, "first publish")
        self.assertEqual(commit, self.git(remote, "rev-parse", "main"))
        self.assertEqual(self.git(remote, "log", "-1", "--format=%s", "main"), "first publish")

    def test_a_new_repo_on_another_branch_is_refused_before_a_commit(self):
        repo = plant(self, {"README.md": "first"})
        self.git(repo, "init", "-b", "topic")
        with self.assertRaises(push_kit.PushError):
            push_kit.commit_and_push(push_kit.run_command, repo, "m")
        self.assertEqual(subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True).returncode != 0, True)


class SyncTests(unittest.TestCase):
    def test_new_changed_and_stale_files_are_found_and_the_company_layer_is_kept(self):
        built = plant(self, {"a.md": "new text", "b.md": "b", "company/TOOLS.md": "t"})
        working = plant(self, {"a.md": "old text", "c.md": "stale", "company/export.json": "{}", "company-staging/n.md": "n", "company/TOOLS.md": "t"})
        summary = push_kit.diff_summary(built, working)
        self.assertEqual(summary["new"], ["b.md"])
        self.assertEqual(summary["changed"], ["a.md"])
        self.assertEqual(summary["removed"], ["c.md"])
        self.assertEqual(summary["unchanged"], 1)
        push_kit.sync_tree(built, working)
        self.assertEqual((working / "a.md").read_text(encoding="utf-8"), "new text")
        self.assertFalse((working / "c.md").exists())
        self.assertTrue((working / "company" / "export.json").is_file())
        self.assertTrue((working / "company-staging" / "n.md").is_file())


class TestRunTests(unittest.TestCase):
    def test_a_passing_test_passes_and_a_failing_test_fails(self):
        good = plant(self, {"tests/test_ok.py": "import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue(True)\n"})
        problems, _ = push_kit.run_unittest(good)
        self.assertEqual(problems, [])
        bad = plant(self, {"tests/test_no.py": "import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.fail('planted')\n"})
        problems, _ = push_kit.run_unittest(bad)
        self.assertTrue(any(line.startswith("FAIL:") for line in problems), problems)
        self.assertEqual(problems[0], "1 failing in test_no")

    def test_a_test_that_imports_a_missing_file_fails(self):
        tree = plant(self, {"tests/test_gone.py": "import removed_helper_module\n"})
        problems, _ = push_kit.run_unittest(tree)
        self.assertEqual(problems[0], "1 failing in test_gone")

    def test_the_scratch_build_becomes_a_git_folder_without_a_commit(self):
        tree = plant(self, {"a.txt": "x"})
        if not push_kit.init_scratch_git(tree):
            self.skipTest("git is not available")
        self.assertTrue((tree / ".git").exists())
        self.assertEqual(push_kit.diff_summary(tree, plant(self, {"a.txt": "x"}))["unchanged"], 1)  # .git is never compared

    def test_the_short_list_with_none_of_its_files_present_is_not_a_pass(self):
        tree = plant(self, {"tests/test_other.py": "import unittest\n"})
        problems, note = push_kit.run_test_suite(tree, True)
        self.assertTrue(problems)
        self.assertIn("SKIPPED", note)


class PlaceholderTests(unittest.TestCase):
    def test_a_placeholder_is_found_and_is_a_warning_only_in_a_dry_run(self):
        tree = plant(self, {"README.md": "Send feedback: [NEEDS INPUT: where]\n", "GETTING-STARTED.md": "clean\n"})
        hits = push_kit.find_placeholders(tree)
        self.assertEqual(len(hits), 1)
        self.assertTrue(hits[0].startswith("README.md:1"))
        self.assertTrue(push_kit.Check("p", hits, warning=True).ok)
        self.assertFalse(push_kit.Check("p", hits, warning=False).ok)

    def test_a_clean_tree_has_none(self):
        self.assertEqual(push_kit.find_placeholders(plant(self, {"README.md": "ok\n", "GETTING-STARTED.md": "ok\n"})), [])


class LinkTests(unittest.TestCase):
    DOCS = ("README.md", "GETTING-STARTED.md")

    def test_good_links_and_anchors_pass(self):
        tree = plant(self, {
            "README.md": "See [start](GETTING-STARTED.md#set-it-up) and [top](#readme).\n# Readme\n",
            "GETTING-STARTED.md": "# Start\n## Set it up\n",
        })
        self.assertEqual(push_kit.check_links(tree, self.DOCS), [])

    def test_a_missing_file_a_missing_heading_and_a_missing_doc_fail(self):
        tree = plant(self, {
            "README.md": "[a](MISSING.md) and [b](GETTING-STARTED.md#nope)\n",
            "GETTING-STARTED.md": "# Start\n",
        })
        problems = push_kit.check_links(tree, self.DOCS + ("BENEFITS.md",))
        self.assertEqual(len(problems), 3, problems)

    def test_a_link_inside_a_code_block_is_not_checked(self):
        tree = plant(self, {"README.md": "```\n[a](MISSING.md)\n```\n", "GETTING-STARTED.md": "ok\n"})
        self.assertEqual(push_kit.check_links(tree, self.DOCS), [])

    def test_repeated_headings_get_numbered_anchors(self):
        tree = plant(self, {"README.md": "[x](#same-1)\n# Same\n# Same\n", "GETTING-STARTED.md": "ok\n"})
        self.assertEqual(push_kit.check_links(tree, self.DOCS), [])


class RulesIndexTests(unittest.TestCase):
    def build(self):
        import csv
        import check_rules_index
        files = {"scripts/check_rules_index.py": KIT / "scripts" / "check_rules_index.py",
                 "reference/context/rules-index.csv": KIT / "reference" / "context" / "rules-index.csv"}
        wanted = {rel for rel, _ in check_rules_index.DEFAULT_RULES.values()}
        with (KIT / "reference" / "context" / "rules-index.csv").open(newline="", encoding="utf-8") as handle:
            wanted |= {row["file"].strip() for row in csv.DictReader(handle)}
        for rel in wanted:
            for candidate in (rel, rel.replace(".md", ".example.md"), rel.replace(".json", ".example.json")):
                if (KIT / candidate).is_file():
                    files[candidate] = KIT / candidate
        return plant(self, {rel: path.read_text(encoding="utf-8") for rel, path in files.items()})

    def test_the_kit_index_passes_and_a_missing_row_fails(self):
        tree = self.build()
        self.assertEqual(push_kit.check_rules_index(tree), [])
        index = tree / "reference" / "context" / "rules-index.csv"
        rows = [row for row in index.read_text(encoding="utf-8").splitlines() if not row.startswith("Write gate,")]
        index.write_text("\n".join(rows) + "\n", encoding="utf-8")
        self.assertTrue(push_kit.check_rules_index(tree))

    def test_a_tree_without_the_script_is_skipped(self):
        self.assertEqual(push_kit.check_rules_index(plant(self, {"README.md": "x"})), [])


class StripTests(unittest.TestCase):
    def test_a_strip_path_missing_from_the_kit_fails(self):
        kit = plant(self, {"present.md": "x"})
        manifest = {"strip": ["present.md", "scripts/renamed_away.py"]}
        problems = push_kit.check_strip_in_kit(kit, manifest)
        self.assertEqual(len(problems), 1)
        self.assertIn("renamed_away", problems[0])

    def test_a_stripped_path_that_survives_in_the_tree_fails(self):
        manifest = {"strip": ["a.md"], "strip_optional": ["skills/opt"], "strip_repo_root": ["docs"]}
        self.assertEqual(push_kit.check_strip_gone(plant(self, {"keep.md": "x"}), manifest), [])
        tree = plant(self, {"a.md": "x", "skills/opt/SKILL.md": "x", "docs/index.html": "x"})
        self.assertEqual(len(push_kit.check_strip_gone(tree, manifest)), 3)

    def test_a_test_that_names_a_removed_script_fails(self):
        manifest = {"strip": ["scripts/retired_helper.py", "docs/other.md"]}
        tree = plant(self, {"tests/test_a.py": "import retired_helper\n", "tests/test_b.py": "import os\n"})
        problems = push_kit.check_tests_use_no_removed_file(tree, manifest)
        self.assertEqual(len(problems), 1)
        self.assertIn("test_a.py", problems[0])
        self.assertEqual(push_kit.check_tests_use_no_removed_file(plant(self, {"tests/test_b.py": "import os\n"}), manifest), [])


@unittest.skipUnless(HAVE_COMPANY, "the company layer is not at ~/productivity-suite/company")
class ManifestCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.am, cls.rw = push_kit.load_company(COMPANY)
        cls.manifest = cls.am.load(COMPANY / "export-manifest.json")

    def test_the_real_manifest_is_valid_and_a_broken_one_is_not(self):
        self.assertEqual(push_kit.check_manifest_valid(self.am, self.manifest, COMPANY), [])
        broken = dict(self.manifest)
        del broken["strip"]
        self.assertTrue(push_kit.check_manifest_valid(self.am, broken, COMPANY))

    def test_a_removed_workflow_name_fails_and_a_clean_tree_passes(self):
        clean = plant(self, {"README.md": "A plain readme.\n"})
        self.assertEqual(push_kit.check_removed_references(clean, self.am, self.rw, self.manifest), [])
        planted = plant(self, {"README.md": f"Run the {REMOVED_NAME} workflow.\n"})
        self.assertTrue(push_kit.check_removed_references(planted, self.am, self.rw, self.manifest))

    def test_a_chat_tool_reference_fails_and_a_companion_prompt_passes(self):
        planted = plant(self, {"a.md": f"Install the {CHAT} MCP server.\n"})
        self.assertTrue(push_kit.check_no_chat_tooling(planted, self.am, self.manifest))
        companion = plant(self, {"a.md": f"Examples: {CHAT}bot for chat threads, Rovo for the wiki tool.\n"})
        self.assertEqual(push_kit.check_no_chat_tooling(companion, self.am, self.manifest), [])

    def test_the_old_editor_scan_allows_listed_files_and_flags_the_rest(self):
        manifest = dict(self.manifest)
        manifest["cursor_residue_scan"] = dict(self.manifest["cursor_residue_scan"], allow_files=["a.md"], allow_globs=[])
        folder = "." + OLD_EDITOR.lower()
        clean = plant(self, {"a.md": f"reads {folder}/rules\n", "README.md": "plain\n"})
        self.assertEqual(push_kit.check_no_old_editor(clean, self.am, manifest), [])
        new_reader = plant(self, {"a.md": f"reads {folder}/rules\n", "scripts/new_reader.py": f"path = '{folder}/x'\n"})
        self.assertTrue(any("new_reader.py" in item for item in push_kit.check_no_old_editor(new_reader, self.am, manifest)))

    def test_the_editor_name_in_a_front_door_doc_fails(self):
        manifest = dict(self.manifest)
        manifest["cursor_residue_scan"] = dict(self.manifest["cursor_residue_scan"], allow_files=[], allow_globs=[])
        tree = plant(self, {"README.md": f"Open it in {OLD_EDITOR}.\n"})
        self.assertTrue(any("README.md:1" in item for item in push_kit.check_no_old_editor(tree, self.am, manifest)))

    def test_company_terms_and_stale_entries(self):
        kit = plant(self, {"terms.txt": "Zorblax\nGlimmer\n"})
        manifest = {"internal_allowed_terms": ["Glimmer"], "internal_allowed_terms_examples_only": [],
                    "company_allowed_terms": ["Zorblax", "Gone"], "must_not_contain": {"private_terms_file": "terms.txt"}}
        work = plant(self, {"x": ""})
        strict, company, stale = push_kit.private_term_files(kit, self.am, manifest, work)
        self.assertIn("Zorblax", strict.read_text(encoding="utf-8"))
        self.assertNotIn("Glimmer", strict.read_text(encoding="utf-8"))
        self.assertNotIn("Zorblax", company.read_text(encoding="utf-8"))
        self.assertEqual(stale, ["Gone"])

    def test_a_missing_terms_file_stops_the_run(self):
        kit = plant(self, {"other.txt": "x"})
        manifest = {"internal_allowed_terms": [], "internal_allowed_terms_examples_only": [],
                    "must_not_contain": {"private_terms_file": "terms.txt"}}
        with self.assertRaises(push_kit.PushError):
            push_kit.private_term_files(kit, self.am, manifest, kit)


class PersonalDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ckg = push_kit.load_generic_check(KIT)

    def terms(self, *lines):
        path = plant(self, {"terms.txt": "\n".join(lines) + "\n"}) / "terms.txt"
        return self.ckg.load_terms(path)

    def scan(self, files, strict, company=None, exempt=("company/tests/",)):
        return push_kit.check_personal_data(plant(self, files), self.ckg, strict, company if company is not None else strict, list(exempt))

    def test_a_clean_tree_passes(self):
        self.assertEqual(self.scan({"docs/a.md": "Nothing private here.\n"}, self.terms("Zorblax")), [])

    def test_a_private_term_fails_anywhere_outside_the_exempt_paths(self):
        terms = self.terms("Zorblax")
        self.assertEqual(len(self.scan({"docs/a.md": "Ask Zorblax.\n"}, terms)), 1)
        self.assertEqual(self.scan({"company/tests/t.py": "Zorblax\n"}, terms), [])

    def test_a_local_path_and_a_personal_email_fail(self):
        terms = self.terms("Zorblax")
        self.assertTrue(self.scan({"scripts/x.py": f"root = '{HOME_PATH}'\n"}, terms))
        self.assertTrue(self.scan({"docs/a.md": f"Write to {PERSON_EMAIL}.\n"}, terms))

    def test_a_git_remote_address_is_not_a_personal_email(self):
        remote = "git" + "@github.com:some-org/some-repo"
        self.assertEqual(self.scan({"docs/a.md": f"clone {remote}\n"}, self.terms("Zorblax")), [])

    def test_company_docs_may_name_internal_hosts_and_company_terms_but_other_docs_may_not(self):
        strict, company = self.terms("Zorblax"), self.terms("Glimmer")
        text = f"See {INTERNAL_HOST} and Zorblax.\n"
        self.assertEqual(self.scan({"company/TOOLS.md": text}, strict, company), [])
        self.assertTrue(self.scan({"docs/a.md": text}, strict, company))

    def test_a_person_in_a_company_doc_still_fails(self):
        strict = company = self.terms("Zorblax")
        self.assertTrue(self.scan({"company/TOOLS.md": "Ask Zorblax.\n"}, strict, company))


@unittest.skipUnless((KIT / ".claude" / "kit-private-terms.txt").is_file() and HAVE_COMPANY,
                     "needs the public kit's private terms file and the company layer")
class RealTreesTests(unittest.TestCase):
    def test_a_clean_build_of_the_real_kit_passes_every_check(self):
        checks, facts = push_kit.build_and_check(KIT, COMPANY, push_kit.DEFAULT_INTERNAL_REPO, skip_full_suite=True, dry_run=True)
        failed = [(check.name, check.problems[:3]) for check in checks if not check.ok]
        self.assertEqual(failed, [])
        self.assertGreater(facts["files"], 0)
        self.assertTrue(facts["removed"])


if __name__ == "__main__":
    unittest.main()
