"""scripts/ship_detect.py: ship candidates from fake gh and Jira output, confirm/ramp/check-back, the register
header migration, the session-start notice, and the scheduler's check-back guard. Nothing here calls GitHub or Jira."""
import csv
import datetime as dt
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

WORKBENCH = Path(__file__).resolve().parents[1]
SCRIPTS = WORKBENCH / "scripts"
HOOK = WORKBENCH / ".claude" / "hooks" / "validate_register_write.py"
sys.path.insert(0, str(SCRIPTS))
import run_scheduled  # noqa: E402
import session_notice  # noqa: E402
import ship_detect  # noqa: E402

TODAY = dt.date(2026, 12, 9)
OLD_HEADER = "id,name,stage,prd,prototype,experiment,launch,related_okr,related_decisions,related_risks,last_updated,notes"
NEW_HEADER = OLD_HEADER + ",ship_date,ramp_log,check_back"

CONFIG = {
    "jira_projects": ["ABC", "XYZ"],
    "repos": [
        {"name": "web-app", "github": "org/web-app", "default_branch": "main", "deploy_signal": "production_deployment"},
        {"name": "api", "github": "org/api", "default_branch": "main", "deploy_signal": "push_to_main"},
        {"name": "sdk", "github": "org/sdk", "default_branch": "main", "deploy_signal": "release_tag"},
    ],
}

TICKETS = [
    {"key": "ABC-10", "summary": "Reports table", "status": "Done", "resolved": "2026-12-03", "type": "Epic"},
    {"key": "ABC-11", "summary": "Table columns behind a feature flag", "status": "Done", "resolved": "2026-12-02", "parent": "ABC-10"},
    {"key": "ABC-20", "summary": "Fix a typo in a doc", "status": "Done", "resolved": "2026-12-04"},
    {"key": "ABC-30", "summary": "Fix export", "status": "Done", "resolved": "2026-12-05"},
    {"key": "XYZ-5", "summary": "API field", "status": "Done", "resolved": "2026-12-07"},
    {"key": "XYZ-6", "summary": "Release the sdk", "status": "Done", "resolved": "2026-12-08"},
    {"key": "ABC-40", "summary": "Still open", "status": "In Progress"},
]

LINKS = [
    {"from": "INIT-001", "to": "ABC-10", "type": "ticket-initiative"},
    {"from": "ABC-11", "to": "ABC-10", "type": "ticket-epic"},
    {"from": "INIT-002", "to": "ABC-30", "type": "ticket-initiative"},
    {"from": "INIT-003", "to": "XYZ-5", "type": "ticket-initiative"},
    {"from": "INIT-004", "to": "XYZ-6", "type": "ticket-initiative"},
]

PRS = {
    "org/web-app": [
        {"number": 5, "title": "ABC-11: table columns", "headRefName": "feature/columns", "mergedAt": "2026-12-03T10:00:00Z",
         "url": "https://example.test/web-app/5", "mergeCommit": {"oid": "aaa"}, "baseRefName": "main", "commits": []},
        {"number": 6, "title": "Export fix", "headRefName": "abc-30/fix-export", "mergedAt": "2026-12-06T10:00:00Z",
         "url": "https://example.test/web-app/6", "mergeCommit": {"oid": "bbb"}, "baseRefName": "main",
         "commits": [{"messageHeadline": "wip"}]},
        {"number": 7, "title": "ABC-40: not merged to the default branch", "headRefName": "x", "mergedAt": "2026-12-06T10:00:00Z",
         "url": "https://example.test/web-app/7", "mergeCommit": {"oid": "ccc"}, "baseRefName": "release", "commits": []},
    ],
    "org/api": [
        {"number": 9, "title": "XYZ-5 add field", "headRefName": "xyz-5", "mergedAt": "2026-12-07T08:00:00Z",
         "url": "https://example.test/api/9", "mergeCommit": {"oid": "ddd"}, "baseRefName": "main", "commits": []},
    ],
    "org/sdk": [
        {"number": 2, "title": "XYZ-6 bump", "headRefName": "xyz-6", "mergedAt": "2026-12-08T08:00:00Z",
         "url": "https://example.test/sdk/2", "mergeCommit": {"oid": "eee"}, "baseRefName": "main", "commits": []},
    ],
}

COMMITS = {}  # PR number -> `gh api pulls/N/commits` items; a test fills it when the key lives only in a commit message

DEPLOYMENTS = [{"id": 1, "sha": "aaa", "created_at": "2026-12-04T09:00:00Z", "environment": "production"}]
STATUSES = {1: [{"state": "in_progress", "created_at": "2026-12-04T09:01:00Z"},
                {"state": "success", "created_at": "2026-12-05T12:00:00Z"}]}
RELEASES = [{"tag_name": "v1.2.0", "published_at": "2026-12-09T09:00:00Z", "draft": False}]


class FakeGh:
    """Answers like `gh` and records every call so a test can prove nothing but reads happened."""

    def __init__(self, deployments=None, releases=None):
        self.calls = []
        self.deployments = DEPLOYMENTS if deployments is None else deployments
        self.releases = RELEASES if releases is None else releases

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["pr", "list"]:
            return PRS[args[args.index("--repo") + 1]]
        path = args[1]
        if "/pulls/" in path and "/commits" in path:
            return COMMITS.get(int(path.split("/pulls/")[1].split("/")[0]), [])
        if "/deployments?" in path:
            return self.deployments
        if path.endswith("/statuses"):
            return STATUSES[int(path.split("/")[-2])]
        if "/releases?" in path:
            return self.releases
        raise AssertionError(f"unexpected gh call {args}")


def source(tickets=TICKETS):
    if tickets is None:
        with mock.patch.dict(os.environ, {"JIRA_BASE_URL": "", "JIRA_EMAIL": "", "JIRA_API_TOKEN": ""}):
            return ship_detect.TicketSource({})
    return _file_source(tickets)


def _file_source(tickets):
    tmp = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    json.dump(tickets, tmp)
    tmp.close()
    result = ship_detect.TicketSource({}, tickets_file=tmp.name)
    os.unlink(tmp.name)
    return result


def run(initiatives=None, tickets=TICKETS, gh=None, config=CONFIG):
    gh = gh or FakeGh()
    with tempfile.TemporaryDirectory() as tmp:
        result = ship_detect.detect(Path(tmp), today=TODAY, config=config, gh=gh, source=source(tickets),
                                    links=ship_detect.Links(LINKS), initiatives=initiatives or [])
    return result, gh


def by_id(result):
    return {item["id"]: item for item in result["candidates"]}


class DetectTests(unittest.TestCase):
    def test_a_flagged_ship_is_proposed_with_code_live_date_and_unknown_ramp(self):
        result, _ = run(initiatives=[{"id": "INIT-001", "name": "Reports"}])
        candidate = by_id(result)["INIT-001"]
        self.assertEqual(candidate["strength"], "strong")
        self.assertEqual(candidate["proposed_ship_date"], "2026-12-05")
        self.assertTrue(candidate["flagged"])
        self.assertIn("ABC-11", candidate["tickets"])
        self.assertIn("code live Dec 5, ramp date unknown", ship_detect.notice_for(candidate))

    def test_a_done_ticket_with_no_pr_is_ignored(self):
        result, _ = run()
        self.assertNotIn("ABC-20", [key for item in result["candidates"] for key in item["tickets"]])
        self.assertIn("ABC-20", [item["key"] for item in result["ignored"]])
        self.assertTrue(all(item["reason"] == "Done, no linked PR" for item in result["ignored"]))

    def test_a_lowercase_key_in_a_branch_matches(self):
        result, _ = run()
        candidate = by_id(result)["INIT-002"]
        self.assertEqual(candidate["tickets"], ["ABC-30"])
        self.assertEqual(candidate["strength"], "weak")
        self.assertIn("no deploy signal", candidate["why_not_strong"])

    def test_a_key_only_in_a_commit_message_is_found_by_reading_that_pr_alone(self):
        tidy = {"number": 11, "title": "Tidy", "headRefName": "tidy", "mergedAt": "2026-12-03T10:00:00Z",
                "url": "https://example.test/web-app/11", "mergeCommit": {"oid": "aaa"}, "baseRefName": "main"}
        with mock.patch.dict(PRS, {"org/web-app": [tidy]}), mock.patch.dict(COMMITS, {11: [{"commit": {"message": "abc-11: tidy\n\nbody"}}]}):
            result, gh = run()
        self.assertEqual([pull["number"] for pull in by_id(result)["INIT-001"]["prs"]], [11])
        self.assertIn(["api", "repos/org/web-app/pulls/11/commits?per_page=100"], gh.calls)

    def test_the_pr_list_never_asks_for_commits_in_bulk(self):
        _, gh = run()
        listing = [call for call in gh.calls if call[:2] == ["pr", "list"]]
        self.assertTrue(listing)
        for call in listing:
            self.assertNotIn("commits", call[call.index("--json") + 1].split(","))

    def test_a_pr_merged_to_another_branch_does_not_count(self):
        result, _ = run()
        self.assertNotIn("ABC-40", [key for item in result["candidates"] for key in item["tickets"]])

    def test_a_stream_of_deploys_shows_where_it_began(self):
        candidate = {"id": "INIT-001", "name": "", "proposed_ship_date": "2026-11-23", "code_live_date": "2026-11-23",
                     "first_deploy": "2026-11-09", "flagged": False}
        self.assertEqual(ship_detect.notice_for(candidate), "INIT-001, live Nov 23 (deploys since Nov 9)")
        self.assertEqual(ship_detect.notice_for({**candidate, "first_deploy": "2026-11-20"}), "INIT-001, live Nov 23")
        result, _ = run(initiatives=[{"id": "INIT-001"}])
        self.assertEqual(by_id(result)["INIT-001"]["first_deploy"], "2026-12-05")

    def test_push_to_main_dates_the_ship_at_the_merge_and_is_not_flagged(self):
        result, _ = run()
        candidate = by_id(result)["INIT-003"]
        self.assertEqual((candidate["strength"], candidate["proposed_ship_date"], candidate["flagged"]), ("strong", "2026-12-07", False))
        self.assertEqual(ship_detect.notice_for(candidate), "INIT-003, live Dec 7")

    def test_release_tag_dates_the_ship_at_the_next_release(self):
        result, _ = run()
        self.assertEqual(by_id(result)["INIT-004"]["proposed_ship_date"], "2026-12-09")

    def test_a_ramp_log_with_a_full_ramp_replaces_the_code_live_date(self):
        result, _ = run(initiatives=[{"id": "INIT-001", "name": "Reports", "ramp_log": "2026-12-06:10%; 2026-12-08:100%"}])
        candidate = by_id(result)["INIT-001"]
        self.assertEqual(candidate["proposed_ship_date"], "2026-12-08")
        self.assertFalse(candidate["flagged"])
        self.assertTrue(candidate["ramp_date_known"])

    def test_an_initiative_with_a_ship_date_is_not_proposed_again(self):
        result, _ = run(initiatives=[{"id": "INIT-001", "ship_date": "2026-12-05"}])
        self.assertNotIn("INIT-001", by_id(result))

    def test_no_production_deployment_yet_is_weak_and_says_why(self):
        result, _ = run(gh=FakeGh(deployments=[]))
        candidate = by_id(result)["INIT-001"]
        self.assertEqual((candidate["strength"], candidate["proposed_ship_date"]), ("weak", ""))
        self.assertTrue(any("no production deployment" in note for note in result["notes"]))

    def test_without_a_ticket_source_nothing_is_called_strong(self):
        result, _ = run(tickets=None)
        self.assertFalse(result["ticket_source"])
        self.assertTrue(result["candidates"])
        self.assertTrue(all(item["strength"] == "weak" for item in result["candidates"]))
        self.assertIn("unverified", by_id(result)["INIT-001"]["why_not_strong"])

    def test_only_reads_reach_github(self):
        _, gh = run()
        for call in gh.calls:
            self.assertTrue(call[:2] == ["pr", "list"] or call[0] == "api", call)
            self.assertFalse({"-X", "--method", "-f", "-F", "--field", "--input"} & set(call), call)

    def test_key_pattern_handles_case_and_neighbors(self):
        pattern = ship_detect.key_regex(["ABC", "XYZ"])
        self.assertEqual(ship_detect.extract_keys("abc-124/fix, XYZ-125: and xabc-1 or ABC-12345x ABC-2", pattern),
                         ["ABC-124", "XYZ-125", "ABC-12345", "ABC-2"])


class RegisterTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "registers").mkdir()
        (self.root / "registers" / "initiatives.csv").write_text(
            OLD_HEADER + "\nINIT-001,Reports,building,,,,,,,,2026-12-01,note one\n"
            'INIT-002,Filters,prd,,,,,,,,2026-12-02,"a, comma"\n', encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def cli(self, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / "ship_detect.py"), "--root", str(self.root),
                               "--today", "2026-12-09", *args], text=True, capture_output=True, cwd=self.root)

    def rows(self):
        with (self.root / "registers" / "initiatives.csv").open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_migration_adds_three_columns_keeps_every_row_and_backs_up(self):
        before = self.rows()
        dry = self.cli("migrate")
        self.assertIn("dry run", dry.stdout)
        self.assertEqual(self.rows(), before)
        done = self.cli("migrate", "--apply")
        self.assertEqual(done.returncode, 0, done.stderr)
        after = self.rows()
        self.assertEqual([{k: v for k, v in row.items() if k in before[0]} for row in after], before)
        self.assertTrue(all(row["ship_date"] == row["ramp_log"] == row["check_back"] == "" for row in after))
        self.assertEqual(len(list((self.root / "state" / "backups").glob("initiatives-*.csv"))), 1)
        self.assertIn("already has", self.cli("migrate", "--apply").stdout)

    def test_hook_allows_the_header_migration_and_blocks_a_changed_row(self):
        path = self.root / "registers" / "initiatives.csv"
        old = path.read_text(encoding="utf-8")
        padded = old.replace("note one", "note one,,,").replace('"a, comma"', '"a, comma",,,').replace(OLD_HEADER, NEW_HEADER)
        self.assertEqual(self.hook(padded).returncode, 0, self.hook(padded).stderr)
        changed = padded.replace("INIT-001,Reports,building", "INIT-001,Reports,launched")
        self.assertEqual(self.hook(changed).returncode, 2)
        wrong_column = old.replace(OLD_HEADER, OLD_HEADER + ",surprise").replace("note one", "note one,").replace('"a, comma"', '"a, comma",')
        self.assertEqual(self.hook(wrong_column).returncode, 2)

    def hook(self, content):
        payload = {"tool_name": "Write", "tool_input": {"file_path": str(self.root / "registers" / "initiatives.csv"), "content": content}}
        return subprocess.run([sys.executable, str(HOOK)], input=json.dumps(payload), text=True, capture_output=True,
                              cwd=self.root, env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)})

    def test_confirm_launches_the_initiative_with_the_candidate_date_and_a_check_back(self):
        folder = self.root / "state" / "ship-candidates"
        folder.mkdir(parents=True)
        (folder / "open.json").write_text(json.dumps({"open": [{"id": "INIT-001", "strength": "strong", "proposed_ship_date": "2026-12-05",
                                                                "code_live_date": "2026-12-05", "flagged": True, "name": ""}]}), encoding="utf-8")
        result = self.cli("confirm", "INIT-001")
        self.assertEqual(result.returncode, 0, result.stderr)
        row = self.rows()[0]
        self.assertEqual((row["stage"], row["ship_date"], row["check_back"], row["last_updated"]),
                         ("launched", "2026-12-05", "2027-01-02", "2026-12-09"))
        self.assertEqual(self.rows()[1]["stage"], "prd")
        self.assertEqual(json.loads((folder / "open.json").read_text())["open"], [])

    def test_confirm_without_a_date_asks_for_one(self):
        result = self.cli("confirm", "INIT-001")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.rows()[0]["stage"], "building")

    def test_ramp_logs_the_event_and_a_full_ramp_sets_the_ship_date(self):
        self.assertEqual(self.cli("ramp", "INIT-002", "--percent", "10", "--date", "2026-12-04").returncode, 0)
        self.assertEqual(self.rows()[1]["ship_date"], "")
        self.assertEqual(self.cli("ramp", "INIT-002", "--percent", "100", "--date", "2026-12-08").returncode, 0)
        row = self.rows()[1]
        self.assertEqual((row["ramp_log"], row["ship_date"], row["notes"]), ("2026-12-04:10%; 2026-12-08:100%", "2026-12-08", "a, comma"))
        self.assertEqual(ship_detect.ramp_dates(row["ramp_log"])["full"], "2026-12-08")

    def test_a_ramp_with_no_percentage_is_logged_as_unknown_and_never_counts_as_full(self):
        self.assertEqual(self.cli("ramp", "INIT-002", "--date", "2026-12-04").returncode, 2)  # no percent and no note: refused
        done = self.cli("ramp", "INIT-002", "--date", "2026-12-04", "--note", "ramped feature flag started, percent not given")
        self.assertEqual(done.returncode, 0, done.stderr)
        row = self.rows()[1]
        self.assertEqual((row["ramp_log"], row["ship_date"], row["check_back"]), ("2026-12-04:? ramped feature flag started, percent not given", "", ""))
        self.assertEqual(ship_detect.ramp_dates(row["ramp_log"])["full"], "")

    def test_a_logged_ramp_marks_the_candidate_flagged_with_the_ramp_date_unknown(self):
        result, _ = run(initiatives=[{"id": "INIT-003", "name": "", "ramp_log": "2026-12-04:? ramped feature flag started"}])
        candidate = by_id(result)["INIT-003"]
        self.assertTrue(candidate["flagged"])
        self.assertFalse(candidate["ramp_date_known"])
        self.assertIn("ramp date unknown", ship_detect.notice_for(candidate))

    def test_check_back_lists_a_launched_initiative_once_the_date_has_come(self):
        self.cli("ramp", "INIT-001", "--percent", "100", "--date", "2026-11-01")
        rows = ship_detect.read_initiatives(self.root)[1]
        rows[0]["stage"], rows[0]["check_back"] = "launched", "2026-12-01"
        fields = ship_detect.read_initiatives(self.root)[0]
        ship_detect.save_initiatives(self.root, fields, rows)
        due = ship_detect.check_back(self.root, TODAY)
        self.assertEqual([item["initiative"] for item in due], ["INIT-001"])
        self.assertEqual(due[0]["release_id"], "init-001-2026-11-01")
        (self.root / "outputs" / "releases" / "init-001-2026-11-01").mkdir(parents=True)
        self.assertEqual(ship_detect.check_back(self.root, TODAY), [])

    def test_dismissed_candidates_stay_out_of_the_open_list(self):
        folder = self.root / "state" / "ship-candidates"
        folder.mkdir(parents=True)
        (folder / "open.json").write_text(json.dumps({"open": [{"id": "INIT-002", "strength": "strong", "proposed_ship_date": "2026-12-05",
                                                                "code_live_date": "2026-12-05", "flagged": False, "name": ""}]}), encoding="utf-8")
        self.assertEqual(self.cli("dismiss", "INIT-002").returncode, 0)
        result = {"candidates": [{"id": "INIT-002", "strength": "strong", "proposed_ship_date": "2026-12-05", "code_live_date": "2026-12-05",
                                  "flagged": False, "name": ""}]}
        self.assertEqual(ship_detect.merge_open(self.root, result, TODAY), [])

    def test_loose_tickets_are_counted_not_listed_in_the_notice(self):
        state = self.root / "state" / "ship-candidates"
        state.mkdir(parents=True)
        loose = [{"id": f"ABC-{number}", "kind": "ticket", "strength": "strong", "notice": f"ABC-{number}, live Dec 5"} for number in range(1, 40)]
        initiative = {"id": "INIT-001", "kind": "initiative", "strength": "strong", "notice": "INIT-001, live Dec 5"}
        (state / "open.json").write_text(json.dumps({"open": loose + [initiative]}))
        mixed = ship_detect.notice_lines(self.root, TODAY)[0]
        self.assertIn("1 likely ship: INIT-001, live Dec 5.", mixed)
        self.assertIn("Also 39 shipped tickets not tied to an initiative", mixed)
        self.assertNotIn("ABC-1,", mixed)
        (state / "open.json").write_text(json.dumps({"open": loose}))
        only_loose = ship_detect.notice_lines(self.root, TODAY)[0]
        self.assertTrue(only_loose.startswith("39 shipped tickets not tied to an initiative"))
        self.assertNotIn("likely ship", only_loose)

    def test_notice_lines_show_likely_ships_and_due_check_backs(self):
        folder = self.root / "state" / "ship-candidates"
        folder.mkdir(parents=True)
        candidate = {"id": "INIT-001", "name": "", "strength": "strong", "proposed_ship_date": "2026-12-05", "code_live_date": "2026-12-05", "flagged": True}
        weak = dict(candidate, id="INIT-002", strength="weak")
        (folder / "open.json").write_text(json.dumps({"open": [candidate, weak]}), encoding="utf-8")
        (self.root / "state" / "ship-checkbacks.json").write_text(
            json.dumps({"due": [{"initiative": "INIT-009", "ship_date": "2026-11-16"}]}), encoding="utf-8")
        lines = ship_detect.notice_lines(self.root, TODAY)
        self.assertEqual(len(lines), 2)
        self.assertIn("1 likely ship: INIT-001, code live Dec 5, ramp date unknown. Say 'confirm ship INIT-001'", lines[0])
        self.assertNotIn("INIT-002", lines[0])
        self.assertIn("INIT-009 (shipped Nov 16)", lines[1])
        old_root = session_notice.ROOT
        session_notice.ROOT = str(self.root)
        try:
            self.assertIn("1 likely ship: INIT-001", session_notice.notice_line({}))
        finally:
            session_notice.ROOT = old_root

    def test_scheduler_skips_the_check_back_job_when_nothing_is_due(self):
        old_root = run_scheduled.ROOT
        run_scheduled.ROOT = str(self.root)
        try:
            self.assertFalse(run_scheduled.checkback_due())
            (self.root / "state").mkdir(exist_ok=True)
            (self.root / "state" / "ship-checkbacks.json").write_text(json.dumps({"due": [{"initiative": "INIT-001"}]}), encoding="utf-8")
            self.assertTrue(run_scheduled.checkback_due())
        finally:
            run_scheduled.ROOT = old_root
        self.assertIn("ship-detect", run_scheduled.SCRIPT_TASKS)
        self.assertIn("ship-signal-due", run_scheduled.TASKS)


class NoticeWithoutFilesTests(unittest.TestCase):
    def test_an_empty_workspace_adds_nothing_to_the_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ship_detect.notice_lines(tmp, TODAY), [])


if __name__ == "__main__":
    unittest.main()
