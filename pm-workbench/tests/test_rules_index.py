"""The "Make it yours" rules index stays in step with the default rules, and the
generic check can scan a whole tree."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))

import check_kit_generic  # noqa: E402
import check_rules_index  # noqa: E402


class RulesIndexTests(unittest.TestCase):
    def test_kit_index_is_clean(self):
        self.assertEqual(check_rules_index.check(WORKBENCH), [])

    def test_missing_row_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("reference/context/rules-index.csv", "AGENTS.md"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(WORKBENCH / rel, root / rel)
            index = root / "reference/context/rules-index.csv"
            lines = [line for line in index.read_text(encoding="utf-8").splitlines() if not line.startswith("Write gate,")]
            index.write_text("\n".join(lines) + "\n", encoding="utf-8")
            problems = check_rules_index.check(root)
            self.assertTrue(any("Write gate" in problem and "no row" in problem for problem in problems), problems)

    def test_deleted_rule_text_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(WORKBENCH / "reference", root / "reference")
            shutil.copy(WORKBENCH / "AGENTS.md", root / "AGENTS.md")
            workflows = root / ".claude" / "workflows"
            workflows.mkdir(parents=True)
            for path in (WORKBENCH / ".claude" / "workflows").glob("*.md"):
                shutil.copy(path, workflows / path.name)
            (root / "AGENTS.md").write_text(
                (WORKBENCH / "AGENTS.md").read_text(encoding="utf-8").replace("Never skip a hook", "Skip hooks"),
                encoding="utf-8",
            )
            problems = check_rules_index.check(root)
            self.assertTrue(any("Doing what is asked" in problem for problem in problems), problems)


class TreeScanTests(unittest.TestCase):
    def test_tree_scan_finds_a_planted_term_untracked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "state").mkdir()
            (root / "state" / "note.md").write_text("Ask the Acme Widgets team.\n", encoding="utf-8")
            terms = [("Acme Widgets", check_kit_generic._plain("Acme Widgets"))]
            hits = check_kit_generic.scan_tree(root, terms)
            self.assertEqual(len(hits), 1)
            self.assertIn("state/note.md:1", hits[0])


if __name__ == "__main__":
    unittest.main()
