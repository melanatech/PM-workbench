"""Tests for scripts/research_catalog.py."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))
import research_catalog  # noqa: E402


class ResearchCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "state").mkdir()
        self.docs = self.root / "archive" / "documents"
        self.docs.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_related_terms_find_a_file_the_literal_word_misses(self):
        self._write("archive/documents/vendor-scan.md",
                    "# Vendor scan\n\nHow rival point-of-sale vendors use an assistant over sales insights.\n")
        results = research_catalog.search(self.root, "competitor AI reporting")
        self.assertEqual([r["path"] for r in results], ["archive/documents/vendor-scan.md"])
        self.assertEqual(results[0]["covered"], 3)

    def test_pdf_is_searched_through_its_vision_sidecar(self):
        (self.docs / "Market Report.pdf").write_bytes(b"%PDF-1.4 binary")
        self._write("archive/documents/Market Report.vision.md", "# Market Report\n\nChurn and retention drivers.\n")
        research_catalog.seed(self.root)
        rows = research_catalog.read_rows(self.root)
        self.assertEqual([r["path"] for r in rows], ["archive/documents/Market Report.pdf"])
        self.assertEqual(rows[0]["text_path"], "archive/documents/Market Report.vision.md")
        hits = research_catalog.search(self.root, "attrition")
        self.assertEqual(hits[0]["path"], "archive/documents/Market Report.pdf")

    def test_pdf_without_text_says_only_the_description_is_searchable(self):
        (self.docs / "Scan.pdf").write_bytes(b"%PDF-1.4 binary")
        research_catalog.seed(self.root)
        row = research_catalog.read_rows(self.root)[0]
        self.assertEqual(row["text_path"], "")
        self.assertIn("No extracted text", row["description"])

    def test_written_description_wins_and_is_marked(self):
        self._write("archive/documents/notes.md", "# Notes\n\nmisc\n")
        research_catalog.seed(self.root)
        research_catalog.append_row(self.root, path="archive/documents/notes.md",
                                    description="Competitor pricing study of three payment processors.",
                                    topics="pricing, fees")
        row = research_catalog.read_rows(self.root)[0]
        self.assertEqual(row["description_source"], "written")
        self.assertEqual(research_catalog.needs_description(self.root), [])
        self.assertEqual(research_catalog.search(self.root, "fee")[0]["matched_in_description"], "fee")

    def test_local_term_file_extends_the_groups(self):
        self._write("state/search-terms.csv", "# comment\nwidgetco, acme widgets\n")
        self._write("archive/documents/acme.md", "# Acme Widgets teardown\n")
        self.assertEqual(research_catalog.search(self.root, "widgetco")[0]["path"], "archive/documents/acme.md")

    def test_short_terms_match_whole_words_only(self):
        self._write("archive/documents/again.md", "# Again\n\nWe tried again and again.\n")
        self.assertEqual(research_catalog.search(self.root, "ai"), [])

    def test_import_applies_written_rows_and_reports_bad_paths(self):
        self._write("archive/documents/a.md", "# A\n")
        jsonl = self.root / "rows.jsonl"
        jsonl.write_text(
            json.dumps({"path": "archive/documents/a.md", "title": "A study", "description": "Survey of owners."})
            + "\n" + json.dumps({"path": "archive/documents/missing.md", "description": "x"}) + "\n",
            encoding="utf-8",
        )
        written, failed = research_catalog.import_rows(self.root, jsonl)
        self.assertEqual(written, 1)
        self.assertEqual(len(failed), 1)
        self.assertEqual(research_catalog.read_rows(self.root)[0]["title"], "A study")

    def test_sidecars_and_images_are_not_catalogued_as_their_own_files(self):
        for name in ("deck.vision.md", "sheet.extracted.txt", "shot.png", "README.md"):
            self._write(f"archive/documents/{name}", "x")
        self._write("archive/documents/deck.pages/page-01.md", "x")
        self.assertEqual(research_catalog.catalogable_files(self.root), [])


if __name__ == "__main__":
    unittest.main()
