"""The Companion agents rule must keep telling the agent to hand over a ready-to-paste prompt.

The PM asked for this once (Rovo, Copilot and Slack's agent each have their own AI; this session
cannot call them, so it writes a prompt and the PM pastes the answer back). It is easy to lose:
the names live in a gitignored local file, and a transform that prunes chat-tool wording
can sweep up the prompt with it. This test pins the rule in the kit text.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
RULES = KIT / ".claude" / "workflows" / "_operator-rules.md"
PARTNER = KIT / ".claude" / "skills" / "partner" / "SKILL.md"
SCOUT = KIT / ".claude" / "workflows" / "source-scout.md"


def companion_section(text: str) -> str:
    match = re.search(r"^## Companion agents\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    if not match:
        raise AssertionError("_operator-rules.md has no '## Companion agents' section")
    return match.group(1)


class CompanionPromptTests(unittest.TestCase):
    def setUp(self):
        self.section = companion_section(RULES.read_text(encoding="utf-8"))

    def test_section_names_the_example_agents(self):
        for name in ("Slackbot", "Rovo", "Copilot"):
            self.assertIn(name, self.section)

    def test_section_tells_the_agent_to_hand_over_a_ready_to_paste_prompt(self):
        self.assertIn("ready-to-paste prompt", self.section)
        self.assertRegex(self.section, r"pastes? the (agent's )?response back")

    def test_section_covers_sources_the_workspace_cannot_read(self):
        lowered = self.section.lower()
        for source in ("chat thread", "shared doc", "wiki page", "email"):
            self.assertIn(source, lowered)

    def test_section_stays_tool_neutral(self):
        self.assertIn("your team's", self.section)
        self.assertIn("this session calls nothing", self.section)

    def test_places_that_hand_out_the_prompt_still_do(self):
        partner = PARTNER.read_text(encoding="utf-8")
        self.assertIn("ready-to-paste prompt", partner)
        for name in ("Slackbot", "Rovo", "Copilot"):
            self.assertIn(name, partner)
        scout = SCOUT.read_text(encoding="utf-8")
        self.assertIn("paste-ready prompt", scout)
        for name in ("Slackbot", "Rovo", "Copilot"):
            self.assertIn(name, scout)


if __name__ == "__main__":
    unittest.main()
