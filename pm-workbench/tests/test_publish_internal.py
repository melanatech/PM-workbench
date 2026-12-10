"""publish_internal.py gates a page and records its link. It never publishes and never runs from the scheduler."""
import csv
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "scripts" / "publish_internal.py"

PAGE = """<html><head><style>.card { color: red; }</style></head>
<body><div class="wrap"><section class="card"><h2>Team update</h2><p>Work moved forward.</p></section></div></body></html>"""
PAGE_MORE = PAGE.replace("</div></body>", '<section class="card"><h2>Next</h2></section></div></body>')
PAGE_REDESIGNED = """<html><head><style>.tile { color: blue; }</style></head>
<body><main><article class="tile"><h2>Team update</h2></article></main></body></html>"""
PAGE_NUMBERS = PAGE.replace("Work moved forward.", "Orders reached 1,200 this month.")


class PublishInternal(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / "pages").mkdir()
        self.page = self.root / "pages" / "hub.html"
        self.page.write_text(PAGE, encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def run_script(self, *args, env_extra=None):
        env = {key: value for key, value in os.environ.items() if key != "PM_SCHEDULED_TASK"}
        env.update(env_extra or {})
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, env=env,
                              cwd=str(self.root))

    def check(self, *extra, page=None):
        return self.run_script("check", str(page or self.page), "--root", str(self.root), *extra)

    def links_rows(self):
        with (self.root / "reference" / "links.csv").open(newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    def test_clean_new_page_passes(self):
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("SKIP number consistency", done.stdout)
        self.assertIn("SKIP design preserved", done.stdout)
        self.assertIn("PASS external readiness", done.stdout)
        self.assertIn("READY", done.stdout)

    def test_added_content_passes_the_design_gate_against_the_live_copy(self):
        previous = self.root / "pages" / "live.html"
        previous.write_text(PAGE, encoding="utf-8")
        self.page.write_text(PAGE_MORE, encoding="utf-8")
        done = self.check("--previous", str(previous))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PASS design preserved", done.stdout)

    def test_redesign_fails_the_design_gate(self):
        previous = self.root / "pages" / "live.html"
        previous.write_text(PAGE, encoding="utf-8")
        self.page.write_text(PAGE_REDESIGNED, encoding="utf-8")
        done = self.check("--previous", str(previous))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("FAIL design preserved", done.stdout)
        self.assertIn("NOT READY", done.stdout)

    def test_figures_without_a_ledger_fail(self):
        self.page.write_text(PAGE_NUMBERS, encoding="utf-8")
        done = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL number consistency", done.stdout)

    def test_figures_traced_to_a_ledger_pass(self):
        self.page.write_text(PAGE_NUMBERS, encoding="utf-8")
        ledger = self.root / "pages" / "hub-number-ledger.md"
        ledger.write_text("# Ledger\n\nOrders: 1,200 (saved result state/orders.csv)\n", encoding="utf-8")
        done = self.check()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("PASS number consistency", done.stdout)

    def test_figure_missing_from_the_ledger_fails(self):
        self.page.write_text(PAGE_NUMBERS, encoding="utf-8")
        ledger = self.root / "pages" / "hub-number-ledger.md"
        ledger.write_text("# Ledger\n\nOrders: 987 (saved result state/orders.csv)\n", encoding="utf-8")
        self.assertEqual(self.check().returncode, 1)

    def test_workspace_labels_fail_external_readiness(self):
        self.page.write_text(PAGE.replace("Work moved forward.", "See INIT-012 for scope."), encoding="utf-8")
        done = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL external readiness", done.stdout)

    def test_voice_findings_fail_on_a_human_facing_output(self):
        (self.root / "outputs").mkdir()
        page = self.root / "outputs" / "hub.html"
        page.write_text(PAGE.replace("Work moved forward.", "A seamless rollout."), encoding="utf-8")
        done = self.check(page=page)
        self.assertEqual(done.returncode, 1)
        self.assertIn("FAIL voice", done.stdout)

    def test_check_refuses_a_file_that_is_not_html(self):
        text = self.root / "pages" / "note.md"
        text.write_text("hello", encoding="utf-8")
        self.assertEqual(self.check(page=text).returncode, 2)

    def test_record_adds_one_row_and_a_note_next_to_the_source(self):
        url = "https://hub.example.com/p/team/hub.html"
        done = self.run_script("record", url, str(self.page), "--root", str(self.root), "--section", "team")
        self.assertEqual(done.returncode, 0, done.stderr)
        rows = self.links_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["link_id"], "L001")
        self.assertEqual(rows[0]["url"], url)
        self.assertEqual(rows[0]["name"], "hub")
        self.assertEqual(rows[0]["source_system"], "builders-hub")
        self.assertIn("pages/hub.html", rows[0]["notes"])
        self.assertTrue(re.match(r"\d{4}-\d{2}-\d{2}", rows[0]["last_verified"]))
        header = (self.root / "reference" / "links.csv").read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(header, "link_id,name,category,url,source_system,what_it_is,last_verified,notes")
        note = (self.root / "pages" / "hub.hub-link.txt").read_text(encoding="utf-8")
        self.assertIn(url, note)

    def test_record_numbers_the_next_row_and_updates_a_repeated_url(self):
        first = "https://hub.example.com/p/team/hub.html"
        second = "https://hub.example.com/p/team/other.html"
        self.run_script("record", first, str(self.page), "--root", str(self.root))
        self.run_script("record", second, str(self.page), "--root", str(self.root), "--name", "Other page")
        self.assertEqual([row["link_id"] for row in self.links_rows()], ["L001", "L002"])
        again = self.run_script("record", first, str(self.page), "--root", str(self.root))
        self.assertEqual(again.returncode, 0)
        self.assertEqual(len(self.links_rows()), 2)
        self.assertIn("updated L001", again.stdout)

    def test_record_rejects_something_that_is_not_a_url(self):
        done = self.run_script("record", "hub.html", str(self.page), "--root", str(self.root))
        self.assertEqual(done.returncode, 2)
        self.assertFalse((self.root / "reference" / "links.csv").exists())

    def test_scheduled_run_exits_one_and_changes_nothing(self):
        scheduled = {"PM_SCHEDULED_TASK": "weekly-update"}
        done = self.run_script("record", "https://hub.example.com/p/a.html", str(self.page),
                               "--root", str(self.root), env_extra=scheduled)
        self.assertEqual(done.returncode, 1)
        self.assertFalse((self.root / "reference" / "links.csv").exists())
        gated = self.run_script("check", str(self.page), "--root", str(self.root), env_extra=scheduled)
        self.assertEqual(gated.returncode, 1)
        self.assertNotIn("READY", gated.stdout)

    def test_script_has_no_clone_push_or_deploy_watch(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"git push|git clone|local-server|gh run|deploy", text, re.I))


if __name__ == "__main__":
    unittest.main()
