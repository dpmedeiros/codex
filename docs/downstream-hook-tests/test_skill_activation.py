"""Compare explicit skill injection with file inspection on stock Codex."""

import os
from pathlib import Path
import shlex
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input

PRIMARY = "https://github.com/openai/codex/issues/17132#issuecomment-7871493609"
BODY = "Follow the synthetic review instruction R758."
SKILL = "review-fixture"


class SkillActivationStock(unittest.TestCase):
    def test_structured_skill_reaches_provider_without_skill_specific_hook_events(self):
        binary = os.environ.get("CODEX_TEST_BINARY", "/usr/bin/codex")
        groups = [("PreToolUse", ".*", {}), ("PostToolUse", ".*", {})]
        with fixture(binary, lambda _request, _index: [], groups) as (app, scratch, home, log, requests):
            skill = home / "skills" / SKILL / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"---\nname: {SKILL}\ndescription: Synthetic review skill.\n---\n{BODY}\n",
                             encoding="utf-8")
            thread = start_thread(app, scratch)
            app.run_turn(thread, [text_input("Activate the synthetic skill."),
                                  {"type": "skill", "name": SKILL, "path": str(skill)}])
            messages = [item for item in requests[0]["input"] if item["type"] == "message"]
            self.assertTrue(any(BODY in content.get("text", "") for item in messages
                                for content in item["content"]))
            self.assertEqual(records(log), [])

    def test_shell_inspection_only_has_tool_events(self):
        def respond(_request, index):
            if index != 0:
                return []
            return [call("inspect-only", "exec_command", {"cmd": "cat " + shlex.quote(str(skill)), "login": False})]

        binary = os.environ.get("CODEX_TEST_BINARY", "/usr/bin/codex")
        groups = [("PreToolUse", ".*", {}), ("PostToolUse", ".*", {})]
        with fixture(binary, respond, groups) as (app, scratch, home, log, _):
            skill = home / "skills" / SKILL / "SKILL.md"
            skill.parent.mkdir(parents=True)
            skill.write_text(f"---\nname: {SKILL}\ndescription: Synthetic review skill.\n---\n{BODY}\n",
                             encoding="utf-8")
            app.run_turn(start_thread(app, scratch), [text_input("Inspect the file without activating the skill.")])
            captured = records(log)
            self.assertEqual([event["hook_event_name"] for event in captured], ["PreToolUse", "PostToolUse"])
            self.assertIn(BODY, captured[1]["tool_response"])

    def test_shipped_hook_catalog_has_no_skill_lifecycle(self):
        root = Path(__file__).resolve().parents[2]
        schemas = root / "codex-rs" / "hooks" / "schema" / "generated"
        if not schemas.is_dir():
            self.skipTest("Run this source assertion from the downstream checkout.")
        self.assertFalse((schemas / "pre-skill-use.command.input.schema.json").exists())
        self.assertFalse((schemas / "post-skill-use.command.input.schema.json").exists())
