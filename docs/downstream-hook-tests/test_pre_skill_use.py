"""Exercise the downstream local structured skill preflight."""

import json
import os
import shlex
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input


SKILL = "review-fixture"
BODY = "Follow the synthetic review instruction R758."
BLOCK_REASON = "The synthetic review prerequisite is missing."


def install_fixture_skill(home):
    skill = home / "skills" / SKILL / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(
        f"---\nname: {SKILL}\ndescription: Synthetic review skill.\n---\n{BODY}\n",
        encoding="utf-8",
    )
    return skill


def skill_input(skill):
    return {"type": "skill", "name": SKILL, "path": str(skill)}


def activate(app, thread, skill, *, repeat=False):
    inputs = [text_input("Run the selected synthetic review."), skill_input(skill)]
    if repeat:
        inputs.append(skill_input(skill))
    app.run_turn(thread, inputs)


class PreSkillUseCandidate(unittest.TestCase):
    def setUp(self):
        self.binary = os.environ.get("CODEX_TEST_BINARY")
        if not self.binary:
            self.skipTest("Set CODEX_TEST_BINARY to the candidate executable.")

    def test_two_threads_have_distinct_attributed_preflights(self):
        groups = [("PreSkillUse", f"^{SKILL}$", {})]
        with fixture(self.binary, lambda _request, _index: [], groups) as (app, scratch, home, log, requests):
            skill = install_fixture_skill(home)
            threads = [start_thread(app, scratch), start_thread(app, scratch)]
            activate(app, threads[0], skill, repeat=True)
            activate(app, threads[1], skill)
            captured = records(log)
            self.assertEqual(len(captured), 2)
            self.assertEqual([event["caller"]["agent_id"] for event in captured], threads)
            self.assertEqual(len({event["invocation_id"] for event in captured}), 2)
            for event in captured:
                self.assertEqual(event["hook_event_name"], "PreSkillUse")
                self.assertEqual(event["origin"], "structured")
                self.assertEqual(event["skill"]["id"], SKILL)
                self.assertEqual(event["skill"]["source_path"], str(skill.resolve()))

            self.assertEqual(len(requests), 2)
            for request in requests:
                contents = [part.get("text", "") for item in request["input"] if item["type"] == "message"
                            for part in item["content"]]
                self.assertTrue(any(BODY in text for text in contents))

    def test_block_stops_the_turn_before_any_model_request(self):
        groups = [("PreSkillUse", f"^{SKILL}$", {"decision": "block", "reason": BLOCK_REASON})]
        with fixture(self.binary, lambda _request, _index: [], groups) as (app, scratch, home, log, requests):
            skill = install_fixture_skill(home)
            thread = start_thread(app, scratch)
            activate(app, thread, skill)
            captured = records(log)
            self.assertEqual(len(captured), 1)
            self.assertEqual(captured[0]["caller"]["agent_id"], thread)
            self.assertEqual(requests, [])
            self.assertIn(BLOCK_REASON, json.dumps(app.notifications))

    def test_reading_skill_file_has_only_the_tool_post_event(self):
        def inspect_skill(_request, index):
            if index:
                return []
            command = "cat " + shlex.quote(str(skill))
            return [call("inspect-only", "exec_command", {"cmd": command, "login": False})]

        groups = [("PreSkillUse", f"^{SKILL}$", {}), ("PostToolUse", ".*", {})]
        with fixture(self.binary, inspect_skill, groups) as (app, scratch, home, log, _requests):
            skill = install_fixture_skill(home)
            app.run_turn(start_thread(app, scratch), [text_input("Inspect the synthetic skill file.")])
            captured = records(log)
            self.assertEqual([event["hook_event_name"] for event in captured], ["PostToolUse"])
            self.assertIn(BODY, captured[0]["tool_response"])
