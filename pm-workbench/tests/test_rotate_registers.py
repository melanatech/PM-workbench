"""rotate_registers.py archives old, finished rows, keeps live ones, and moves nothing the second time."""
import csv
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SCRIPT = KIT / "scripts" / "rotate_registers.py"
TODAY = "2026-12-09"  # six months back is 2026-06-09


def write_csv(path: Path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def read_csv(path: Path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.reader(handle))


class RotateRegisters(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        evidence = [[f"EV-{n:03d}", date, "x"] for n, date in
                    enumerate(["2026-01-05", "2026-02-10", "2026-03-01", "2026-06-20", "2026-11-30",
                               "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05"], start=1)]
        evidence.append(["EV-011", "", "a quote, with a comma\nand a second line"])
        write_csv(self.root / "registers" / "evidence.csv", ["evidence_id", "capture_date", "exact_observation"], evidence)
        write_csv(self.root / "registers" / "commitments.csv", ["id", "description", "status", "last_updated"], [
            ["COM-001", "old and done", "done", "2026-01-10"],
            ["COM-002", "old but still open", "open", "2026-01-10"],
            ["COM-003", "recent and done", "done", "2026-12-01"],
            ["COM-004", "recent", "open", "2026-12-01"],
            ["COM-005", "recent", "open", "2026-12-02"],
            ["COM-006", "recent", "open", "2026-12-03"],
            ["COM-007", "recent", "open", "2026-12-04"],
        ])
        write_csv(self.root / "registers" / "decisions.csv", ["id", "date", "decision", "supersedes"], [
            ["DEC-001", "2026-01-02", "old, later replaced", ""],
            ["DEC-002", "2026-01-03", "old and still active", ""],
            ["DEC-003", "2026-11-02", "replaces DEC-001", "DEC-001"],
            ["DEC-004", "2026-11-03", "recent", ""],
            ["DEC-005", "2026-11-04", "recent", ""],
        ])
        write_csv(self.root / "state" / "okr-history.csv", ["metric", "value", "as_of_date", "timeframe", "filters"], [
            ["Orders", "10", "2026-01-31", "month", ""],
            ["Orders", "12", "2026-02-28", "month", ""],
            ["Orders", "14", "2026-03-31", "month", ""],
            ["Refunds", "1", "2026-01-31", "month", ""],
            ["Visits", "5", "2026-12-01", "month", ""],
        ])
        write_csv(self.root / "registers" / "initiatives.csv", ["id", "name", "last_updated"], [["INIT-001", "old", "2026-01-01"]])

    def tearDown(self):
        self._tmp.cleanup()

    def run_script(self, *extra):
        return subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root), "--today", TODAY, *extra],
                              capture_output=True, text=True)

    def test_old_finished_rows_move_and_live_rows_stay(self):
        before_evidence = read_csv(self.root / "registers" / "evidence.csv")
        result = self.run_script("--months", "6")
        self.assertEqual(result.returncode, 0, result.stderr)
        evidence = read_csv(self.root / "registers" / "evidence.csv")
        moved = read_csv(self.root / "archive" / "registers" / "evidence-2026-H1.csv")
        self.assertEqual(moved[0], before_evidence[0])
        self.assertEqual([row[0] for row in moved[1:]], ["EV-001", "EV-002", "EV-003"])
        self.assertEqual(moved[1], before_evidence[1])  # a row is moved exactly as it was
        self.assertEqual(len(evidence) + len(moved) - 1, len(before_evidence))
        self.assertTrue(any(row[0] == "EV-011" for row in evidence), "a row with no date stays")
        self.assertIn("a quote, with a comma\nand a second line", [row[2] for row in evidence])
        commitments = {row[0] for row in read_csv(self.root / "registers" / "commitments.csv")[1:]}
        self.assertNotIn("COM-001", commitments)
        self.assertIn("COM-002", commitments, "an old open commitment stays")
        decisions = {row[0] for row in read_csv(self.root / "registers" / "decisions.csv")[1:]}
        self.assertNotIn("DEC-001", decisions)
        self.assertIn("DEC-002", decisions, "an old decision nothing supersedes stays")
        okr = read_csv(self.root / "state" / "okr-history.csv")[1:]
        self.assertEqual({row[2] for row in okr if row[0] == "Orders"}, {"2026-03-31"}, "the newest value of a metric stays")
        self.assertIn("Refunds", {row[0] for row in okr})
        self.assertEqual(len(read_csv(self.root / "registers" / "initiatives.csv")), 2)
        self.assertTrue(list((self.root / "state" / "register-backups").glob("*/evidence.csv")), "a snapshot was taken first")
        note = (self.root / "state" / "rotation" / f"{TODAY}-rotation.md").read_text(encoding="utf-8")
        self.assertIn("evidence.csv: moved 3", note)
        self.assertIn("wrote state/rotation/", result.stdout)

    def test_second_run_moves_nothing(self):
        self.run_script("--months", "6")
        before = {path: path.read_bytes() for path in self.root.rglob("*.csv") if "backups" not in path.parts}
        again = self.run_script("--months", "6")
        self.assertEqual(again.returncode, 0)
        self.assertIn("Nothing to rotate", again.stdout)
        after = {path: path.read_bytes() for path in self.root.rglob("*.csv") if "backups" not in path.parts}
        self.assertEqual(before, after)

    def test_dry_run_changes_nothing(self):
        before = {path: path.read_bytes() for path in self.root.rglob("*.csv")}
        result = self.run_script("--dry-run")
        self.assertIn("evidence.csv: would move 3 of 3 eligible rows", result.stdout)
        self.assertEqual(before, {path: path.read_bytes() for path in self.root.rglob("*.csv")})
        self.assertFalse((self.root / "archive").exists())

    def test_auto_waits_for_a_threshold(self):
        result = self.run_script("--auto")
        self.assertIn("below the size and age threshold", result.stdout)
        self.assertFalse((self.root / "archive").exists())
        rows = [[f"EV-{n:03d}", "2026-01-15", "x"] for n in range(100, 160)]
        rows += [[f"EV-{n:03d}", "2026-12-01", "x"] for n in range(200, 260)]
        write_csv(self.root / "registers" / "evidence.csv", ["evidence_id", "capture_date", "exact_observation"], rows)
        busy = self.run_script("--auto")
        self.assertIn("evidence.csv: moved 48 of 60 eligible rows", busy.stdout)  # capped at 40% of 120 rows
        self.assertIn("capped at 40%", busy.stdout)

    def test_archive_appends_and_keeps_one_header(self):
        self.run_script()
        write_csv(self.root / "registers" / "evidence.csv", ["evidence_id", "capture_date", "exact_observation"],
                  [["EV-900", "2026-02-01", "late"], ["EV-901", "2026-12-01", "x"], ["EV-902", "2026-12-02", "x"],
                   ["EV-903", "2026-12-03", "x"]])
        self.run_script()
        archive = read_csv(self.root / "archive" / "registers" / "evidence-2026-H1.csv")
        self.assertEqual(sum(1 for row in archive if row[0] == "evidence_id"), 1)
        self.assertEqual([row[0] for row in archive[1:]], ["EV-001", "EV-002", "EV-003", "EV-900"])


class WeeklyJobRotation(unittest.TestCase):
    """The weekly workbench-health job rotates a register past its threshold; a plain report never writes."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "live"
        (self.root / "scripts").mkdir(parents=True)
        for name in ("workbench_health.py", "rotate_registers.py"):
            (self.root / "scripts" / name).write_text((KIT / "scripts" / name).read_text(encoding="utf-8"), encoding="utf-8")
        (self.root / "CLAUDE.md").write_text("# rules\n", encoding="utf-8")
        rows = [[f"EV-{n:03d}", "2020-01-15", "x"] for n in range(1, 31)] + [["EV-900", "2099-01-01", "x"]]
        write_csv(self.root / "registers" / "evidence.csv", ["evidence_id", "capture_date", "exact_observation"], rows)

    def tearDown(self):
        self._tmp.cleanup()

    def health(self, *extra):
        return subprocess.run([sys.executable, str(self.root / "scripts" / "workbench_health.py"), *extra],
                              capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": self._tmp.name})

    def test_report_alone_does_not_rotate(self):
        result = self.health()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("Register rotation", result.stdout)
        self.assertEqual(len(read_csv(self.root / "registers" / "evidence.csv")), 32)

    def test_weekly_flag_rotates_and_writes_a_note(self):
        result = self.health("--rotate-if-needed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("## Register rotation", result.stdout)
        self.assertIn("registers/evidence.csv: moved 12 of 30", result.stdout)
        self.assertRegex(result.stdout, r"wrote state/rotation/\d{4}-\d{2}-\d{2}-rotation\.md")
        self.assertEqual(len(read_csv(self.root / "registers" / "evidence.csv")), 20)
        again = self.health("--rotate-if-needed")
        self.assertIn("Nothing moved", again.stdout)  # 18 eligible rows is under the threshold of 20

    def test_first_weekly_run_of_a_month_writes_the_kit_change_readout_once(self):
        for name in ("kit_change_impact.py", "workbench_complaints.py"):
            (self.root / "scripts" / name).write_text((KIT / "scripts" / name).read_text(encoding="utf-8"), encoding="utf-8")
        (self.root / "state").mkdir(exist_ok=True)
        (self.root / "state" / "kit-changes.csv").write_text(
            "date,id,summary,class,signal,baseline_value,commit\n2026-11-10,KC-001,a fix,invented facts,judgment only,,\n",
            encoding="utf-8")
        first = self.health("--rotate-if-needed")
        self.assertIn("## Kit change impact (first run this month)", first.stdout)
        self.assertRegex(first.stdout, r"wrote outputs/monthly/\d{4}-\d{2}-\d{2}-kit-change-impact\.md")
        second = self.health("--rotate-if-needed")
        self.assertNotIn("Kit change impact", second.stdout)
        self.assertEqual(len(list((self.root / "outputs" / "monthly").glob("*-kit-change-impact.md"))), 1)
        self.assertNotIn("Kit change impact", self.health().stdout)  # a plain report never writes


if __name__ == "__main__":
    unittest.main()
