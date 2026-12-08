"""Tests for scripts/output_kinds.py: kind lookup, local patterns, product rules, saved results."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))
import output_kinds as ok  # noqa: E402


class Kinds(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".claude").mkdir()
        shutil.copy(WORKBENCH / ".claude" / "output-kinds.json", self.root / ".claude" / "output-kinds.json")

    def tearDown(self):
        self._tmp.cleanup()

    def kind(self, rel, head=""):
        k = ok.classify(self.root, rel, head=head)
        return k and k.id

    def test_specific_kinds_win_over_broad_ones(self):
        self.assertEqual(self.kind("outputs/analyses/q1-results-memo.md"), "readout")
        self.assertEqual(self.kind("outputs/todo-proposals/2026-01-05-proposals.md"), "working_notes")
        self.assertEqual(self.kind("outputs/strategy/2027-strategy-memo.md"), "strategy_doc")
        self.assertEqual(self.kind("outputs/strategy/plan-number-ledger.md"), "sidecar")
        self.assertEqual(self.kind("outputs/prds/x/prd.pre-rewrite-2026-01-05.md"), "stale_copy")
        self.assertEqual(self.kind("outputs/launches/x/announcement-slack-draft.md"), "message")
        self.assertEqual(self.kind("outputs/external/2026-01-05-roadmap.html"), "public_cut")

    def test_first_line_marks_a_stale_copy(self):
        self.assertEqual(self.kind("outputs/strategy/vision.md", head="**SUPERSEDED** by vision-v2.md"), "stale_copy")

    def test_outside_the_output_roots_is_not_an_output(self):
        self.assertIsNone(ok.classify(self.root, "reference/context/pm-brain.md", head=""))

    def test_unmatched_prose_gets_doc_checks_and_a_warning(self):
        k = ok.classify(self.root, "outputs/misc/thing.md", head="")
        self.assertEqual(k.id, "unclassified")
        self.assertTrue(k.has("review"))
        self.assertIn("matches no output kind", k.warn)

    def test_local_patterns_extend_and_go_first(self):
        local = self.root / "reference" / "context" / "output-kinds.local.json"
        local.parent.mkdir(parents=True)
        local.write_text(json.dumps({
            "extend": {"leadership_update": {"names": ["*-mbr-*.md"]}},
            "kinds": [{"id": "brief_pack", "match": {"paths": ["outputs/packs/*"]}, "checks": {"review": True}}],
        }))
        self.assertEqual(self.kind("outputs/weekly/2026-01-05-mbr-team.md"), "leadership_update")
        self.assertEqual(self.kind("outputs/packs/a-strategy.md"), "brief_pack")


class Rules(unittest.TestCase):
    RULES = [{"id": "quiet", "pattern": r"\bWidget\b.*\blaunch", "case_sensitive": True,
              "unless": "never announce", "message": "Never announce Widget."}]

    def test_hit_unless_and_case(self):
        hits = ok.product_rule_hits("Widget launched.\nwidget launched.\nWidget: never announce the launch.\n", self.RULES)
        self.assertEqual([h.line for h in hits], [1])
        self.assertEqual(hits[0].message, "Never announce Widget.")


class Results(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def problems(self, name, text):
        path = self.dir / name
        path.write_text(text)
        return ok.result_problems(path)

    def test_bad_results(self):
        self.assertTrue(self.problems("q.error.txt", "boom"))
        self.assertTrue(self.problems("q.csv", "a,b\n"))
        self.assertTrue(self.problems("q.csv", "day,n\n2026-01-01,0\n"))
        self.assertTrue(self.problems("q.csv", 'Traceback (most recent call last):\n  File "x"\n'))
        self.assertTrue(self.problems("setup_t_orders.md", "Table created OK.\n"))

    def test_real_result_passes(self):
        self.assertEqual(self.problems("q.csv", "day,n\n2026-01-01,4\n"), [])

    def test_honestly_named_error_is_fine_to_keep_but_not_to_cite(self):
        path = self.dir / "outputs" / "a" / "q_raw" / "probe.error.txt"
        path.parent.mkdir(parents=True)
        path.write_text("permission denied")
        self.assertEqual(ok.result_problems(path, named_ok=True), [])
        (self.dir / ".claude").mkdir()
        shutil.copy(WORKBENCH / ".claude" / "output-kinds.json", self.dir / ".claude" / "output-kinds.json")
        ledger = self.dir / "outputs" / "a" / "readout-number-ledger.md"
        ledger.write_text("## Gate sources\n- `outputs/a/q_raw/probe.error.txt`\n")
        self.assertEqual(len(ok.cited_bad_results(self.dir, ledger)), 1)


class WebSearchCaptures(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / ".claude").mkdir()
        shutil.copy(WORKBENCH / ".claude" / "output-kinds.json", self.root / ".claude" / "output-kinds.json")
        (self.root / "state" / "web-search").mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def check(self, text: str) -> list[str]:
        path = self.root / "state" / "web-search" / "2026-01-05-topic.md"
        path.write_text(text, encoding="utf-8")
        return ok.web_search_problems(path)

    def test_classified_as_web_search_capture(self):
        kind = ok.classify(self.root, "state/web-search/2026-01-05-topic.md", head="# Topic")
        self.assertEqual(kind.id, "web_search_capture")
        self.assertTrue(kind.has("web_search_axes"))

    def test_vendor_docs_only_fails_problems_and_users(self):
        bad = (
            "# Topic — 2026-01-05\n"
            "## Queries run\n- Vendor docs query\n"
            "## Problems\n- Docs say declines are generic (https://docs.stripe.com/payments/acceptance, FETCHED).\n"
            "## Users\n- Merchants reading reports (https://help.shopify.com/en/manual/reports, FETCHED).\n"
            "## Solutions\n- Funnel page (https://docs.stripe.com/payments/checkout, FETCHED).\n"
        )
        problems = self.check(bad)
        self.assertTrue(any("only vendor documentation" in p for p in problems), problems)

    def test_headline_benchmark_without_forums_or_with_vendor_users_fails(self):
        thin = (
            "# Topic — 2026-01-05\n"
            "## Queries run\n- Benchmark query\n"
            "## Problems\n- 70% average rate (https://baymard.com/blog/cart-abandonment-rate).\n"
            "## Users\n- Store owners (https://help.shopify.com/en/manual/promoting-marketing/abandoned-checkouts).\n"
        )
        problems = self.check(thin)
        self.assertTrue(any("no community, forum" in p for p in problems), problems)
        self.assertTrue(any("Users axis relies only on vendor" in p for p in problems), problems)

    def test_forum_and_research_sources_pass(self):
        good = (
            "# Topic — 2026-01-05\n"
            "## Queries run\n- Community thread query\n"
            "## Problems\n"
            "- High drop-off with no visible reason (https://community.shopify.com/t/drop-off/12345, FETCHED).\n"
            "- Benchmark breakdown (https://baymard.com/blog/cart-abandonment-rate, FETCHED).\n"
            "## Users\n- Early-stage owners in the fetched forum threads above.\n"
            "## Solutions\n- Official report (https://docs.stripe.com/payments/checkout, FETCHED).\n"
        )
        self.assertEqual(self.check(good), [])

    def test_scoped_out_or_blocked_stub_passes(self):
        scoped = (
            "# Topic — 2026-01-05\n"
            "## Queries run\n- Solutions query\n"
            "## Problems\n- Out of scope for this solutions-only supplement.\n"
            "## Users\n- Out of scope for this solutions-only supplement.\n"
            "## Solutions\n- Official docs (https://docs.stripe.com/payments/checkout, FETCHED).\n"
        )
        self.assertEqual(self.check(scoped), [])
        blocked = "Status: BLOCKED\n\nweb_search.py exited 2 (network unavailable).\n"
        self.assertEqual(self.check(blocked), [])


if __name__ == "__main__":
    unittest.main()
