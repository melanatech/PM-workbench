"""ship-signal looks facts up before it asks the PM: the workflow names the fields and sources, and the stage-1 template carries the rule."""
import re
import unittest
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
WORKFLOW = (WORKBENCH / ".claude" / "workflows" / "ship-signal.md").read_text(encoding="utf-8")
TEMPLATE = (WORKBENCH / "reference" / "templates" / "ship-signal" / "shipped-changes.md").read_text(encoding="utf-8")


def lookup_section():
    start = WORKFLOW.index("## Look up before you ask")
    return WORKFLOW[start:WORKFLOW.index("## State table", start)]


class LookupBeforeAskTests(unittest.TestCase):
    def test_the_workflow_names_each_field_the_pm_was_asked_for_and_where_to_look(self):
        section = lookup_section()
        rows = {line.split("|")[1].strip(): line for line in section.splitlines() if line.startswith("| ") and not line.startswith("| Field") and "---" not in line}
        self.assertEqual(set(rows), {"Primary ticket or epic", "Rollout type (flag, ramp, unconditional)",
                                     "Ramp start and the date it reached 100%", "Access path (route or menu)",
                                     "Randomized allocation or experiment id (the first question)"})
        self.assertIn("holdout", rows["Randomized allocation or experiment id (the first question)"])
        self.assertIn("Look it up first", WORKFLOW)
        self.assertIn("entity-links.csv", rows["Primary ticket or epic"])
        self.assertIn("epic is a valid primary ticket", rows["Primary ticket or epic"])
        self.assertIn("Confluence", rows["Rollout type (flag, ramp, unconditional)"])
        self.assertIn("ramp_log", rows["Ramp start and the date it reached 100%"])
        self.assertIn("scripts/ship_detect.py ramp", rows["Ramp start and the date it reached 100%"])
        self.assertIn("file and line", rows["Access path (route or menu)"])

    def test_needs_input_is_for_what_no_source_holds_and_the_draft_names_the_sources_checked(self):
        section = lookup_section()
        self.assertIn("`[NEEDS INPUT]` is only for a fact none of these sources contain", section)
        self.assertIn("names the sources checked", section)
        self.assertIn("not asked again", section)
        self.assertIn("Sources checked", TEMPLATE)
        self.assertIn("Write `[NEEDS INPUT]` only for a fact none of the sources contain", TEMPLATE)

    def test_the_lookup_runs_before_the_first_draft_and_the_stages_and_gates_are_kept(self):
        self.assertLess(WORKFLOW.index("## Look up before you ask"), WORKFLOW.index("## State table"))
        self.assertIn("run **Look up before you ask**", WORKFLOW)
        for gate in ("GATE: human confirms notes before metrics", "**HALT:**", "Recompute before render", "**VERDICT: MOVED**"):
            self.assertIn(gate, WORKFLOW)

    def test_the_template_keeps_its_fields_and_asks_for_a_citation_and_the_exposed_days(self):
        for label in ("Jira key (the one primary ticket)", "Question this readout answers", "Ship date", "Rollout type",
                      "Ramp log", "Window", "Access path", "## Changes", "## Out of scope / not measured"):
            self.assertIn(label, TEMPLATE)
        self.assertRegex(TEMPLATE, r"Access path:\*\* \(.*file and line")
        self.assertRegex(TEMPLATE, r"partly exposed")

    def test_the_kit_text_names_no_company_system(self):
        text = lookup_section() + TEMPLATE
        self.assertIsNone(re.search(r"\b[A-Z]{2,6}-\d{3,5}\b", text))  # no ticket keys; company names are covered by test_generalization


if __name__ == "__main__":
    unittest.main()
