"""kit_change_impact.py compares complaint rates before and after each ledger change, and says when it cannot."""
import csv
import datetime as dt
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))
import kit_change_impact as kci  # noqa: E402

TODAY = dt.date(2026, 12, 9)
COMPLAINT = "that's wrong, you said it was fixed"
PLAIN = "please carry on with the next section"


def chat(day: str, turns: int, complaints: int):
    started = dt.datetime.fromisoformat(day + "T10:00:00")
    return {"ide": "claude", "id": f"{day}-{turns}-{complaints}", "started": started,
            "turns": [COMPLAINT] * complaints + [PLAIN] * (turns - complaints)}


def change(change_id: str, day: str, signal: str = "complaints"):
    return {"date": dt.date.fromisoformat(day), "id": change_id, "summary": f"change {change_id}", "class": "x",
            "signal": signal, "baseline": "", "commit": ""}


def verdicts(ledger, chats):
    return {item["change"]["id"]: item["verdict"] for item in (kci.judge(row, ledger, chats, TODAY) for row in ledger)}


class Verdicts(unittest.TestCase):
    def test_two_changes_one_overlapping(self):
        # KC-001 sits alone in August: 20 complaints per 100 turns before, 5 after.
        chats = [chat("2026-07-20", 100, 20), chat("2026-08-10", 100, 5)]
        # KC-002 (Oct 1) and KC-003 (Oct 10) land within 21 days of each other.
        chats += [chat("2026-09-20", 100, 10), chat("2026-10-05", 100, 4), chat("2026-10-15", 100, 4)]
        ledger = [change("KC-001", "2026-08-01"), change("KC-002", "2026-10-01"), change("KC-003", "2026-10-10")]
        found = verdicts(ledger, chats)
        self.assertEqual(found["KC-001"], "IMPROVED")
        self.assertEqual(found["KC-002"], "OVERLAPPED")
        self.assertEqual(found["KC-003"], "OVERLAPPED")
        overlap = kci.judge(ledger[1], ledger, chats, TODAY)
        self.assertEqual(overlap["overlaps"], ["KC-003"])

    def test_worse_no_change_and_too_few_turns(self):
        chats = [chat("2026-09-20", 100, 5), chat("2026-10-05", 100, 20)]
        self.assertEqual(verdicts([change("KC-001", "2026-10-01")], chats)["KC-001"], "WORSE")
        chats = [chat("2026-09-20", 100, 10), chat("2026-10-05", 100, 11)]
        self.assertEqual(verdicts([change("KC-001", "2026-10-01")], chats)["KC-001"], "NO CHANGE")
        chats = [chat("2026-09-20", 100, 10), chat("2026-10-05", 20, 1)]
        self.assertEqual(verdicts([change("KC-001", "2026-10-01")], chats)["KC-001"], "TOO FEW TURNS")
        self.assertEqual(verdicts([change("KC-001", "2026-10-01")], [])["KC-001"], "TOO FEW TURNS")

    def test_a_class_signal_scores_only_that_class(self):
        chats = [chat("2026-09-20", 100, 20), chat("2026-10-05", 100, 20)]
        # every complaint line is an unverified-done turn, so a different class sees none of them
        same = verdicts([change("KC-001", "2026-10-01", "complaints:unverified-done")], chats)["KC-001"]
        other = verdicts([change("KC-001", "2026-10-01", "complaints:context-drop")], chats)["KC-001"]
        self.assertEqual(same, "NO CHANGE")
        self.assertEqual(other, "NO CHANGE")
        stats = kci.window(chats, dt.date(2026, 9, 1), dt.date(2026, 10, 1), "unverified-done")
        self.assertEqual(stats["count"], 20)
        self.assertEqual(kci.window(chats, dt.date(2026, 9, 1), dt.date(2026, 10, 1), "context-drop")["count"], 0)

    def test_signals_that_are_not_complaints_are_recorded_not_scored(self):
        ledger = [change("KC-001", "2026-10-01", "judgment only"), change("KC-002", "2026-10-02", "tokens per turn"),
                  change("KC-003", "2026-10-03", "complaints:not-a-class")]
        found = verdicts(ledger, [])
        self.assertEqual(found, {"KC-001": "JUDGMENT ONLY", "KC-002": "NOT SCORED HERE", "KC-003": "NOT SCORED HERE"})

    def test_an_open_after_window_is_labelled(self):
        chats = [chat("2026-11-20", 100, 20), chat("2026-12-02", 100, 5)]
        ledger = [change("KC-001", "2026-12-01")]
        text = kci.render([kci.judge(row, ledger, chats, TODAY) for row in ledger], TODAY)
        self.assertIn("IMPROVED (after window open: 9 of 21 days)", text)
        self.assertIn("does not show the change caused it", text)


class Ledger(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def rows(self):
        with open(self.root / "state" / "kit-changes.csv", newline="", encoding="utf-8") as handle:
            return list(csv.DictReader(handle))

    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(KIT / "scripts" / "kit_change_impact.py"), "--root", str(self.root),
                               "--home", str(self.root / "home"), "--today", TODAY.isoformat(), *args],
                              capture_output=True, text=True)

    def test_add_creates_the_ledger_and_numbers_rows(self):
        first = self.run_cli("add", "--summary", "Closeout marks secondhand risks", "--class", "invented a fact",
                             "--signal", "complaints:unverified-done", "--baseline", "19.1 per 100")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_cli("add", "--summary", "Wording only", "--class", "tone", "--signal", "none that fits")
        self.assertEqual(second.returncode, 0)
        rows = self.rows()
        self.assertEqual([row["id"] for row in rows], ["KC-001", "KC-002"])
        self.assertEqual(list(rows[0]), kci.COLUMNS)
        self.assertEqual(rows[0]["baseline_value"], "19.1 per 100")
        missing = self.run_cli("add", "--summary", "No class or signal")
        self.assertEqual(missing.returncode, 2)

    def test_add_numbers_across_a_live_ledger_and_the_kit_ledger_its_scripts_point_into(self):
        kit = self.root / "kit"
        (kit / "scripts").mkdir(parents=True)
        (kit / "state").mkdir()
        (kit / "state" / "kit-changes.csv").write_text(
            ",".join(kci.COLUMNS) + "\n2026-12-09,KC-007,Kit-side change,a class,judgment only,,\n", encoding="utf-8")
        live = self.root / "live"
        live.mkdir()
        (live / "scripts").symlink_to(kit / "scripts", target_is_directory=True)
        self.assertEqual(kci.add_row(live, "Live-side change", "a class", "judgment only", "", ""), "KC-008")
        self.assertEqual(kci.add_row(live, "Another", "a class", "judgment only", "", ""), "KC-009")
        plain = self.root / "plain"
        plain.mkdir()
        self.assertEqual(kci.add_row(plain, "Unlinked workspace", "a class", "judgment only", "", ""), "KC-001")

    def test_judgment_only_is_normalised(self):
        self.run_cli("add", "--summary", "s", "--class", "c", "--signal", "Judgment: no signal fits")
        rows = self.rows()
        self.assertEqual(rows[0]["signal"], "judgment only")

    def test_report_writes_a_readout_and_reads_an_older_ledger(self):
        path = self.root / "state" / "kit-changes.csv"
        path.parent.mkdir(parents=True)
        path.write_text("date,change,category,commit\n2026-10-01,Older format row,workflow,abc\n", encoding="utf-8")
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("wrote outputs/monthly/2026-12-09-kit-change-impact.md", result.stdout)
        text = (self.root / "outputs" / "monthly" / "2026-12-09-kit-change-impact.md").read_text(encoding="utf-8")
        self.assertIn("Older format row", text)
        self.assertIn("judgment only", text)

    def test_empty_ledger_says_so(self):
        text = self.run_cli("--dry-run").stdout
        self.assertIn("No changes recorded yet", text)


if __name__ == "__main__":
    unittest.main()
