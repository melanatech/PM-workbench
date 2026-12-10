"""report_shape_check.py flags a section or count that fell more than 25% from the last report."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KIT / "scripts"))
import report_shape_check as shape  # noqa: E402

WORDS = " ".join(["word"] * 60)


def report(chats, rows, cost_words):
    table = "\n".join(f"| item {n} | {n} |" for n in range(rows))
    return (f"# Review\n\n## Volume\n\n- Claude Code chats: {chats}\n- Scheduled runs: 20\n\n"
            f"## Cost\n\n{' '.join(['spend'] * cost_words)}\n\n## Table\n\n{table}\n")


class ShapeCheck(unittest.TestCase):
    def test_a_count_down_30_percent_is_flagged_and_10_percent_is_not(self):
        previous = report(chats=100, rows=8, cost_words=60)
        flagged = shape.compare(report(chats=70, rows=8, cost_words=60), previous)
        self.assertEqual(len(flagged), 1, flagged)
        self.assertIn('count "claude code chats": 100 -> 70 (-30%)', flagged[0])
        self.assertEqual(shape.compare(report(chats=90, rows=8, cost_words=60), previous), [])

    def test_exactly_25_percent_is_not_more_than_25(self):
        self.assertEqual(shape.compare(report(75, 8, 60), report(100, 8, 60)), [])

    def test_a_thinner_section_and_a_missing_section_are_flagged(self):
        previous = report(100, 8, 60)
        thin = shape.compare(report(100, 8, 30), previous)
        self.assertTrue(any('section "cost": 60 words -> 30' in flag for flag in thin), thin)
        missing = shape.compare("# Review\n\n## Volume\n\n- Claude Code chats: 100\n- Scheduled runs: 20\n", previous)
        self.assertTrue(any('section "cost" is missing' in flag for flag in missing), missing)

    def test_table_rows_count_as_items(self):
        flags = shape.compare(report(100, 4, 60), report(100, 8, 60))
        self.assertTrue(any('section "table": 8 items -> 4' in flag for flag in flags), flags)

    def test_small_baselines_are_not_flagged(self):
        previous = "# R\n\n## Tiny\n\nfew words\n\n- Runs: 3\n"
        self.assertEqual(shape.compare("# R\n\n## Tiny\n\nx\n\n- Runs: 1\n", previous), [])

    def test_growth_is_not_flagged(self):
        self.assertEqual(shape.compare(report(150, 12, 90), report(100, 8, 60)), [])

    def test_the_previous_report_is_found_by_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for date in ("2026-11-27", "2026-12-04", "2026-12-11"):
                (folder / f"{date}-review.md").write_text("x", encoding="utf-8")
            (folder / "2026-12-05-other.md").write_text("x", encoding="utf-8")
            self.assertEqual(shape.find_previous(folder / "2026-12-11-review.md").name, "2026-12-04-review.md")
            self.assertIsNone(shape.find_previous(folder / "2026-11-27-review.md"))
            self.assertIsNone(shape.find_previous(folder / "notes.md"))

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp) / "old.md", Path(tmp) / "new.md"
            old.write_text(report(100, 8, 60), encoding="utf-8")
            new.write_text(report(60, 8, 60), encoding="utf-8")
            run = lambda *extra: subprocess.run([sys.executable, str(KIT / "scripts" / "report_shape_check.py"), str(new),
                                                 "--previous", str(old), *extra], capture_output=True, text=True)
            plain = run()
            self.assertEqual(plain.returncode, 0)
            self.assertIn("FELL: count", plain.stdout)
            self.assertEqual(run("--fail").returncode, 1)
            alone = subprocess.run([sys.executable, str(KIT / "scripts" / "report_shape_check.py"), str(new)],
                                   capture_output=True, text=True)
            self.assertIn("No previous report", alone.stdout)


if __name__ == "__main__":
    unittest.main()
