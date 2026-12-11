"""Tests for the Cursor project hooks in .cursor/hooks (claim check, worker refile, stop gate, dispatch block)."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import subprocess
import tempfile
import unittest


WORKBENCH = Path(__file__).resolve().parents[1]
KIT_CURSOR = WORKBENCH / ".cursor"
HOOK_EVENTS = {
    "sessionStart", "beforeSubmitPrompt", "preCompact", "beforeShellExecution",
    "afterFileEdit", "stop", "preToolUse", "postToolUse", "subagentStart", "subagentStop",
    "afterAgentResponse", "beforeMCPExecution",
}
FAKE_IDENTITY = {
    "name": "Pat Example",
    "email": "pat@example.com",
    "jira_account_id": "acct-123",
    "username_examples": ["pexample"],
}
SOURCED = "Item 9 has no PRD ticket. JQL `text ~ \"COGS PRD\"` returned 0.\n"


class HookBase(unittest.TestCase):
    identity = FAKE_IDENTITY

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(
            KIT_CURSOR / "hooks", self.root / ".cursor" / "hooks",
            ignore=shutil.ignore_patterns("pm-identity.json", "dispatch-block.md", "__pycache__"),
        )
        shutil.copytree(WORKBENCH / "scripts" / "gates", self.root / "scripts" / "gates",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "outputs" / "daily").mkdir(parents=True)
        if self.identity:
            (self.root / ".claude").mkdir(exist_ok=True)
            (self.root / ".claude" / "identity.json").write_text(json.dumps(self.identity))

    def tearDown(self):
        self._tmp.cleanup()

    def run_hook(self, script, payload):
        payload = {"workspace_roots": [str(self.root)], "cursor_version": "test", **payload}
        p = subprocess.run(
            ["python3", str(self.root / ".cursor" / "hooks" / script)],
            input=json.dumps(payload), capture_output=True, text=True, cwd=self.root,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout or "{}")

    def stop(self, conversation_id):
        return self.run_hook("stop_gate.py", {"hook_event_name": "stop", "conversation_id": conversation_id,
                                              "status": "completed", "loop_count": 0})

    def notes(self, conversation_id):
        """What the agent is handed, as hidden context, at its next tool call."""
        return self.run_hook("post_tool_notes.py", {"hook_event_name": "postToolUse", "conversation_id": conversation_id})

    def queued(self, conversation_id):
        """Stop, then the next tool call: the text the agent gets ('' when there is none). The stop answer itself
        must always be empty, because a followup_message would be posted in the PM's chat."""
        self.assertEqual(self.stop(conversation_id), {})
        return self.notes(conversation_id).get("additional_context", "")

    def worker_stop(self, **kw):
        base = {"hook_event_name": "subagentStop", "subagent_type": "generalPurpose", "subagent_id": "w1",
                "conversation_id": "w1", "parent_conversation_id": "coord", "status": "completed",
                "loop_count": 0, "modified_files": [], "task": "x", "description": "x", "summary": "Done."}
        return self.run_hook("subagent_claims_gate.py", {**base, **kw})


class KitIsGeneric(unittest.TestCase):
    # Names, company, and account ids come from the gitignored terms file via check_kit_generic.
    PERSONAL = re.compile(r"pm-live|/Users/", re.I)

    def test_no_private_terms(self):
        sys.path.insert(0, str(WORKBENCH / "scripts"))
        import check_kit_generic
        self.assertEqual(check_kit_generic.scan(list(KIT_CURSOR.rglob("*"))), [])

    def test_no_person_or_workspace_strings(self):
        for path in KIT_CURSOR.rglob("*"):
            if not path.is_file() or path.name in ("pm-identity.json", "dispatch-block.md") or "__pycache__" in path.parts:
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                self.assertIsNone(self.PERSONAL.search(line), f"{path.relative_to(WORKBENCH)}:{n}: {line.strip()[:120]}")

    def test_identity_files_are_gitignored(self):
        ignored = (WORKBENCH / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".claude/identity.json", ignored)
        self.assertIn(".cursor/hooks/pm-identity.json", ignored)
        self.assertIn(".cursor/hooks/dispatch-block.md", ignored)
        self.assertTrue((KIT_CURSOR / "hooks" / "pm-identity.example.json").is_file())

    def test_hooks_json_names_real_events_and_scripts(self):
        cfg = json.loads((KIT_CURSOR / "hooks.json").read_text(encoding="utf-8"))
        for event, entries in cfg["hooks"].items():
            self.assertIn(event, HOOK_EVENTS)
            for entry in entries:
                self.assertTrue((WORKBENCH / entry["command"]).is_file(), entry["command"])


class DispatchBlock(HookBase):
    TASK = {"description": "d", "prompt": "Run jira-reconcile and list files.", "subagent_type": "generalPurpose"}

    def test_task_prompt_gets_block_with_identity(self):
        wf = self.root / ".claude" / "workflows" / "jira-reconcile.md"
        wf.parent.mkdir(parents=True)
        wf.write_text("# jira-reconcile\n")
        out = self.run_hook("dispatch_inject.py", {"hook_event_name": "preToolUse", "tool_name": "Task",
                                                    "tool_input": self.TASK})
        prompt = out["updated_input"]["prompt"]
        self.assertTrue(prompt.startswith("[WORKBENCH DISPATCH BLOCK"))
        self.assertIn("Pat Example (pat@example.com; Jira accountId acct-123)", prompt)
        self.assertIn("`pexample`", prompt)
        self.assertIn(".claude/workflows/jira-reconcile.md", prompt)
        self.assertTrue(prompt.endswith(self.TASK["prompt"]))
        again = self.run_hook("dispatch_inject.py", {"hook_event_name": "preToolUse", "tool_name": "Task",
                                                      "tool_input": {**self.TASK, "prompt": prompt}})
        self.assertNotIn("updated_input", again)

    def write_brain(self, text):
        brain = self.root / "reference" / "context" / "pm-brain.md"
        brain.parent.mkdir(parents=True, exist_ok=True)
        brain.write_text(text, encoding="utf-8")

    def dispatch(self):
        out = self.run_hook("dispatch_inject.py", {"hook_event_name": "preToolUse", "tool_name": "Task",
                                                    "tool_input": self.TASK})
        return out["updated_input"]["prompt"]

    def test_saved_rules_reach_the_worker_without_anyone_wiring_them(self):
        self.write_brain("## Roadmap rules\n\n- Status is blockers only.\n")
        self.assertIn("Status is blockers only.", self.dispatch())
        self.write_brain("## Roadmap rules\n\n- Status is blockers only.\n- Every card names its owner.\n")
        self.assertIn("Every card names its owner.", self.dispatch())

    def test_dispatch_records_which_rules_version_the_worker_got(self):
        self.write_brain("- One rule.\n")
        self.dispatch()
        rows = [json.loads(l) for l in (self.root / "state" / "hooks" / "hook-log.jsonl").read_text().splitlines()]
        injected = [r for r in rows if r.get("decision") == "inject"]
        self.assertEqual(len(injected[-1]["standing_rules_version"]), 12)

    def test_rendered_block_tells_the_worker_to_read_the_file(self):
        self.write_brain("- One rule.\n")
        subprocess.run(["python3", str(self.root / ".cursor/hooks/dispatch_inject.py"), "--write-block"],
                       capture_output=True, text=True, cwd=self.root, check=True)
        text = (self.root / ".cursor/hooks/dispatch-block.md").read_text()
        self.assertIn("reference/context/pm-brain.md", text)
        self.assertNotIn("settled-facts.md", text)
        self.assertNotIn("One rule.", text)

    def test_other_tools_untouched(self):
        self.assertEqual(self.run_hook("dispatch_inject.py", {"tool_name": "Read", "tool_input": {"path": "x"}}), {})
        wrapped = {"namespace": "cursor", "toolName": "Task", "arguments": self.TASK}
        self.assertEqual(self.run_hook("dispatch_inject.py", {"tool_name": "CallDynamicTool", "tool_input": wrapped}), {})

    def test_write_block(self):
        p = subprocess.run(["python3", str(self.root / ".cursor/hooks/dispatch_inject.py"), "--write-block"],
                           capture_output=True, text=True, cwd=self.root)
        self.assertEqual(p.returncode, 0, p.stderr)
        text = (self.root / ".cursor/hooks/dispatch-block.md").read_text()
        self.assertIn("Pat Example", text)
        self.assertIn("Revision: if you are asked to revise or rewrite", text)
        self.assertNotIn("[REVISION CHECK", text)


class RevisionBrief(HookBase):
    """A rewrite briefed from the previous draft, or from only the latest message, gets a worker-only warning."""

    def dispatch(self, prompt):
        # The override token lets the worker-visible warning path run; the hard denies have their own class.
        out = self.run_hook("dispatch_inject.py", {"hook_event_name": "preToolUse", "tool_name": "Task",
                                                    "tool_input": {"description": "d",
                                                                   "prompt": prompt + " [override: PM approved]",
                                                                   "subagent_type": "generalPurpose"}})
        return out.get("updated_input", {}).get("prompt", "")

    def test_every_block_carries_the_revision_line(self):
        self.assertIn("Take facts only from the source-reading artifacts", self.dispatch("List files."))

    def test_rewrite_from_the_previous_draft_is_warned(self):
        prompt = self.dispatch("Rewrite `outputs/strategy/memo.md` from the previous draft and the ledger. "
                               "The PM said: make it shorter.")
        self.assertIn("[REVISION CHECK", prompt)
        self.assertIn("`outputs/strategy/memo.md`", prompt)
        self.assertIn("source-reading artifacts", prompt)
        self.assertIn("consolidated list of every PM instruction", prompt)
        self.assertTrue(prompt.rstrip().endswith("instead of drafting from the previous version."))

    def test_names_only_what_is_missing(self):
        prompt = self.dispatch("Revise drafts/launch-note.md using `state/x/trace.md` and the plan.")
        self.assertIn("consolidated list of every PM instruction", prompt)
        self.assertNotIn("does not name the source-reading", prompt)

    def test_a_brief_with_sources_and_the_full_feedback_is_not_warned(self):
        prompt = self.dispatch("Revise `outputs/strategy/memo.md`. Facts come from `state/x/trace.md` and the "
                               "extracts. Requirements list (all of the PM's feedback, oldest first): 1. shorter.")
        self.assertNotIn("[REVISION CHECK", prompt)

    def test_no_warning_without_a_rewrite_of_a_draft(self):
        self.assertNotIn("[REVISION CHECK", self.dispatch("Summarize outputs/strategy/memo.md for me."))
        self.assertNotIn("[REVISION CHECK", self.dispatch("Revise the hook in .cursor/hooks/x.py."))
        self.assertNotIn("[REVISION CHECK", self.dispatch(
            "Update the hook tests. Do not touch outputs/reseller-commission/ (another worker is writing there)."))
        self.assertNotIn("[REVISION CHECK", self.dispatch("Read outputs/x/memo.md. Do not rewrite it."))

    def test_warning_is_added_once_when_the_block_is_already_present(self):
        first = self.dispatch("Redo outputs/weekly/update.md.")
        self.assertEqual(first.count("[REVISION CHECK"), 1)
        self.assertEqual(self.dispatch(first), "")
        block_only = self.dispatch("List files.").replace("List files.", "Redo outputs/weekly/update.md.")
        again = self.dispatch(block_only)
        self.assertEqual(again.count("[REVISION CHECK"), 1)
        self.assertEqual(again.count("[WORKBENCH DISPATCH BLOCK"), 1)

    def test_override_allows_with_the_warning(self):
        out = self.run_hook("dispatch_inject.py", {"tool_name": "Task", "tool_input": {
            "prompt": "Rewrite outputs/x/memo.md. [override: PM approved]", "subagent_type": "generalPurpose"}})
        self.assertEqual(out["permission"], "allow")


class ModelBrief(HookBase):
    """A top-tier worker told to do the bulk reading itself gets a worker-only warning to work from a pack."""

    OPUS = "claude-opus-5-5-medium"

    def dispatch(self, prompt, model=OPUS, subagent_type="generalPurpose"):
        tool_input = {"description": "d", "prompt": prompt + " [override: PM approved]",
                      "subagent_type": subagent_type}
        if model:
            tool_input["model"] = model
        out = self.run_hook("dispatch_inject.py", {"hook_event_name": "preToolUse", "tool_name": "Task",
                                                    "tool_input": tool_input})
        self.assertEqual(out.get("permission"), "allow")
        return out.get("updated_input", {}).get("prompt", "")

    def test_every_block_carries_the_model_line(self):
        self.assertIn("Model: an Opus or other top-tier worker never does bulk reading", self.dispatch("List files."))

    def test_bulk_read_on_opus_is_warned(self):
        for brief in ("Read the scripts and the Confluence pages in full, then write the memo.",
                      "Pull the transcripts for this chat and draft the reply.",
                      "Go through ~/.cursor/projects/x/agent-transcripts/abc.jsonl and summarize.",
                      "Check every file under outputs/strategy/ and fix the numbers.",
                      "Use all sources you can find."):
            prompt = self.dispatch(brief)
            self.assertEqual(prompt.count("[MODEL CHECK"), 1, brief)
            self.assertIn("Sonnet-or-cheaper worker", prompt)

    def test_agent_file_model_counts_when_none_is_passed(self):
        agents = self.root / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "final-reviewer.md").write_text("---\nname: final-reviewer\nmodel: opus\n---\nx\n")
        self.assertIn("[MODEL CHECK", self.dispatch("Read the transcript.", model=None, subagent_type="final-reviewer"))

    def test_no_warning_for_cheaper_models_or_small_reads(self):
        self.assertNotIn("[MODEL CHECK", self.dispatch("Read the transcripts in full.", model="claude-sonnet-5-5-medium"))
        self.assertNotIn("[MODEL CHECK", self.dispatch("Read the transcripts in full.", model=None))
        self.assertNotIn("[MODEL CHECK", self.dispatch(
            "First read `.cursor/hooks/dispatch-block.md` in full and follow it. Read the pack in full, then write."))
        self.assertNotIn("[MODEL CHECK", self.dispatch("Write the memo from state/x/pack.md. Do not read the transcripts."))

    def test_warning_is_added_once_when_the_block_is_already_present(self):
        first = self.dispatch("Read the transcripts and write the memo.")
        self.assertEqual(self.dispatch(first), "")
        block_only = self.dispatch("List files.").replace("List files.", "Read the transcripts and write the memo.")
        self.assertEqual(self.dispatch(block_only).count("[MODEL CHECK"), 1)

    def test_both_checks_can_fire_together(self):
        prompt = self.dispatch("Rewrite outputs/strategy/memo.md. Read every file it cites in full.")
        self.assertEqual(prompt.count("[REVISION CHECK"), 1)
        self.assertEqual(prompt.count("[MODEL CHECK"), 1)


class HardDeny(HookBase):
    """The two soft checks deny the Task call back to the coordinator, with the reason."""

    OPUS = "claude-opus-5-5-medium"
    SONNET = "claude-sonnet-5-5-medium"
    MODEL_MSG = ("Denied: top-tier worker asked to bulk-read. Dispatch a Sonnet-or-cheaper reader to write a pack "
                 "under `state/`, then brief the top-tier worker with the pack paths only.")

    def call(self, prompt, model=None, **extra):
        tool_input = {"description": "d", "prompt": prompt, "subagent_type": "generalPurpose", **extra}
        if model:
            tool_input["model"] = model
        return self.run_hook("dispatch_inject.py", {"hook_event_name": "preToolUse", "tool_name": "Task",
                                                    "tool_input": tool_input})

    def touch(self, *rels):
        for rel in rels:
            f = self.root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x\n")

    def log(self):
        path = self.root / "state" / "hooks" / "hook-log.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()]

    def assertDenied(self, out, text=None):
        self.assertEqual(out["permission"], "deny")
        self.assertTrue(out["user_message"].startswith("Blocked a worker brief"))
        self.assertIn("agent_message", out)
        self.assertNotIn("updated_input", out)
        if text:
            self.assertIn(text, out["agent_message"])

    # model
    def test_opus_bulk_read_is_denied_with_the_exact_message(self):
        out = self.call("Read the transcripts in full and write the memo.", model=self.OPUS)
        self.assertDenied(out, self.MODEL_MSG)
        self.assertEqual(out["permission"], "deny")
        print("\nDENY JSON:", json.dumps(out))

    def test_each_bulk_trigger_denies_opus_and_astra(self):
        for model in (self.OPUS, "astra-high"):
            for brief in ("Read the scripts and Confluence pages in full.",
                          "Go through agent-transcripts/abc.jsonl.",
                          "Check every file under outputs/strategy/.",
                          "Use all sources you can find."):
                self.assertDenied(self.call(brief, model=model), self.MODEL_MSG)

    def test_gemini_neon_argon_and_carbon_are_top_tier_for_bulk_reads(self):
        for model in ("gemini-4-carbon-high", "gemini-4-argon-medium", "gemini-4-neon-low"):
            for brief in ("Read the scripts and Confluence pages in full.",
                          "Go through agent-transcripts/abc.jsonl.",
                          "Check every file under outputs/strategy/.",
                          "Use all sources you can find."):
                self.assertDenied(self.call(brief, model=model), self.MODEL_MSG)
            self.assertEqual(self.call("Write the memo from state/x/pack.md.", model=model)["permission"], "allow")

    def test_agent_file_model_denies(self):
        agents = self.root / ".claude" / "agents"
        agents.mkdir(parents=True)
        (agents / "final-reviewer.md").write_text("---\nname: final-reviewer\nmodel: opus\n---\nx\n")
        out = self.call("Read the transcript.", subagent_type="final-reviewer")
        self.assertDenied(out, self.MODEL_MSG)

    def test_model_allows(self):
        self.assertEqual(self.call("Read the transcripts in full.", model=self.SONNET)["permission"], "allow")
        self.assertEqual(self.call("Read the transcripts in full.")["permission"], "allow")
        for brief in ("First read `.cursor/hooks/dispatch-block.md` in full. Write from state/x/writer-pack/pack.md.",
                      "Read reference/context/pm-brain.md in full, then write.",
                      "Read state/x/pack.md in full. Do not read the transcripts."):
            self.assertEqual(self.call(brief, model=self.OPUS)["permission"], "allow", brief)

    # revision
    def test_revision_with_only_keywords_is_denied(self):
        out = self.call("Rewrite outputs/strategy/memo.md from the trace and the requirements list of all the "
                        "PM's feedback, plus the plan.")
        self.assertDenied(out, "existing requirements file")
        self.assertIn("existing source artifact", out["agent_message"])
        self.assertIn("state/<project>/.../requirements.md", out["agent_message"])

    def test_named_but_missing_paths_deny(self):
        out = self.call("Revise outputs/strategy/memo.md using state/p/requirements.md and state/p/trace.md.")
        self.assertDenied(out, "existing requirements file")
        self.assertIn("existing source artifact", out["agent_message"])

    def test_missing_only_the_source_names_only_the_source(self):
        self.touch("state/p/requirements.md")
        out = self.call("Revise outputs/strategy/memo.md using state/p/requirements.md.")
        self.assertDenied(out, "existing source artifact")
        self.assertNotIn("existing requirements file", out["agent_message"])

    def test_missing_only_the_requirements_names_only_those(self):
        self.touch("state/p/trace.md")
        out = self.call("Redo drafts/note.md from state/p/trace.md.")
        self.assertDenied(out, "existing requirements file")
        self.assertNotIn("existing source artifact", out["agent_message"])

    def test_the_draft_and_standing_files_do_not_count_as_sources(self):
        self.touch("outputs/strategy/memo-plan.md", "state/p/requirements.md", "reference/context/settled-facts.md")
        out = self.call("Rewrite outputs/strategy/memo-plan.md per state/p/requirements.md and "
                        "reference/context/settled-facts.md.")
        self.assertDenied(out, "existing source artifact")

    def test_revision_with_existing_files_is_allowed(self):
        self.touch("state/p/2026-12-02/requirements.md", "state/p/2026-12-02/writer-pack/trace.md")
        out = self.call("Rewrite outputs/strategy/memo.md. Requirements: state/p/2026-12-02/requirements.md. "
                        "Sources: state/p/2026-12-02/writer-pack/trace.md.")
        self.assertEqual(out["permission"], "allow")
        self.assertTrue(out["updated_input"]["prompt"].startswith("[WORKBENCH DISPATCH BLOCK"))

    def test_pm_feedback_file_counts_as_requirements(self):
        self.touch("state/p/pm-feedback.md", "state/p/source-notes.md")
        out = self.call("Redraft drafts/a.md from state/p/pm-feedback.md and state/p/source-notes.md.")
        self.assertEqual(out["permission"], "allow")

    def test_revision_without_a_draft_path_or_verb_is_allowed(self):
        for brief in ("Summarize outputs/strategy/memo.md.", "Revise the hook in .cursor/hooks/x.py.",
                      "Write outputs/strategy/new.md from state/p/pack.md."):
            self.assertEqual(self.call(brief)["permission"], "allow", brief)

    # exemptions and override
    def test_do_not_touch_outputs_is_exempt(self):
        out = self.call("Update the hook tests. Do not touch outputs/reseller-commission/ (another worker is "
                        "writing there). Do not rewrite outputs/x/memo.md.")
        self.assertEqual(out["permission"], "allow")

    def test_stop_only_prompts_are_exempt(self):
        out = self.call("Stop. Do not rewrite outputs/x/memo.md; read the transcripts in full later.", model=self.OPUS)
        self.assertEqual(out["permission"], "allow")

    def test_short_status_resume_is_exempt_but_a_rewrite_resume_is_not(self):
        out = self.call("What is your status? Read the transcripts in full if you are not done.", model=self.OPUS,
                        resume="agent-1")
        self.assertEqual(out["permission"], "allow")
        self.assertDenied(self.call("Status: now rewrite outputs/x/memo.md.", resume="agent-1"))
        self.assertDenied(self.call("Read the transcripts in full.", model=self.OPUS))

    def test_override_lets_both_through_and_is_logged(self):
        out = self.call("Rewrite outputs/x/memo.md and read the transcripts in full. [override: PM approved]",
                        model=self.OPUS)
        self.assertEqual(out["permission"], "allow")
        row = [r for r in self.log() if r.get("reason") == "override: PM approved"][-1]
        self.assertEqual(sorted(row["overridden"]), ["model", "revision"])
        self.assertIn("[MODEL CHECK", out["updated_input"]["prompt"])

    def test_every_deny_is_logged(self):
        self.call("Read the transcripts in full.", model=self.OPUS)
        self.call("Rewrite outputs/x/memo.md.")
        denies = [r for r in self.log() if r.get("decision") == "deny"]
        self.assertEqual([r["denied"] for r in denies], [["model"], ["revision"]])

    def test_both_reasons_come_back_together(self):
        out = self.call("Rewrite outputs/x/memo.md. Read every file it cites in full.", model=self.OPUS)
        self.assertDenied(out, self.MODEL_MSG)
        self.assertIn("existing requirements file", out["agent_message"])

    def test_deny_applies_when_the_block_is_already_in_the_prompt(self):
        block = self.run_hook("dispatch_inject.py", {"tool_name": "Task", "tool_input": {
            "prompt": "List files.", "subagent_type": "generalPurpose"}})["updated_input"]["prompt"]
        self.assertDenied(self.call(block + "Rewrite outputs/x/memo.md."))

    def test_the_wrapper_is_denied_but_never_rewritten(self):
        bad = {"description": "d", "prompt": "Rewrite outputs/x/memo.md.", "subagent_type": "generalPurpose"}
        out = self.run_hook("dispatch_inject.py", {"tool_name": "CallDynamicTool", "tool_input": {
            "namespace": "cursor", "toolName": "Task", "arguments": bad}})
        self.assertDenied(out, "existing requirements file")
        ok = {**bad, "prompt": "List files."}
        self.assertEqual(self.run_hook("dispatch_inject.py", {"tool_name": "CallDynamicTool", "tool_input": {
            "namespace": "cursor", "toolName": "Task", "arguments": ok}}), {})


class NoIdentity(HookBase):
    identity = None

    def test_block_asks_for_identity(self):
        out = self.run_hook("dispatch_inject.py", {"tool_name": "Task", "tool_input": DispatchBlock.TASK})
        prompt = out["updated_input"]["prompt"]
        self.assertIn("PM: [NEEDS INPUT: PM name/email].", prompt)
        self.assertIn("your OS username or a cloud account name", prompt)


class OldIdentityLocation(HookBase):
    identity = None

    def test_a_workspace_made_before_the_move_is_still_read(self):
        (self.root / ".cursor" / "hooks" / "pm-identity.json").write_text(json.dumps(FAKE_IDENTITY))
        self.assertEqual(self.worker_stop(summary="Ask the PM (Sam). JQL `text ~ \"COGS\"` returned 0."), {})
        status = json.loads((self.root / "state/hooks/gate-status.json").read_text())
        self.assertTrue(status["sessions"]["coord"]["relay_failures"])


class WorkerClaims(HookBase):
    def test_unsourced_claims_are_filed_not_sent_to_the_chat(self):
        out = self.worker_stop(summary="Item 9 has no PRD. Assigned to Sam Other.")
        self.assertEqual(out, {})
        status = json.loads((self.root / "state/hooks/gate-status.json").read_text())
        self.assertTrue(status["sessions"]["coord"]["relay_failures"])

    def test_sourced_sentence_allows(self):
        self.assertEqual(self.worker_stop(summary=SOURCED), {})

    def test_wrong_pm_is_filed_even_when_sourced(self):
        out = self.worker_stop(summary="Ask the PM (Sam). JQL `text ~ \"COGS\"` returned 0.")
        self.assertEqual(out, {})
        status = json.loads((self.root / "state/hooks/gate-status.json").read_text())
        self.assertTrue(status["sessions"]["coord"]["relay_failures"])

    def test_the_worker_hook_never_returns_a_followup_message(self):
        for loop in (0, 1, 2, 3):
            self.assertEqual(self.worker_stop(loop_count=loop, summary="Item 9 has no PRD."), {})

    def test_no_false_positives(self):
        for text in ["Listed 12 files in outputs/daily.", "No changes needed.",
                     "Owner column is empty for 3 rows.", "There is no ticket key in the title, so I used the summary."]:
            self.assertEqual(self.worker_stop(summary=text), {}, text)

    def test_claim_reaches_coordinator_stop(self):
        self.worker_stop(parent_conversation_id="coord2", child_conversation_id="w9",
                         summary="COGS needs a PRD. Assigned to Sam Other.")
        self.assertIn("worker w9 returned", self.queued("coord2"))
        self.assertEqual(self.queued("unrelated"), "")

    def test_subagent_start_is_log_only(self):
        out = self.run_hook("subagent_start.py", {"hook_event_name": "subagentStart", "subagent_type": "generalPurpose",
                                                  "task": "Update outputs/strategy/x.html with the new table.",
                                                  "parent_conversation_id": "coord", "subagent_id": "w0"})
        self.assertEqual(out, {"permission": "allow"})


class FileClaims(HookBase):
    def edit(self, conversation_id, rel, text):
        (self.root / rel).write_text(text, encoding="utf-8")
        self.run_hook("after_file_edit.py", {"hook_event_name": "afterFileEdit", "conversation_id": conversation_id,
                                             "file_path": str(self.root / rel), "edits": []})

    def test_failing_worker_file_blocks_coordinator(self):
        bad = "outputs/daily/claims-fail.md"
        self.edit("w2", bad, "# Fixture\n\nItem 9 has no PRD. Ticket assigned to Sam Other.\n")
        self.edit("w2", "outputs/daily/claims-pass.md", "# Fixture\n\n" + SOURCED)
        out = self.worker_stop(subagent_id="w2", conversation_id="w2", modified_files=[bad])
        self.assertEqual(out, {})
        self.assertIn(bad, self.queued("coord"))
        status = json.loads((self.root / "state/hooks/gate-status.json").read_text())
        self.assertIn(status["sessions"]["w2"]["artifacts"]["outputs/daily/claims-pass.md"].get("claims"), ("pass", "n/a"))


class DraftReview(HookBase):
    DRAFT = "outputs/weekly/update.md"
    LEDGER = "outputs/weekly/update-number-ledger.md"

    def setUp(self):
        super().setUp()
        (self.root / "scripts").mkdir(exist_ok=True)
        shutil.copy(WORKBENCH / "scripts" / "check_voice.py", self.root / "scripts" / "check_voice.py")
        (self.root / "outputs" / "weekly").mkdir(parents=True)

    def edit(self, rel, text):
        (self.root / rel).write_text(text, encoding="utf-8")
        self.run_hook("after_file_edit.py", {"hook_event_name": "afterFileEdit", "conversation_id": "coord",
                                             "file_path": str(self.root / rel), "edits": []})

    def test_changed_draft_needs_review_until_the_reviewer_runs(self):
        self.edit(self.DRAFT, "# Update\n\nThe dashboard ships in December.\n")
        self.edit(self.LEDGER, "# Ledger\n\n| Number | Source |\n")
        msg = self.queued("coord")
        self.assertIn("draft-reviewer", msg)
        self.assertIn(self.DRAFT, msg)
        self.assertNotIn(self.LEDGER, msg)
        self.assertEqual(self.queued("coord"), "")

        self.worker_stop(subagent_type="draft-reviewer", summary="PASS")
        self.edit(self.DRAFT, "# Update\n\nThe dashboard ships in December.\n")
        self.assertEqual(self.queued("coord"), "")

        # One review per draft per chat: edits that apply its findings do not ask for a second one.
        self.edit(self.DRAFT, "# Update\n\nThe dashboard ships in January.\n")
        self.assertNotIn("draft-reviewer", self.queued("coord"))

    def test_a_different_chat_is_asked_to_review_the_same_draft_again(self):
        self.edit(self.DRAFT, "# Update\n\nThe dashboard ships in December.\n")
        self.assertIn("draft-reviewer", self.queued("coord"))
        self.worker_stop(subagent_type="draft-reviewer", summary="PASS")
        (self.root / self.DRAFT).write_text("# Update\n\nThe dashboard ships in January.\n", encoding="utf-8")
        self.run_hook("after_file_edit.py", {"hook_event_name": "afterFileEdit", "conversation_id": "other",
                                             "file_path": str(self.root / self.DRAFT), "edits": []})
        msg = self.queued("other")
        self.assertIn("draft-reviewer", msg)
        self.assertIn(self.DRAFT, msg)

    def test_general_worker_following_the_reviewer_file_counts(self):
        self.edit(self.DRAFT, "# Update\n\nThe dashboard ships in December.\n")
        self.worker_stop(task="Follow `.claude/agents/draft-reviewer.md` on the draft.", summary="PASS")
        # The review is satisfied; the writing gate (WritingGate) has its own tests.
        self.assertNotIn("draft-reviewer", self.queued("coord"))

    def test_reviewer_result_is_not_sent_back_for_claims(self):
        out = self.worker_stop(subagent_type="draft-reviewer",
                               summary="Line 'Assigned to Sam Other' misses the ask; drop it.")
        self.assertEqual(out, {})


class OutputKinds(HookBase):
    """Gates come from the file's kind (.claude/output-kinds.json), not its folder."""

    def setUp(self):
        super().setUp()
        (self.root / "scripts").mkdir(exist_ok=True)
        (self.root / ".claude").mkdir(exist_ok=True)
        for name in ("output_kinds.py", "check_voice.py"):
            shutil.copy(WORKBENCH / "scripts" / name, self.root / "scripts" / name)
        shutil.copy(WORKBENCH / ".claude" / "output-kinds.json", self.root / ".claude" / "output-kinds.json")
        shutil.copytree(WORKBENCH / ".claude" / "hooks", self.root / ".claude" / "hooks",
                        ignore=shutil.ignore_patterns("__pycache__"))
        rules = self.root / "reference" / "context" / "product-rules.json"
        rules.parent.mkdir(parents=True)
        rules.write_text(json.dumps({"rules": [
            {"id": "widget-quiet", "pattern": r"\bWidget\b.*\blaunch", "message": "Never announce Widget."}]}))
        for folder in ("weekly", "strategy", "external", "analyses"):
            (self.root / "outputs" / folder).mkdir(parents=True, exist_ok=True)

    def edit(self, rel, text, conversation_id="coord"):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.run_hook("after_file_edit.py", {"hook_event_name": "afterFileEdit", "conversation_id": conversation_id,
                                             "file_path": str(path), "edits": []})
        status_file = self.root / "state/hooks/gate-status.json"
        status = json.loads(status_file.read_text()) if status_file.is_file() else {}
        return (status.get("files") or {}).get(rel)

    def test_product_rule_blocks_a_leadership_update(self):
        rec = self.edit("outputs/weekly/2026-01-05-weekly-update.md", "# Update\n\nWidget launched this week.\n")
        self.assertEqual(rec["kind"], "leadership_update")
        self.assertEqual(rec["rules"], "fail")
        self.assertIn("Never announce Widget", self.queued("coord"))

    def test_sidecar_sources_a_person_in_a_leadership_update(self):
        draft = "outputs/weekly/2026-01-05-weekly-update.md"
        rec = self.edit(draft, "# Update\n\nThe review is assigned to Sam Other.\n")
        self.assertEqual(rec["claims"], "fail")
        self.edit("outputs/weekly/2026-01-05-weekly-update-number-ledger.md",
                  "| Claim | Source |\n|---|---|\n| Sam Other owns the review | tracker.md:12 |\n")
        rec = self.edit(draft, "# Update\n\nThe review is assigned to Sam Other.\n")
        self.assertIn(rec["claims"], ("pass", "n/a"))

    def test_inline_kind_still_needs_the_source_in_the_sentence(self):
        self.edit("outputs/analyses/q1-readout-number-ledger.md", "| Sam Other | tracker.md:12 |\n")
        rec = self.edit("outputs/analyses/q1-readout.md", "# Readout\n\nFollow-up assigned to Sam Other.\n")
        self.assertEqual(rec["kind"], "readout")
        self.assertEqual(rec["claims"], "fail")

    def test_prd_numbers_checked_only_when_a_ledger_exists(self):
        rec = self.edit("outputs/prds/widget/prd.md", "# PRD\n\nTarget 45% adoption.\n")
        self.assertEqual(rec["kind"], "prd")
        self.assertEqual(rec["number"], "skipped")
        rec = self.edit("outputs/strategy/2027-strategy.md", "# Strategy\n\nTarget 45% adoption.\n")
        self.assertEqual(rec["number"], "fail")

    def test_error_saved_as_a_result_blocks(self):
        rec = self.edit("outputs/analyses/q1_raw/orders.csv", "date,orders\n2026-01-01,0\n2026-01-02,0\n")
        self.assertEqual(rec["kind"], "query_result")
        self.assertEqual(rec["result"], "fail")
        rec = self.edit("outputs/analyses/q1_raw/orders.csv", "date,orders\n2026-01-01,4\n")
        self.assertEqual(rec["result"], "pass")

    def test_public_cut_rejects_workspace_labels(self):
        rec = self.edit("outputs/external/2026-01-05-roadmap.md", "# Roadmap\n\nPer DEC-042 we ship in Q1.\n")
        self.assertEqual(rec["labels"], "fail")

    def test_working_notes_skip_review_and_numbers(self):
        rec = self.edit("outputs/daily/2026-01-05-notes.md", "# Notes\n\n45 tickets moved.\n")
        self.assertEqual(rec and rec["kind"], "working_notes")
        self.assertEqual(rec["number"], "n/a")
        self.assertNotIn("draft-reviewer", self.queued("coord"))

    def test_stale_copy_gets_no_gates(self):
        self.assertIsNone(self.edit("outputs/strategy/plan.pre-rewrite.md", "# Old\n\nWidget launched.\n"))

    def test_reviewer_marks_only_the_file_it_was_given(self):
        a, b = "outputs/weekly/2026-01-05-weekly-update.md", "outputs/strategy/2027-vision.md"
        self.edit(a, "# Update\n\nShips in March.\n")
        self.edit(b, "# Vision\n\nOne place to see the business.\n")
        self.stop("coord")
        self.worker_stop(subagent_type="draft-reviewer", task=f"Review `{a}`.", summary="PASS")
        status = json.loads((self.root / "state/hooks/gate-status.json").read_text())
        self.assertIn(a, status["draft_reviews"])
        self.assertNotIn(b, status["draft_reviews"])


class QuietStop(HookBase):
    """The PM's chat never shows a message meant for the agent: stop queues, postToolUse delivers hidden context."""

    BAD = "outputs/daily/bad.md"

    def fail(self, conversation_id="q1"):
        (self.root / self.BAD).write_text("# Fixture\n\nItem 9 has no PRD. Ticket assigned to Sam Other.\n")
        self.run_hook("after_file_edit.py", {"hook_event_name": "afterFileEdit", "conversation_id": conversation_id,
                                             "file_path": str(self.root / self.BAD), "edits": []})

    def test_stop_never_returns_a_followup_message(self):
        self.fail()
        for status in ("completed", "aborted", "error"):
            out = self.run_hook("stop_gate.py", {"hook_event_name": "stop", "conversation_id": "q1",
                                                 "status": status, "loop_count": 0})
            self.assertNotIn("followup_message", out)
            self.assertEqual(out, {})

    def test_the_failure_waits_and_is_delivered_once_as_hidden_context(self):
        self.fail()
        self.stop("q1")
        first = self.notes("q1")
        self.assertEqual(list(first), ["additional_context"])
        self.assertIn(self.BAD, first["additional_context"])
        self.assertEqual(self.notes("q1"), {})

    def test_a_note_for_one_chat_is_not_given_to_another(self):
        self.fail("q1")
        self.stop("q1")
        self.assertEqual(self.notes("q2"), {})
        self.assertIn(self.BAD, self.notes("q1")["additional_context"])

    def test_the_same_failure_is_queued_once_per_chat(self):
        self.fail()
        self.assertIn(self.BAD, self.queued("q1"))
        self.assertEqual(self.queued("q1"), "")

    def test_no_failure_means_no_note_and_no_noise(self):
        self.assertEqual(self.stop("quiet"), {})
        self.assertEqual(self.notes("quiet"), {})

    def test_nothing_is_queued_without_a_conversation_id(self):
        self.fail()
        self.assertEqual(self.run_hook("stop_gate.py", {"hook_event_name": "stop", "status": "completed"}), {})
        self.assertEqual(self.notes("q1"), {})

    def test_a_broken_hook_fails_open_and_silent(self):
        for script in ("stop_gate.py", "post_tool_notes.py"):
            p = subprocess.run(["python3", str(self.root / ".cursor" / "hooks" / script)], input="not json{",
                               capture_output=True, text=True, cwd=self.root)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(json.loads(p.stdout or "{}"), {})

    def test_hooks_json_registers_the_delivery_hook_and_no_looping_stop(self):
        cfg = json.loads((KIT_CURSOR / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        self.assertTrue(any(e["command"].endswith("post_tool_notes.py") for e in cfg["postToolUse"]))
        for entry in cfg["stop"]:
            self.assertNotIn("loop_limit", entry)
            self.assertNotIn("failClosed", entry)


class WritingGate(HookBase):
    """A draft a person reads needs the saved rules read first and a voice check on its current bytes."""

    DRAFT = "outputs/weekly/update.md"
    BRAIN = "reference/context/pm-brain.md"
    FACTS = "reference/context/settled-facts.md"  # read at review, so the gate never asks for it

    def setUp(self):
        super().setUp()
        (self.root / "scripts").mkdir(exist_ok=True)
        for name in ("check_voice.py", "voice_check.py"):
            shutil.copy(WORKBENCH / "scripts" / name, self.root / "scripts" / name)
        (self.root / "outputs" / "weekly").mkdir(parents=True)
        (self.root / "reference" / "context").mkdir(parents=True)

    def edit(self, text, rel=None, conv="coord"):
        rel = rel or self.DRAFT
        (self.root / rel).write_text(text, encoding="utf-8")
        self.run_hook("after_file_edit.py", {"hook_event_name": "afterFileEdit", "conversation_id": conv,
                                             "file_path": str(self.root / rel), "edits": []})

    def read(self, rel, conv="coord"):
        return self.run_hook("writing_gate.py", {"hook_event_name": "postToolUse", "conversation_id": conv,
                                                 "tool_name": "Read", "tool_input": {"path": str(self.root / rel)}})

    def pre_write(self, rel=None, conv="coord"):
        return self.run_hook("writing_gate.py", {"hook_event_name": "preToolUse", "conversation_id": conv,
                                                 "tool_name": "Write",
                                                 "tool_input": {"path": str(self.root / (rel or self.DRAFT)),
                                                                "contents": "x"}})

    def voice(self, rel=None, reply='{"pass": true}'):
        env = {**os.environ, "VOICE_CHECK_TEST": "1", "CHECK_VOICE_REPLY": reply}
        return subprocess.run(["python3", str(self.root / "scripts" / "voice_check.py"), "--root", str(self.root),
                               rel or self.DRAFT], capture_output=True, text=True, cwd=self.root, env=env)

    def gate_text(self, conv="coord"):
        return self.queued(conv)

    def test_write_is_denied_until_the_pm_brain_was_read(self):
        out = self.pre_write()
        self.assertEqual(out["permission"], "deny")
        self.assertIn(self.BRAIN, out["agent_message"])
        self.assertNotIn(self.FACTS, out["agent_message"])
        self.read(self.BRAIN)
        self.assertEqual(self.pre_write(), {})

    def test_reads_in_one_chat_do_not_count_for_another(self):
        self.read(self.BRAIN)
        self.assertEqual(self.pre_write(conv="other")["permission"], "deny")

    def test_files_nobody_reads_are_not_gated(self):
        self.assertEqual(self.pre_write("outputs/weekly/update-number-ledger.md"), {})
        self.assertEqual(self.pre_write("state/hooks/x.json"), {})

    def test_denial_gives_way_after_the_limit_so_a_broken_signal_cannot_trap_the_chat(self):
        results = [self.pre_write() for _ in range(5)]
        self.assertEqual([bool(r) for r in results], [True, True, True, False, False])

    def test_stop_names_both_missing_steps(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n")
        msg = self.gate_text()
        self.assertIn("Writing gate", msg)
        self.assertIn(self.BRAIN, msg)
        self.assertNotIn(self.FACTS, msg)
        self.assertIn(f"scripts/voice_check.py {self.DRAFT}", msg)
        self.assertEqual(self.queued("coord").count("Writing gate"), 0)

    def test_passes_with_the_read_and_a_current_voice_check(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n")
        self.read(self.BRAIN)
        done = self.voice()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertNotIn("Writing gate", self.gate_text())

    def test_read_without_voice_check_still_queues_the_voice_step(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n")
        self.read(self.BRAIN)
        msg = self.gate_text()
        self.assertIn("voice_check.py", msg)
        self.assertNotIn(f"read `{self.BRAIN}`", msg)

    def test_a_later_edit_invalidates_the_voice_check(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n")
        self.read(self.BRAIN)
        self.assertEqual(self.voice().returncode, 0)
        self.assertNotIn("Writing gate", self.gate_text())
        self.edit("# Update\n\nThe dashboard ships in January.\n")
        self.assertIn("voice_check.py", self.gate_text())

    def test_after_the_write_the_agent_gets_one_reminder_with_the_command(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n")
        post = {"hook_event_name": "postToolUse", "conversation_id": "coord", "tool_name": "Write",
                "tool_input": {"path": str(self.root / self.DRAFT)}}
        first = self.run_hook("writing_gate.py", post)
        self.assertIn(f"voice_check.py {self.DRAFT}", first["additional_context"])
        self.assertEqual(self.run_hook("writing_gate.py", post), {})

    def test_mechanical_tells_fail_with_exit_one_and_record_no_pass(self):
        self.edit("# Key takeaways\n\nWe built a robust flow. It's not a gap, it's a bet.\n")
        out = self.voice()
        self.assertEqual(out.returncode, 1)
        self.assertIn("banned word: robust", out.stdout)
        self.assertIn("template header", out.stdout)
        self.assertIn("voice_check.py", self.gate_text())

    def test_judge_failure_fails_and_unavailable_is_not_a_pass(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n")
        failed = self.voice(reply='{"pass": false, "notes": [{"quote": "ships", "why": "reads as a memo"}]}')
        self.assertEqual(failed.returncode, 1)
        down = self.voice(reply="not json")
        self.assertEqual(down.returncode, 2)
        self.assertIn("voice_check.py", self.gate_text())

    def test_test_switches_are_refused_outside_tests(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n")
        env = {k: v for k, v in os.environ.items() if k != "VOICE_CHECK_TEST"}
        env["CHECK_VOICE_REPLY"] = '{"pass": true}'
        out = subprocess.run(["python3", str(self.root / "scripts" / "voice_check.py"), "--root", str(self.root),
                              self.DRAFT], capture_output=True, text=True, cwd=self.root, env=env)
        self.assertEqual(out.returncode, 2)
        self.assertIn("refused", out.stdout)

    def test_a_worker_draft_without_the_steps_is_filed_for_the_coordinator(self):
        self.edit("# Update\n\nThe dashboard ships in December.\n", conv="w1")
        self.worker_stop(child_conversation_id="w1", conversation_id="w1")
        msg = self.notes("coord")["additional_context"]
        self.assertIn("Worker w1", msg)
        self.assertIn(f"voice_check.py {self.DRAFT}", msg)

    def test_dispatch_block_carries_the_writing_line(self):
        out = self.run_hook("dispatch_inject.py", {"hook_event_name": "preToolUse", "tool_name": "Task",
                                                   "conversation_id": "coord",
                                                   "tool_input": {"prompt": "Write the brief.", "subagent_type": "generalPurpose"}})
        prompt = out["updated_input"]["prompt"]
        self.assertIn("Writing:", prompt)
        self.assertIn("scripts/voice_check.py", prompt)
        self.assertIn("pm-brain.md", prompt)
        self.assertNotIn("settled-facts.md", prompt)

    def test_hooks_json_wires_the_gate_on_both_tool_events(self):
        cfg = json.loads((KIT_CURSOR / "hooks.json").read_text(encoding="utf-8"))["hooks"]
        for event in ("preToolUse", "postToolUse"):
            self.assertTrue(any(e["command"].endswith("writing_gate.py") for e in cfg[event]), event)

    def test_a_broken_gate_fails_open(self):
        p = subprocess.run(["python3", str(self.root / ".cursor" / "hooks" / "writing_gate.py")], input="not json{",
                           capture_output=True, text=True, cwd=self.root)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout or "{}"), {})


class ReplyLinks(HookBase):
    def reply(self, text, conv="links"):
        self.run_hook("relay_claims_check.py", {"hook_event_name": "afterAgentResponse", "conversation_id": conv,
                                                "generation_id": "g", "text": text})

    def setUp(self):
        super().setUp()
        (self.root / "outputs" / "weekly").mkdir(parents=True)
        (self.root / "outputs" / "weekly" / "update.md").write_text("# x\n")

    def test_a_bare_output_path_is_sent_back_for_a_link(self):
        self.reply("Saved to outputs/weekly/update.md.")
        self.assertIn("outputs/weekly/update.md", self.notes("links")["additional_context"])

    def test_a_markdown_link_is_fine(self):
        self.reply("Saved: [update](outputs/weekly/update.md).")
        self.assertEqual(self.notes("links"), {})

    def test_a_path_that_does_not_exist_is_ignored(self):
        self.reply("Saved to outputs/weekly/missing.md.")
        self.assertEqual(self.notes("links"), {})


class RelayRecorder(HookBase):
    def test_unsourced_relay_blocks_next_stop(self):
        self.run_hook("relay_claims_check.py", {"hook_event_name": "afterAgentResponse", "conversation_id": "relay",
                                                "generation_id": "g1", "text": "Needs a PRD: COGS. Assigned to Sam Other."})
        self.assertIn("earlier reply", self.queued("relay"))


class ClaimFalsePositives(unittest.TestCase):
    """2026-11-05 and 11-07: the claims check failed working files over Jira assignees and 'no PRD', then looped."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("gates_common_for_claims", WORKBENCH / "scripts" / "gates" / "common.py")
        self.g = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.g)
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(WORKBENCH / ".claude", self.root / ".claude", ignore=shutil.ignore_patterns("settings*.json"))
        (self.root / "scripts").mkdir(exist_ok=True)
        shutil.copy(WORKBENCH / "scripts" / "output_kinds.py", self.root / "scripts")

    def tearDown(self):
        self._tmp.cleanup()

    def check(self, rel, text):
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        scope = self.g.gate_scope(self.root, rel)
        return self.g.run_claims_check(self.root, p, scope["claims"], {})[0] if scope["claims"] != "off" else "off"

    def test_an_assignee_on_a_jira_line_is_sourced_by_the_key(self):
        self.assertEqual(self.check("drafts/jira-tickets.md", "PROJ-12 Assigned to Dana for the backend\n"), "pass")
        self.assertEqual(self.check("drafts/jira-tickets.md", "Assigned to Dana for the backend\n"), "fail")

    def test_change_lists_and_todo_drafts_skip_the_claims_check(self):
        self.assertEqual(self.check("outputs/x/CHANGE-LIST.md", "Assigned to Dana. Item 4 has no PRD yet.\n"), "off")
        self.assertEqual(self.check("outputs/todo-drafts/TODO-1.md", "Assigned to Dana.\n"), "off")

    def test_no_prd_in_a_working_file_is_not_a_claim(self):
        self.assertIn(self.check("outputs/daily/2026-01-05-notes.md", "Item 4 has no PRD yet.\n"), ("n/a", "pass"))


class ClaudeBridgeInCursor(unittest.TestCase):
    """Verify `.cursor/hooks/claude_bridge.py` and `.codex/hooks/claude_bridge.py` run all Claude gates."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        shutil.copytree(WORKBENCH / ".claude", self.root / ".claude", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(
            WORKBENCH / ".cursor",
            self.root / ".cursor",
            ignore=shutil.ignore_patterns("pm-identity.json", "dispatch-block.md", "__pycache__"),
        )
        shutil.copytree(WORKBENCH / ".codex", self.root / ".codex", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(WORKBENCH / ".opencode", self.root / ".opencode", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(WORKBENCH / ".github", self.root / ".github", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(WORKBENCH / "scripts", self.root / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "drafts").mkdir(parents=True, exist_ok=True)
        (self.root / "state").mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def run_cursor_bridge(self, payload, expect_rc=0):
        full = {"workspace_roots": [str(self.root)], "cursor_version": "2.0", "conversation_id": "c-test", **payload}
        proc = subprocess.run(
            [sys.executable, str(self.root / ".cursor" / "hooks" / "claude_bridge.py")],
            input=json.dumps(full),
            capture_output=True,
            text=True,
            cwd=self.root,
        )
        self.assertEqual(proc.returncode, expect_rc, proc.stderr)
        return json.loads(proc.stdout or "{}"), proc.stderr

    def run_codex_bridge(self, payload, expect_rc=0):
        full = {"cwd": str(self.root), "session_id": "cx-test", **payload}
        proc = subprocess.run(
            [sys.executable, str(self.root / ".codex" / "hooks" / "claude_bridge.py")],
            input=json.dumps(full),
            capture_output=True,
            text=True,
            cwd=self.root,
        )
        self.assertEqual(proc.returncode, expect_rc, proc.stderr)
        return (json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {}), proc.stderr

    def test_cursor_write_to_drafts_is_denied_without_job_card(self):
        out, _ = self.run_cursor_bridge(
            {
                "hook_event_name": "preToolUse",
                "tool_name": "Write",
                "tool_input": {"path": str(self.root / "drafts" / "plan.md"), "contents": "# Plan\n" + "word " * 200},
            }
        )
        self.assertEqual(out.get("permission"), "deny")
        self.assertIn("JOB CARD BLOCKED in drafts/plan.md", out.get("agent_message", ""))

    def test_cursor_task_model_routing_enforced_and_cursor_slugs_mapped(self):
        unrouted, _ = self.run_cursor_bridge(
            {
                "hook_event_name": "preToolUse",
                "tool_name": "Task",
                "tool_input": {"subagent_type": "generalPurpose", "description": "work", "prompt": "do work"},
            }
        )
        self.assertEqual(unrouted.get("permission"), "deny")
        self.assertIn("MODEL ROUTING", unrouted.get("agent_message", ""))

        astra_blocked, _ = self.run_cursor_bridge(
            {
                "conversation_id": "c-astra",
                "hook_event_name": "preToolUse",
                "tool_name": "Task",
                "tool_input": {
                    "subagent_type": "generalPurpose",
                    "model": "gpt-5.6-astra-high",
                    "description": "heavy",
                    "prompt": "Task class: architecture\ndo work",
                },
            }
        )
        self.assertEqual(astra_blocked.get("permission"), "deny")
        self.assertIn("Opus reason", astra_blocked.get("agent_message", ""))

        luna_ok, _ = self.run_cursor_bridge(
            {
                "conversation_id": "c-luna",
                "hook_event_name": "preToolUse",
                "tool_name": "Task",
                "tool_input": {
                    "subagent_type": "generalPurpose",
                    "model": "gpt-5.6-luna-high",
                    "description": "quick read",
                    "prompt": "Task class: read\nread one file",
                },
            }
        )
        self.assertNotEqual(luna_ok.get("permission"), "deny")

        explore_ok, _ = self.run_cursor_bridge(
            {
                "hook_event_name": "preToolUse",
                "tool_name": "Task",
                "tool_input": {"subagent_type": "explore", "description": "find files", "prompt": "find hooks"},
            }
        )
        self.assertNotEqual(explore_ok.get("permission"), "deny")

    def test_call_dynamic_tool_external_mcp_asks_and_task_wrapper_skips(self):
        mcp_ask, _ = self.run_cursor_bridge(
            {
                "hook_event_name": "preToolUse",
                "tool_name": "CallDynamicTool",
                "tool_input": {
                    "namespace": "plugin-atlassian-atlassian",
                    "toolName": "createJiraIssue",
                    "arguments": {"projectKey": "TEST", "summary": "Demo"},
                },
            }
        )
        self.assertEqual(mcp_ask.get("permission"), "ask")

        wrapper_skip, _ = self.run_cursor_bridge(
            {
                "hook_event_name": "preToolUse",
                "tool_name": "CallDynamicTool",
                "tool_input": {
                    "namespace": "cursor",
                    "toolName": "Task",
                    "arguments": {"subagent_type": "generalPurpose", "prompt": "no model yet"},
                },
            }
        )
        self.assertEqual(wrapper_skip, {})

    def test_future_claude_hook_automatically_ports_to_cursor_and_codex(self):
        future_hook = self.root / ".claude" / "hooks" / "future_custom_gate.py"
        future_hook.write_text(
            "#!/usr/bin/env python3\n"
            "import json, sys\n"
            "d = json.load(sys.stdin)\n"
            "p = (d.get('tool_input') or {}).get('file_path') or ''\n"
            "if p.endswith('forbidden.md'):\n"
            "    sys.stderr.write('FUTURE GATE BLOCKED forbidden.md\\n')\n"
            "    sys.exit(2)\n"
        )
        settings_path = self.root / ".claude" / "settings.json"
        cfg = json.loads(settings_path.read_text(encoding="utf-8"))
        cfg["hooks"]["PreToolUse"].insert(
            0,
            {
                "matcher": "Write|Edit",
                "hooks": [{"type": "command", "command": "python3 .claude/hooks/future_custom_gate.py"}],
            },
        )
        settings_path.write_text(json.dumps(cfg, indent=2))

        c_out, _ = self.run_cursor_bridge(
            {
                "hook_event_name": "preToolUse",
                "tool_name": "StrReplace",
                "tool_input": {"path": str(self.root / "forbidden.md"), "old_string": "a", "new_string": "b"},
            }
        )
        self.assertEqual(c_out.get("permission"), "deny")
        self.assertIn("FUTURE GATE BLOCKED forbidden.md", c_out.get("agent_message", ""))

        _, cx_err = self.run_codex_bridge(
            {
                "hook_event_name": "PreToolUse",
                "tool_name": "apply_patch",
                "tool_input": {"patch": "*** Begin Patch\n*** Add File: forbidden.md\n+hello\n*** End Patch\n"},
            },
            expect_rc=2,
        )
        self.assertIn("FUTURE GATE BLOCKED forbidden.md", cx_err)

    def test_ide_parity_catches_unwired_claude_hook_or_missing_bridge(self):
        sys.path.insert(0, str(WORKBENCH / "scripts"))
        import check_ide_parity

        self.assertEqual(check_ide_parity.hook_parity_problems(WORKBENCH), [])
        self.assertEqual(check_ide_parity.rule_problems(WORKBENCH), [])

        orphan = self.root / ".claude" / "hooks" / "claude_only_orphan.py"
        orphan.write_text("#!/usr/bin/env python3\n")
        issues = check_ide_parity.hook_parity_problems(self.root)
        self.assertTrue(any("claude_only_orphan.py" in i for i in issues), issues)
        orphan.unlink()

        c_hooks = json.loads((self.root / ".cursor" / "hooks.json").read_text(encoding="utf-8"))
        c_hooks["hooks"]["preToolUse"] = [
            e for e in c_hooks["hooks"]["preToolUse"] if "claude_bridge.py" not in e.get("command", "")
        ]
        (self.root / ".cursor" / "hooks.json").write_text(json.dumps(c_hooks))
        issues2 = check_ide_parity.hook_parity_problems(self.root)
        self.assertTrue(any("preToolUse" in i and "claude_bridge.py" in i for i in issues2), issues2)

    def test_before_shell_blocks_gated_folder_writes_and_allows_reads(self):
        def run_shell_hook(cmd):
            payload = {
                "hook_event_name": "beforeShellExecution",
                "workspace_roots": [str(self.root)],
                "cwd": str(self.root),
                "command": cmd,
            }
            proc = subprocess.run(
                [sys.executable, str(self.root / ".cursor" / "hooks" / "before_shell.py")],
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                cwd=self.root,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout or "{}")

        for blocked_cmd in (
            "echo '# bypass' > drafts/plan.md",
            "cat notes.txt | tee outputs/strategy/roadmap.md",
            "sed -i '' 's/a/b/' roadmap/q4.md",
            "cp /tmp/x.md drafts/new.md",
            "python3 -c \"open('drafts/plan.md', 'w').write('x')\"",
        ):
            res = run_shell_hook(blocked_cmd)
            self.assertEqual(res.get("permission"), "deny", blocked_cmd)
            self.assertIn("Write", res.get("agent_message", ""), blocked_cmd)

        for allowed_cmd in (
            "python3 scripts/voice_check.py drafts/plan.md 2>&1",
            "python3 scripts/check_design_preserved.py outputs/strategy/board.html --git HEAD",
            "git diff drafts/plan.md",
            "ls -la drafts/ outputs/strategy/",
            "echo ok > state/tmp.txt",
            "echo ok > outputs/usage/2026-12-04-note.md",
        ):
            res = run_shell_hook(allowed_cmd)
            self.assertEqual(res, {}, allowed_cmd)


if __name__ == "__main__":
    unittest.main()
