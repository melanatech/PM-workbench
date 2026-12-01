"""context_preflight finds uploads it used to miss: escaped names, generic captures, and cited sources."""
import csv
import sys
import tempfile
import unittest
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))
import context_preflight  # noqa: E402
import research_catalog  # noqa: E402


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class PreflightRecallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "registers").mkdir()
        with (self.root / "registers" / "initiatives.csv").open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["id", "name", "prd", "prototype", "experiment", "launch", "last_updated"])
            w.writerow(["INIT-001", "Pricing Insights", "", "", "", "", "2026-10-01"])
        with (self.root / "registers" / "evidence.csv").open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["evidence_id", "capture_date", "source_url", "related_feature", "exact_observation"])
            w.writerow(["EV-001", "2026-10-01", "archive/discovery/Old Survey (1).pdf", "INIT-001", "tiles"])
        for i in range(12):
            _write(self.root, f"archive/documents/filler-{i}.md", f"# Filler {i}\n\nmerchant product web notes\n")
        _write(self.root, "archive/discovery/Small%20Business%20Pricing%20Report.pdf", "")
        _write(self.root, "archive/discovery/Small%20Business%20Pricing%20Report.extracted.txt",
               "Owners compare plans before renewal.\n")
        _write(self.root, "archive/discovery/Old Survey (1).pdf", "")
        _write(self.root, "archive/discovery/Old Survey (1).extracted.txt", "Dashboard tiles ranked by owners.\n")
        _write(self.root, "archive/discovery/2026-11-12T16-38-15-clipboard.md",
               "# Clipboard capture\n\nOwner asked why her plan renewal charged twice. Pricing page unclear.\n")
        _write(self.root, "reference/user-research/survey-hub.md", "# Survey hub\n\nDeposit is the top trigger.\n")
        _write(self.root, "outputs/todo-drafts/pricing-deep-dive.md",
               "# Pricing deep dive\n\nSee [hub](../../reference/user-research/survey-hub.md).\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_topic_words_lose_punctuation_and_plural(self):
        tokens = context_preflight._tokens("INIT-004 Insights: (money-loss insights, web)")
        self.assertIn("insight", tokens)
        self.assertFalse(any(ch in t for t in tokens for ch in ":(),"))

    def test_name_match_ignores_folders_and_url_escapes(self):
        self.assertEqual(research_catalog.searchable_path("state/web-search/a%20b_c.md"), "a b c.md")

    def test_finds_escaped_upload_capture_cited_survey_and_cited_digest(self):
        marker = context_preflight.run_preflight(self.root, "INIT-001 Pricing: renewal plans for owners")
        paths = {hit["path"] for hit in marker["hits"]}
        self.assertTrue(any(p.startswith("archive/discovery/Small%20Business%20Pricing%20Report") for p in paths))
        self.assertIn("archive/discovery/2026-11-12T16-38-15-clipboard.md", paths)
        self.assertIn("archive/discovery/Old Survey (1).extracted.txt", paths)
        self.assertIn("reference/user-research/survey-hub.md", paths)
        self.assertIn("outputs/todo-drafts/pricing-deep-dive.md", paths)


if __name__ == "__main__":
    unittest.main()
