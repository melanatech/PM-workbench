"""Tests for scripts/check_ide_parity.py: agents and models per editor, fresh-chat status."""
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))
import check_ide_parity  # noqa: E402
import render_cursor_agents  # noqa: E402

AGENT = "---\nname: sample-reviewer\ndescription: Reviews.\ntools: Read\nmodel: sonnet\n---\nBody.\n"
RULE = "---\nalwaysApply: true\n---\nFollow CLAUDE.md. Start Task prompts with `.cursor/hooks/dispatch-block.md`.\n"


def make_root(tmp: Path) -> Path:
    for name in check_ide_parity.ROUTERS:
        for rel in (f".claude/commands/{name}.md", f".cursor/commands/{name}.md",
                    f".codex/prompts/{name}.md", f".github/prompts/{name}.prompt.md"):
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_text("x\n", encoding="utf-8")
    for rel in (".cursor/hooks/stop_gate.py", ".cursor/hooks/before_mcp.py",
                ".codex/hooks/check_external_artifact.py", ".github/copilot-instructions.md"):
        (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp / rel).write_text("x\n", encoding="utf-8")
    (tmp / ".cursor/rules").mkdir(parents=True, exist_ok=True)
    (tmp / ".cursor/rules/workbench.mdc").write_text(RULE, encoding="utf-8")
    (tmp / ".claude/agents").mkdir(parents=True)
    (tmp / ".claude/agents/sample-reviewer.md").write_text(AGENT, encoding="utf-8")
    (tmp / ".codex/agents").mkdir(parents=True)
    (tmp / ".codex/agents/sample-reviewer.toml").write_text('name = "sample-reviewer"\n', encoding="utf-8")
    (tmp / ".claude/workflows").mkdir(parents=True)
    (tmp / ".claude/workflows/routes.json").write_text(
        json.dumps({"cursor_models": {"sonnet": "editor-sonnet-id", "inherit": "inherit"}}), encoding="utf-8"
    )
    return tmp


def run(*argv: str) -> tuple[int, str]:
    buf = StringIO()
    with redirect_stdout(buf):
        code = check_ide_parity.main(list(argv))
    return code, buf.getvalue()


class ParityTests(unittest.TestCase):
    def test_missing_cursor_agent_fails(self):
        with tempfile.TemporaryDirectory() as d:
            code, out = run(str(make_root(Path(d))))
            self.assertEqual(code, 1)
            self.assertIn("cursor agent missing: sample-reviewer", out)

    def test_rendered_agents_pass_files_but_parity_not_proven(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d))
            with redirect_stdout(StringIO()):
                render_cursor_agents.main(["--root", str(root)])
            code, out = run(str(root))
            self.assertEqual(code, 0)
            self.assertIn("FILES PASS", out)
            self.assertIn("NOT RUN", out)
            self.assertIn("PARITY NOT PROVEN", out)
            self.assertEqual(run(str(root), "--strict")[0], 3)

    def test_wrong_cursor_model_fails(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d))
            with redirect_stdout(StringIO()):
                render_cursor_agents.main(["--root", str(root)])
            dst = root / ".cursor/agents/sample-reviewer.md"
            dst.write_text(dst.read_text().replace("editor-sonnet-id", "something-else"), encoding="utf-8")
            code, out = run(str(root))
            self.assertEqual(code, 1)
            self.assertIn("routes.json maps 'sonnet' to 'editor-sonnet-id'", out)

    def test_rule_must_be_always_on(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d))
            (root / ".cursor/rules/workbench.mdc").write_text(RULE.replace("true", "false"), encoding="utf-8")
            self.assertIn("not alwaysApply: true", run(str(root))[1])

    def test_recorded_pass_is_shown(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d))
            res = root / check_ide_parity.RESULTS_PATH
            res.parent.mkdir(parents=True)
            res.write_text(json.dumps({"cursor": {"rules-load": {"result": "pass", "date": "2026-01-01",
                                                                   "evidence": "rule listed"}}}), encoding="utf-8")
            out = run(str(root))[1]
            self.assertRegex(out, r"cursor\s+rules-load\s+PASS 2026-01-01 rule listed")
            self.assertRegex(out, r"cursor\s+ledger-block\s+NOT RUN")


if __name__ == "__main__":
    unittest.main()
