"""behavior-study: the workflow, its route, its menu row, its skill, and the three ways in are all wired."""
import json
import re
import unittest
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
WORKFLOWS = WORKBENCH / ".claude" / "workflows"


def read(*parts):
    return (WORKBENCH.joinpath(*parts)).read_text(encoding="utf-8")


class BehaviorStudyTests(unittest.TestCase):
    def test_the_workflow_keeps_its_steps_and_the_non_causal_line(self):
        text = read(".claude", "workflows", "behavior-study.md")
        self.assertIn("These findings describe behavior, not cause.", text)
        order = ["Question and decision", "Verify every event id", "Pull counts through data-pull", "Find recordings",
                 "Write the findings", "Save the queries as a repeatable recipe"]
        positions = [text.index(step) for step in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("findings, recommendation, by-page tables, recording evidence, methodology, limits", text)
        self.assertIn("state/data-queries/", text)

    def test_it_is_routed_under_discover_and_listed_in_the_router_and_the_menu(self):
        routes = json.loads(read(".claude", "workflows", "routes.json"))["clusters"]
        entry = routes["discover"]["behavior-study"]
        self.assertTrue((WORKBENCH / entry["path"]).is_file())
        self.assertIn("behavior-study", read(".claude", "commands", "discover.md"))
        menu = read(".claude", "workflows", "_plain-language.md")
        self.assertRegex(menu, r"\| .*[Bb]ehavior study.* \| `/discover behavior-study` \|")
        self.assertIn("`explore-brief`, `behavior-study` |", menu)

    def test_the_skill_names_the_phrases_a_person_would_use(self):
        text = read(".claude", "skills", "behavior-study", "SKILL.md")
        description = text.split("---")[1]
        for phrase in ("how customers", "usage patterns", "baseline"):
            self.assertIn(phrase, description)
        self.assertIn(".claude/workflows/behavior-study.md", text)

    def test_the_three_ways_in_point_at_the_workflow(self):
        for name in ("discovery.md", "explore-brief.md"):
            self.assertIn("behavior-study", read(".claude", "workflows", name), name)
        launch = read(".claude", "workflows", "launch-package.md")
        self.assertIn("baseline", launch)
        self.assertIn("behavior-study", launch)
        ship = read(".claude", "workflows", "ship-signal.md")
        self.assertIn("behavior-study", ship)
        self.assertIn("identical queries", ship)

    def test_the_public_workflow_names_no_company_table_or_event(self):
        text = read(".claude", "workflows", "behavior-study.md") + read(".claude", "skills", "behavior-study", "SKILL.md")
        for private in ("_mart.", "_cln", "commerce.experiences"):  # warehouse schemas and event ids belong to the company layer
            self.assertNotIn(private, text)
        self.assertIsNone(re.search(r"\b[A-Z]{2,6}-\d{3,5}\b", text))


class ShipSignalWiringTests(unittest.TestCase):
    def test_ship_signal_keeps_its_verdicts_and_adds_the_loop(self):
        text = read(".claude", "workflows", "ship-signal.md")
        for verdict in ("MOVED", "FLAT", "INCONCLUSIVE", "DATA GAP"):
            self.assertIn(f"**VERDICT: {verdict}**", text)
        self.assertIn("before and after, not proof the change caused it", text)
        self.assertIn("randomized allocation", text)
        self.assertIn("30 days before the ship date", text)
        self.assertIn("Recompute before render", text)
        self.assertIn("check_number_consistency.py", text)
        self.assertIn("scripts/ship_detect.py", text)

    def test_launch_package_writes_the_check_back(self):
        text = read(".claude", "workflows", "launch-package.md")
        self.assertIn("check_back", text)
        self.assertIn("launch date plus 4 weeks", text)

    def test_example_config_parses_and_names_the_three_deploy_signals(self):
        config = json.loads(read("reference", "context", "ship-sources.example.json"))
        self.assertEqual({repo["deploy_signal"] for repo in config["repos"]},
                         {"production_deployment", "push_to_main", "release_tag"})


if __name__ == "__main__":
    unittest.main()
