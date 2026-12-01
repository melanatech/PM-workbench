"""Tests for scripts/render_cursor_agents.py (.claude/agents -> .cursor/agents)."""
import json
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

WORKBENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WORKBENCH / "scripts"))
import render_cursor_agents as rca  # noqa: E402

MODELS = {"opus": "editor-opus-id", "sonnet": "editor-sonnet-id", "haiku": "editor-haiku-id", "inherit": "inherit"}
REVIEWER = (
    "---\nname: sample-reviewer\ndescription: Reviews one design. Invoked by /build x.\n"
    "tools: Read\nmodel: sonnet\n---\n\nYou are a reviewer.\n\n## Output\n\nPASS or FAIL.\n"
)
WRITER = "---\nname: sample-writer\ndescription: Writes captures\ntools: Read, Bash, Edit\nmodel: opus\n---\nBody.\n"


def make_root(tmp: Path, agents: dict[str, str]) -> Path:
    (tmp / ".claude" / "agents").mkdir(parents=True)
    (tmp / ".claude" / "workflows").mkdir(parents=True)
    (tmp / ".claude" / "workflows" / "routes.json").write_text(
        json.dumps({"cursor_models": MODELS, "clusters": {}}), encoding="utf-8"
    )
    for name, text in agents.items():
        (tmp / ".claude" / "agents" / name).write_text(text, encoding="utf-8")
    return tmp


def run(root: Path, *extra: str) -> tuple[int, str]:
    buf = StringIO()
    with redirect_stdout(buf):
        code = rca.main(["--root", str(root), *extra])
    return code, buf.getvalue()


class RenderTests(unittest.TestCase):
    def test_model_mapped_body_kept_readonly_set(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d), {"sample-reviewer.md": REVIEWER, "sample-writer.md": WRITER})
            code, _ = run(root)
            self.assertEqual(code, 0)
            out = (root / ".cursor" / "agents" / "sample-reviewer.md").read_text(encoding="utf-8")
            fields, body = rca.split_frontmatter(out)
            self.assertEqual(fields["name"], "sample-reviewer")
            self.assertEqual(fields["model"], "editor-sonnet-id")
            self.assertEqual(fields["readonly"], "true")
            self.assertNotIn("tools", fields)
            self.assertEqual(body, rca.split_frontmatter(REVIEWER)[1])
            writer = rca.split_frontmatter((root / ".cursor" / "agents" / "sample-writer.md").read_text())[0]
            self.assertEqual(writer["model"], "editor-opus-id")
            self.assertNotIn("readonly", writer)

    def test_check_detects_stale_then_passes(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d), {"sample-reviewer.md": REVIEWER})
            self.assertEqual(run(root, "--check")[0], 1)
            run(root)
            self.assertEqual(run(root, "--check")[0], 0)
            (root / ".claude" / "agents" / "sample-reviewer.md").write_text(
                REVIEWER.replace("model: sonnet", "model: haiku"), encoding="utf-8"
            )
            code, out = run(root, "--check")
            self.assertEqual(code, 1)
            self.assertIn("STALE", out)

    def test_hand_written_agent_left_alone_and_orphans_removed(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d), {"sample-reviewer.md": REVIEWER, "sample-writer.md": WRITER})
            run(root)
            own = root / ".cursor" / "agents" / "hand-written.md"
            own.write_text("---\nname: hand-written\nmodel: inherit\n---\nMine.\n", encoding="utf-8")
            (root / ".claude" / "agents" / "sample-writer.md").unlink()
            self.assertIn("ORPHAN", run(root, "--check")[1])
            run(root)
            self.assertFalse((root / ".cursor" / "agents" / "sample-writer.md").exists())
            self.assertEqual(own.read_text(encoding="utf-8"), "---\nname: hand-written\nmodel: inherit\n---\nMine.\n")

    def test_same_name_hand_written_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d), {"sample-reviewer.md": REVIEWER})
            target = root / ".cursor" / "agents" / "sample-reviewer.md"
            target.parent.mkdir(parents=True)
            target.write_text("custom\n", encoding="utf-8")
            code, out = run(root)
            self.assertEqual(code, 1)
            self.assertIn("not generated", out)
            self.assertEqual(target.read_text(encoding="utf-8"), "custom\n")

    def test_unknown_model_is_a_problem(self):
        with tempfile.TemporaryDirectory() as d:
            root = make_root(Path(d), {"x.md": REVIEWER.replace("model: sonnet", "model: gigantic")})
            code, out = run(root)
            self.assertEqual(code, 1)
            self.assertIn("not in routes.json cursor_models", out)

    def test_description_with_colon_is_quoted(self):
        self.assertEqual(rca.yaml_scalar("Plain text, fine."), "Plain text, fine.")
        self.assertEqual(rca.yaml_scalar("Note: quoted"), '"Note: quoted"')


class KitMapTests(unittest.TestCase):
    def test_kit_cursor_models_cover_every_agent_model(self):
        models = rca.load_model_map(WORKBENCH)
        for path in (WORKBENCH / ".claude" / "agents").glob("*.md"):
            tier = rca.split_frontmatter(path.read_text(encoding="utf-8"))[0].get("model", "inherit")
            self.assertIn(tier, models, f"{path.name}: model {tier} has no cursor_models entry")

    def test_kit_cursor_model_ids_look_like_ids(self):
        for tier, model_id in rca.load_model_map(WORKBENCH).items():
            self.assertRegex(model_id, r"^[a-z0-9][a-z0-9.\-\[\]=,]*$", tier)
            self.assertFalse(re.search(r"\s", model_id))


if __name__ == "__main__":
    unittest.main()
