"""share_guard.py: a readout carries hashes of its sources, and a failed readiness check puts a banner first."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "scripts" / "share_guard.py"
sys.path.insert(0, str(KIT / "scripts"))
import share_guard  # noqa: E402


class ShareGuard(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "state").mkdir()
        self.result = self.root / "state" / "result.csv"
        self.result.write_text("metric,value\norders,1200\n", encoding="utf-8")
        self.other = self.root / "state" / "other.csv"
        self.other.write_text("metric,value\nrefunds,45\n", encoding="utf-8")
        self.readout = self.root / "readout.md"
        self.readout.write_text("# Readout\n\nOrders were 1,200.\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def run_guard(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, cwd=str(self.root))

    def test_receipts_list_hashes_that_match_the_files(self):
        done = self.run_guard("receipts", "readout.md", "--source", "state/result.csv", "--source", "state/other.csv")
        self.assertEqual(done.returncode, 0, done.stderr)
        text = self.readout.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("<!-- source-receipts\n"))
        for path in (self.result, self.other):
            self.assertIn(f"state/{path.name}  sha256:{share_guard.short_hash(path)}", text)
        self.assertEqual(self.run_guard("verify", "readout.md").returncode, 0)
        self.assertIn("# Readout", text)

    def test_a_changed_or_missing_source_fails_verify(self):
        self.run_guard("receipts", "readout.md", "--source", "state/result.csv", "--source", "state/other.csv")
        self.result.write_text("metric,value\norders,1300\n", encoding="utf-8")
        self.other.unlink()
        failed = self.run_guard("verify", "readout.md")
        self.assertEqual(failed.returncode, 1)
        self.assertIn("state/result.csv: changed since the readout was written", failed.stdout)
        self.assertIn("state/other.csv: missing", failed.stdout)
        self.assertEqual(self.run_guard("verify", "plain.md").returncode, 2)

    def test_sources_come_from_the_ledger_and_a_second_run_replaces_the_block(self):
        ledger = self.root / "ledger.md"
        ledger.write_text("# Ledger\n\n## Gate sources\n\n- state/result.csv\n- state/other.csv\n", encoding="utf-8")
        self.run_guard("receipts", "readout.md", "--ledger", "ledger.md")
        self.run_guard("receipts", "readout.md", "--ledger", "ledger.md")
        text = self.readout.read_text(encoding="utf-8")
        self.assertEqual(text.count("source-receipts"), 1)
        self.assertEqual(text.count("sha256:"), 2)

    def test_a_missing_source_is_an_error(self):
        result = self.run_guard("receipts", "readout.md", "--source", "state/none.csv")
        self.assertEqual(result.returncode, 2)

    def test_the_banner_is_the_first_line_of_a_plain_file(self):
        self.assertEqual(self.run_guard("check", "readout.md").returncode, 0)
        self.run_guard("mark-not-ready", "readout.md", "--reason", "3 numbers not traced to the ledger")
        first = self.readout.read_text(encoding="utf-8").splitlines()[0]
        self.assertEqual(first, "> **NOT READY TO SHARE:** 3 numbers not traced to the ledger. Remove this line only after the check passes.")
        self.assertEqual(self.run_guard("check", "readout.md").returncode, 1)
        self.run_guard("mark-not-ready", "readout.md", "--reason", "second reason")
        self.assertEqual(self.readout.read_text(encoding="utf-8").count("NOT READY TO SHARE"), 1)
        self.run_guard("clear-not-ready", "readout.md")
        self.assertEqual(self.readout.read_text(encoding="utf-8"), "# Readout\n\nOrders were 1,200.\n")

    def test_front_matter_stays_first_and_the_banner_follows_it(self):
        self.readout.write_text("---\naudience: internal\n---\n# Readout\n", encoding="utf-8")
        self.run_guard("mark-not-ready", "readout.md", "--reason", "readiness reviewer failed")
        lines = self.readout.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines[0], "---")
        self.assertTrue(lines[3].startswith("> **NOT READY TO SHARE:**"))
        self.run_guard("receipts", "readout.md", "--source", "state/result.csv")
        lines = self.readout.read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines[3].startswith("> **NOT READY"), "receipts go after the banner")
        self.assertEqual(self.run_guard("verify", "readout.md").returncode, 0)
        self.run_guard("clear-not-ready", "readout.md")
        self.assertEqual(self.readout.read_text(encoding="utf-8").splitlines()[0], "---")
        self.assertNotIn("NOT READY", self.readout.read_text(encoding="utf-8"))

    def test_html_banner_is_the_first_element_of_the_body(self):
        page = self.root / "readout.html"
        page.write_text("<!doctype html>\n<html><head><title>x</title></head>\n<body>\n<h1>Readout</h1></body></html>\n", encoding="utf-8")
        self.run_guard("mark-not-ready", "readout.html", "--reason", "numbers <not> traced")
        text = page.read_text(encoding="utf-8")
        self.assertIn('<body>\n<div class="not-ready-banner"', text)
        self.assertIn("numbers &lt;not> traced", text)
        self.run_guard("clear-not-ready", "readout.html")
        self.assertNotIn("NOT READY", page.read_text(encoding="utf-8"))

    def test_a_failed_number_gate_marks_the_file_and_the_banner_adds_no_numbers(self):
        ledger = self.root / "ledger.md"
        ledger.write_text("# Ledger\n\n## Gate sources\n\n- state/result.csv\n", encoding="utf-8")
        self.readout.write_text("# Readout\n\nOrders were 1,200 and refunds were 7,770.\n", encoding="utf-8")
        gate = [sys.executable, str(KIT / "scripts" / "check_number_consistency.py"), "--ledger", "ledger.md"]
        failed = subprocess.run([*gate, "--mark-not-ready", "readout.md"], capture_output=True, text=True, cwd=str(self.root))
        self.assertEqual(failed.returncode, 1, failed.stdout)
        first = self.readout.read_text(encoding="utf-8").splitlines()[0]
        self.assertIn("NOT READY TO SHARE", first)
        self.assertIn("1 number(s) not traced", first)
        again = subprocess.run([*gate, "readout.md"], capture_output=True, text=True, cwd=str(self.root))
        self.assertEqual(again.stdout.count("[MISSING]"), 1, again.stdout)  # the banner's own digit is not scanned
        self.run_guard("receipts", "readout.md", "--source", "state/result.csv")
        with_receipts = subprocess.run([*gate, "readout.md"], capture_output=True, text=True, cwd=str(self.root))
        self.assertEqual(with_receipts.stdout.count("[MISSING]"), 1, with_receipts.stdout)

    def test_publish_refuses_a_marked_draft(self):
        sys.path.insert(0, str(KIT / "scripts"))
        import publish
        self.readout.write_text("---\naudience: external\nformats: [md]\n---\nOrders were 1,200.\n", encoding="utf-8")
        self.run_guard("mark-not-ready", "readout.md", "--reason", "number gate failed")
        with self.assertRaises(publish.PublishError) as caught:
            publish.publish_file(self.readout, self.root)
        self.assertIn("not ready to share", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
