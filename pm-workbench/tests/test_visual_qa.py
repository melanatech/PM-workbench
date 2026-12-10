#!/usr/bin/env python3
"""Visual QA for anything rendered: the hook, the checkpoint gate, the output kind, and each editor bridge.

The hook (.claude/hooks/check_visual_qa.py) blocks the stop when rendered output changed and no fresh
QA run was looked at. The browser run itself (qa-prototype.mjs) needs Node and Playwright, so these tests
write the QA records it would write.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
HOOK = WORKBENCH / ".claude" / "hooks" / "check_visual_qa.py"
MODULE = WORKBENCH / "scripts" / "visual_qa.py"
BRIDGE = WORKBENCH / "scripts" / "claude_hook_bridge.py"
CHECKPOINT = WORKBENCH / "scripts" / "prototype_checkpoint.py"
sys.path.insert(0, str(WORKBENCH / "scripts"))
import visual_qa as qa  # noqa: E402

COMMAND = 'python3 "$CLAUDE_PROJECT_DIR/.claude/hooks/check_visual_qa.py"'
HOOK_SETTINGS = {"hooks": {
    "PostToolUse": [{"matcher": "Write|Edit|MultiEdit|Read", "hooks": [{"type": "command", "command": COMMAND}]}],
    "Stop": [{"hooks": [{"type": "command", "command": COMMAND}]}],
}}


def make_workspace() -> Path:
    root = Path(tempfile.mkdtemp(prefix="pmwb-vqa-"))
    (root / ".claude" / "hooks").mkdir(parents=True)
    (root / "scripts").mkdir()
    shutil.copy(HOOK, root / ".claude" / "hooks" / "check_visual_qa.py")
    shutil.copy(MODULE, root / "scripts" / "visual_qa.py")
    (root / ".claude" / "settings.json").write_text(json.dumps(HOOK_SETTINGS), encoding="utf-8")
    return root


class HookBase(unittest.TestCase):
    def setUp(self):
        self.root = make_workspace()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.real = Path(os.path.realpath(self.root))

    def fire(self, event, tool=None, tool_input=None, session="s1"):
        payload = {"hook_event_name": event, "session_id": session, "cwd": str(self.root)}
        if tool:
            payload.update(tool_name=tool, tool_input=tool_input or {})
        proc = subprocess.run(
            [sys.executable, str(self.root / ".claude" / "hooks" / "check_visual_qa.py")],
            input=json.dumps(payload), capture_output=True, text=True,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)},
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout) if proc.stdout.strip() else {}

    def edit(self, rel, tool="Write"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<h1>x</h1>\n" if rel.endswith(".html") else "x\n", encoding="utf-8")
        return self.fire("PostToolUse", tool, {"file_path": str(path)})

    def read(self, rel):
        return self.fire("PostToolUse", "Read", {"file_path": str(self.root / rel)})

    def qa_record(self, target, verdict="PASS", finished_at=None, widths=qa.WIDTHS):
        """What qa-prototype.mjs writes: one screenshot per width and state/qa/<name>-<stamp>.json."""
        finished_at = finished_at or time.time()
        name = Path(target).stem
        viewports = []
        for width in widths:
            shot = self.root / "state" / "qa" / f"{name}-{int(finished_at)}" / f"layout-{width}.png"
            shot.parent.mkdir(parents=True, exist_ok=True)
            shot.write_bytes(b"\x89PNG")
            viewports.append({"width": width, "path": shot.relative_to(self.root).as_posix(), "pass": True})
        record = self.root / "state" / "qa" / f"{name}-{int(finished_at)}.json"
        record.write_text(json.dumps({"target": target, "name": name, "verdict": verdict,
                                      "finished_at": finished_at, "viewports": viewports}), encoding="utf-8")
        return [v["path"] for v in viewports]

    def stop(self, session="s1"):
        return self.fire("Stop", session=session)


class Hook(HookBase):
    def test_html_edit_with_no_qa_record_blocks(self):
        self.edit("outputs/q1/board.html")
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("Rendered output changed", out["reason"])
        self.assertIn("qa-prototype.mjs outputs/q1/board.html", out["reason"])
        self.assertIn("1400, 900 and 390", out["reason"])

    def test_passing_record_allows_once_the_screenshots_were_read(self):
        self.edit("outputs/q1/board.html")
        time.sleep(0.05)
        shots = self.qa_record("outputs/q1/board.html")
        blocked = self.stop()
        self.assertEqual(blocked.get("decision"), "block")
        self.assertIn("not opened", blocked["reason"])
        for shot in shots:
            self.read(shot)
        self.assertEqual(self.stop(), {})

    def test_reading_only_one_width_is_not_enough(self):
        self.edit("outputs/q1/board.html")
        time.sleep(0.05)
        shots = self.qa_record("outputs/q1/board.html")
        self.read(shots[0])
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("layout-900.png", out["reason"])
        self.assertIn("layout-390.png", out["reason"])
        self.assertNotIn("layout-1400.png", out["reason"])

    def test_a_screenshot_read_before_the_qa_run_does_not_count(self):
        self.edit("outputs/q1/board.html")
        shots = self.qa_record("outputs/q1/board.html", finished_at=time.time() + 5)
        for shot in shots:
            self.read(shot)  # read now, but the record says the run finished five seconds from now
        self.assertEqual(self.stop().get("decision"), "block")

    def test_a_qa_run_older_than_the_last_edit_does_not_count(self):
        shots = self.qa_record("outputs/q1/board.html", finished_at=time.time() - 60)
        self.edit("outputs/q1/board.html")
        for shot in shots:
            self.read(shot)
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("no QA run since the last edit", out["reason"])

    def test_a_failed_qa_run_blocks_even_when_read(self):
        self.edit("outputs/q1/board.html")
        time.sleep(0.05)
        for shot in self.qa_record("outputs/q1/board.html", verdict="FAIL — see failing checks"):
            self.read(shot)
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("failed", out["reason"])

    def test_text_and_markdown_edits_never_trigger_it(self):
        for rel in ("outputs/q1/notes.md", "drafts/plan.txt", "state/data.json", "outputs/q1/data.csv"):
            self.edit(rel)
        self.assertEqual(self.stop(), {})

    def test_kit_and_test_html_is_not_rendered_output(self):
        self.edit("tests/fixtures/page.html")
        self.edit(".claude/skills/x/template.html")
        self.assertEqual(self.stop(), {})

    def test_a_turn_with_no_edits_is_never_blocked(self):
        self.assertEqual(self.stop(), {})

    def test_prototype_code_edit_targets_the_folder(self):
        self.edit("prototypes/demo/src/App.jsx", tool="Edit")
        out = self.stop()
        self.assertEqual(out.get("decision"), "block")
        self.assertIn("qa-prototype.mjs prototypes/demo", out["reason"])
        time.sleep(0.05)
        for shot in self.qa_record("prototypes/demo"):
            self.read(shot)
        self.assertEqual(self.stop(), {})

    def test_shared_prototype_library_and_qa_output_are_not_targets(self):
        self.edit("prototypes/_shared/src/Drawer.jsx")
        self.edit("prototypes/demo/qa-screenshots/layout-1400.html")
        self.edit("prototypes/demo/node_modules/x/index.js")
        self.assertEqual(self.stop(), {})

    def test_job_card_skip_visual_with_a_reason_allows(self):
        self.edit("outputs/q1/board.html")
        card = self.root / "state" / "job-card.md"
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text("job: fix a typo\nskip-visual: copy-only change inside one heading, no layout change\n", encoding="utf-8")
        self.assertEqual(self.stop(), {})

    def test_skip_visual_without_a_reason_does_not_count(self):
        self.edit("outputs/q1/board.html")
        card = self.root / "state" / "job-card.md"
        card.parent.mkdir(parents=True, exist_ok=True)
        card.write_text("job: x\nskip-visual: none\n", encoding="utf-8")
        self.assertEqual(self.stop().get("decision"), "block")

    def test_two_blocks_then_the_stop_is_allowed(self):
        self.edit("outputs/q1/board.html")
        self.assertEqual(self.stop().get("decision"), "block")
        self.assertEqual(self.stop().get("decision"), "block")
        self.assertEqual(self.stop(), {})
        self.assertEqual(self.stop(), {})  # and the pending edit is cleared

    def test_sessions_do_not_see_each_others_edits(self):
        self.edit("outputs/q1/board.html")
        self.assertEqual(self.stop(session="other"), {})

    def test_missing_module_fails_open(self):
        (self.root / "scripts" / "visual_qa.py").unlink()
        self.assertEqual(self.edit("outputs/q1/board.html"), {})
        self.assertEqual(self.stop(), {})


class Targets(unittest.TestCase):
    def test_target_for(self):
        self.assertEqual(qa.target_for("outputs/a/b/board.html"), "outputs/a/b/board.html")
        self.assertEqual(qa.target_for("prototypes/demo/index.html"), "prototypes/demo")
        self.assertEqual(qa.target_for("prototypes/demo/src/App.jsx"), "prototypes/demo")
        self.assertIsNone(qa.target_for("prototypes/demo/src/data/fixture.json"))
        self.assertIsNone(qa.target_for("outputs/a/readout.md"))
        self.assertIsNone(qa.target_for(".claude/skills/x/template.html"))
        self.assertIsNone(qa.target_for("prototypes/loose.html"))

    def test_a_record_for_a_folder_covers_its_files(self):
        self.assertTrue(qa.covers("outputs/a", "outputs/a/board.html"))
        self.assertTrue(qa.covers("outputs/a/board.html", "outputs/a/board.html"))
        self.assertFalse(qa.covers("outputs/a", "outputs/ab/board.html"))

    def test_prototypes_are_an_output_kind(self):
        sys.path.insert(0, str(WORKBENCH / "scripts"))
        import output_kinds

        root = Path(tempfile.mkdtemp(prefix="pmwb-kinds-"))
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        (root / ".claude").mkdir()
        shutil.copy(WORKBENCH / ".claude" / "output-kinds.json", root / ".claude" / "output-kinds.json")
        for rel in ("prototypes/demo/index.html", "prototypes/demo/src/App.jsx", "prototypes/demo/qa-report.md"):
            kind = output_kinds.classify(root, rel, head="")
            self.assertIsNotNone(kind, rel)
            self.assertEqual(kind.id, "prototype", rel)
            self.assertFalse(kind.has("numbers"), rel)


class Checkpoint(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pmwb-vqa-ckpt-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.proto = self.tmp / "prototypes" / "demo"
        self.proto.mkdir(parents=True)
        self.index = self.proto / "index.html"
        self.index.write_text("<h1>v1</h1>\n", encoding="utf-8")

    def run_script(self, label):
        return subprocess.run([sys.executable, str(CHECKPOINT), "--path", str(self.proto), "--label", label],
                              capture_output=True, text=True)

    def screenshot(self, offset):
        shot = self.proto / "qa-screenshots" / "layout-1400.png"
        shot.parent.mkdir(exist_ok=True)
        shot.write_bytes(b"\x89PNG")
        stamp = self.index.stat().st_mtime + offset
        os.utime(shot, (stamp, stamp))

    def test_after_qa_refused_without_a_screenshot(self):
        result = self.run_script("after-qa")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("no screenshot exists", result.stderr)
        self.assertIn("qa-prototype.mjs prototypes/demo", result.stderr)
        self.assertFalse((self.proto / ".git").exists(), "a refused checkpoint must not commit")

    def test_after_qa_refused_when_the_screenshot_is_older_than_the_source(self):
        self.screenshot(-30)
        result = self.run_script("after-qa")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("older than the newest source", result.stderr)

    def test_after_qa_allowed_with_a_fresh_screenshot(self):
        self.screenshot(+30)
        result = self.run_script("after-qa")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_fresh_qa_record_screenshot_counts(self):
        shot = self.tmp / "state" / "qa" / "demo-1" / "layout-1400.png"
        shot.parent.mkdir(parents=True)
        shot.write_bytes(b"\x89PNG")
        stamp = self.index.stat().st_mtime + 30
        os.utime(shot, (stamp, stamp))
        (self.tmp / "state" / "qa" / "demo-1.json").write_text(json.dumps({
            "target": "prototypes/demo", "finished_at": stamp, "verdict": "PASS",
            "viewports": [{"width": 1400, "path": "state/qa/demo-1/layout-1400.png"}]}), encoding="utf-8")
        self.assertEqual(self.run_script("after-qa").returncode, 0)

    def test_other_labels_are_not_gated(self):
        self.assertEqual(self.run_script("after-scaffold").returncode, 0)

    def test_skip_visual_in_the_job_card_lets_it_through(self):
        (self.tmp / "state").mkdir()
        (self.tmp / "state" / "job-card.md").write_text("skip-visual: renamed a data file; no markup changed\n", encoding="utf-8")
        self.assertEqual(self.run_script("after-qa").returncode, 0)


class Bridges(unittest.TestCase):
    """A fake HTML edit passes through each editor's bridge to check_visual_qa.py (OpenCode is in .opencode/test/bridge.test.mjs)."""

    def setUp(self):
        self.root = make_workspace()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.page = self.root / "outputs" / "q1" / "board.html"
        self.page.parent.mkdir(parents=True)
        self.page.write_text("<h1>x</h1>\n", encoding="utf-8")
        self.env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.root)}

    def bridge(self, mode, payload, entry=None):
        command = [sys.executable, str(entry or BRIDGE), "--mode", mode] if entry is None else [sys.executable, str(entry)]
        proc = subprocess.run(command, input=json.dumps(payload), capture_output=True, text=True, env=self.env)
        return proc

    def edits(self, session):
        state = json.loads((self.root / "state" / "hooks" / "visual-qa.json").read_text(encoding="utf-8"))
        return state["sessions"][session]["edits"]

    def test_cursor_bridge_records_the_edit_and_queues_the_stop_note(self):
        entry = WORKBENCH / ".cursor" / "hooks" / "claude_bridge.py"
        if not entry.is_file():
            self.skipTest("this build has no .cursor/hooks/claude_bridge.py")
        post = {"hook_event_name": "postToolUse", "tool_name": "Write", "conversation_id": "cur1",
                "tool_input": {"path": str(self.page), "contents": "<h1>x</h1>"}}
        self.assertEqual(self.bridge("cursor", post, entry).returncode, 0)
        self.assertIn("outputs/q1/board.html", self.edits("cur1"))
        stop = self.bridge("cursor", {"hook_event_name": "stop", "conversation_id": "cur1", "status": "completed"}, entry)
        self.assertEqual(stop.returncode, 0, stop.stderr)
        status = json.loads((self.root / "state" / "hooks" / "gate-status.json").read_text(encoding="utf-8"))
        notes = " ".join(status["pending_notes"]["cur1"])
        self.assertIn("Rendered output changed", notes)

    def test_cursor_bridge_ignores_a_markdown_edit(self):
        entry = WORKBENCH / ".cursor" / "hooks" / "claude_bridge.py"
        if not entry.is_file():
            self.skipTest("this build has no .cursor/hooks/claude_bridge.py")
        notes = self.root / "outputs" / "q1" / "notes.md"
        post = {"hook_event_name": "postToolUse", "tool_name": "Write", "conversation_id": "cur2",
                "tool_input": {"path": str(notes), "contents": "# notes"}}
        self.assertEqual(self.bridge("cursor", post, entry).returncode, 0)
        self.assertFalse((self.root / "state" / "hooks" / "visual-qa.json").exists())

    def test_codex_bridge_records_an_apply_patch_html_edit_and_blocks_the_stop(self):
        entry = WORKBENCH / ".codex" / "hooks" / "claude_bridge.py"
        patch = "*** Begin Patch\n*** Add File: outputs/q1/board.html\n+<h1>x</h1>\n*** End Patch\n"
        post = {"hook_event_name": "PostToolUse", "tool_name": "apply_patch", "session_id": "cdx1",
                "tool_input": {"patch": patch}}
        self.assertEqual(self.bridge("codex", post, entry).returncode, 0)
        self.assertIn("outputs/q1/board.html", self.edits("cdx1"))
        stop = self.bridge("codex", {"hook_event_name": "Stop", "session_id": "cdx1"}, entry)
        self.assertEqual(stop.returncode, 0, stop.stderr)
        self.assertEqual(json.loads(stop.stdout)["decision"], "block")
        self.assertIn("Rendered output changed", json.loads(stop.stdout)["reason"])

    def test_the_shared_bridge_script_runs_it_in_both_modes(self):
        post = {"hook_event_name": "PostToolUse", "tool_name": "Write", "session_id": "cdx2",
                "tool_input": {"file_path": str(self.page), "content": "<h1>x</h1>"}}
        self.assertEqual(self.bridge("codex", post).returncode, 0)
        self.assertIn("outputs/q1/board.html", self.edits("cdx2"))


class Wiring(unittest.TestCase):
    def test_every_settings_profile_registers_the_hook_for_edits_reads_and_stop(self):
        for name in ("settings.json", "settings.core.json", "settings.full.json"):
            hooks = json.loads((WORKBENCH / ".claude" / name).read_text(encoding="utf-8"))["hooks"]
            post = [g for g in hooks["PostToolUse"] if "check_visual_qa.py" in json.dumps(g)]
            stop = [g for g in hooks["Stop"] if "check_visual_qa.py" in json.dumps(g)]
            self.assertEqual(len(post), 1, name)
            self.assertEqual(len(stop), 1, name)
            for tool in ("Write", "Edit", "MultiEdit", "Read"):
                self.assertIn(tool, post[0]["matcher"].split("|"), f"{name}: {tool}")

    def test_the_standing_rule_is_in_every_rules_file(self):
        line = "Anything rendered gets screenshots at three widths, looked at, before it is called done."
        for rel in ("CLAUDE.md", "AGENTS.md", ".claude/skills/prototype-build/SKILL.md"):
            self.assertIn(line, (WORKBENCH / rel).read_text(encoding="utf-8"), rel)


if __name__ == "__main__":
    unittest.main()
