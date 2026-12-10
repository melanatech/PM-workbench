"""Kit surfaces must not anchor on one person, company, project, or internal system.

The terms themselves live in the gitignored `.claude/kit-private-terms.txt` and the
local PM identity file, so this public test never lists them. Built-in patterns
(emails, home-directory paths, private wiki or dashboard URLs) run even without
that file. See `scripts/check_kit_generic.py`.
"""
import subprocess
import sys
import unittest
from pathlib import Path


WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))

import check_kit_generic  # noqa: E402


def internal_build_with_company_layer() -> bool:
    """True in the internal build, where company/ holds the company's own layer. The public kit has no such folder."""
    return (WORKBENCH / "company" / "TOOLS.md").is_file()


def under_company(path: Path) -> bool:
    try:
        return path.resolve().relative_to(WORKBENCH.resolve()).parts[:1] == ("company",)
    except ValueError:
        return False


class GeneralizationTests(unittest.TestCase):
    def test_no_private_terms_in_any_kit_file(self):
        files = check_kit_generic.kit_files()
        if not internal_build_with_company_layer():
            hits = check_kit_generic.scan(files)
        else:
            # An internal build holds the company layer under company/ on purpose: it names the company's own
            # tools and hosts. The public part of the tree stays strict. The company layer still gets the built-in
            # patterns (personal emails, home paths, private wiki and dashboard links), minus a git SSH address
            # and an internal hostname, which its docs may name. The push script checks it again against the
            # manifest's allowed terms.
            hits = check_kit_generic.scan([path for path in files if not under_company(path)])
            hits += [hit for hit in check_kit_generic.scan([path for path in files if under_company(path)])
                     if "(internal hostname)" not in hit and "'git@" not in hit]
        self.assertEqual(hits, [], "private terms in the kit:\n" + "\n".join(hits))

    def test_terms_file_and_local_context_are_gitignored(self):
        top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=WORKBENCH, capture_output=True, text=True)
        if top.returncode != 0:
            self.skipTest("the kit is not inside a git checkout")
        root = Path(top.stdout.strip()).resolve()
        prefix = WORKBENCH.resolve().relative_to(root)
        for rel in (".claude/kit-private-terms.txt", ".claude/CLAUDE.local.md", ".claude/identity.json", ".cursor/hooks/pm-identity.json"):
            r = subprocess.run(["git", "check-ignore", "-q", (prefix / rel).as_posix()], cwd=root)
            self.assertEqual(r.returncode, 0, f"{rel} must be gitignored")

    def test_checker_catches_a_planted_term(self):
        terms = [("Acme Widgets", check_kit_generic._plain("Acme Widgets"))]
        hits = check_kit_generic.scan_text("Ask the Acme Widgets team.\nmail a.b@" + "corpmail.com", terms)
        labels = {h[1] for h in hits}
        self.assertIn("Acme Widgets", labels)
        self.assertIn("email address", labels)
        self.assertEqual(check_kit_generic.scan_text("See /Users/someone/x and a@example.com", terms), [])

    def test_case_sensitive_name_spares_the_lowercase_word(self):
        term = check_kit_generic._word("Widget", ignore_case=False)
        self.assertEqual(check_kit_generic.scan_text("use a widget here", [("Widget", term)]), [])
        hits = check_kit_generic.scan_text("ship Widget next", [("Widget", term)])
        self.assertEqual([h[2] for h in hits], ["Widget"])

    def test_named_surfaces_point_at_aliases_not_a_company_workbook(self):
        claude = (WORKBENCH / "CLAUDE.md").read_text(encoding="utf-8")
        self.assertIn("workspace-aliases", (WORKBENCH / ".claude/skills/authority-lookup/SKILL.md").read_text(encoding="utf-8"))
        self.assertNotIn("DATASHEET", claude)
        example = (WORKBENCH / "reference/context/workspace-aliases.example.md").read_text(encoding="utf-8")
        self.assertNotIn("Orders", example)
        self.assertNotIn("Payments", example)
        self.assertNotIn("Cube", example)


if __name__ == "__main__":
    unittest.main()
