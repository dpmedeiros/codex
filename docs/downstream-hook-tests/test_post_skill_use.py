"""Exercise PostSkillUse for accepted structured local activations."""

import os
import shlex
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input
from test_pre_skill_use import BODY, SKILL, activate, install_fixture_skill


SKILL_HOOKS = [("PreSkillUse", f"^{SKILL}$", {}), ("PostSkillUse", f"^{SKILL}$", {})]


def request_has_skill_body(request):
    return any(
        BODY in part.get("text", "")
        for item in request["input"] if item["type"] == "message"
        for part in item["content"]
    )


class PostSkillUseCandidate(unittest.TestCase):
    def setUp(self):
        self.binary = os.environ.get("CODEX_TEST_BINARY")
        if not self.binary:
            self.skipTest("Set CODEX_TEST_BINARY to the candidate executable.")

    def test_accepted_skill_reports_one_paired_injection_before_model_response(self):
        timeline = []

        def respond(request, _index):
            timeline.append((records(log), request_has_skill_body(request)))
            return []

        with fixture(self.binary, respond, SKILL_HOOKS) as (app, scratch, home, log, requests):
            skill = install_fixture_skill(home)
            thread = start_thread(app, scratch)
            activate(app, thread, skill, repeat=True)
            self.assertEqual(len(requests), 1)
            self.assertEqual(len(timeline), 1)
            captured, committed_skill_fragment = timeline[0]
            self.assertTrue(committed_skill_fragment)
            self.assertEqual(records(log), captured,
                             "completion must be established before the scripted model responds")
            self.assertEqual([event["hook_event_name"] for event in captured], ["PreSkillUse", "PostSkillUse"])

            pre, post = captured
            self.assertTrue(pre["invocation_id"])
            for field in ("invocation_id", "turn_id", "caller", "origin"):
                self.assertEqual(post[field], pre[field])
            self.assertEqual(post["caller"]["agent_id"], thread)
            self.assertEqual(post["skill"]["id"], SKILL)
            self.assertEqual(post["status"], "injected")

    def test_inspecting_the_skill_file_emits_tool_result_without_lifecycle_events(self):
        def respond(_request, index):
            if index:
                return []
            command = "cat " + shlex.quote(str(skill))
            return [call("read-skill-file", "exec_command", {"cmd": command, "login": False})]

        groups = [*SKILL_HOOKS, ("PostToolUse", ".*", {})]
        with fixture(self.binary, respond, groups) as (app, scratch, home, log, requests):
            skill = install_fixture_skill(home)
            app.run_turn(start_thread(app, scratch), [text_input("Inspect the synthetic skill file.")])
            self.assertFalse(request_has_skill_body(requests[0]))
            captured = records(log)
            self.assertEqual([event["hook_event_name"] for event in captured], ["PostToolUse"])
            self.assertEqual(captured[0]["tool_use_id"], "read-skill-file")
            self.assertIn(BODY, captured[0]["tool_response"])
