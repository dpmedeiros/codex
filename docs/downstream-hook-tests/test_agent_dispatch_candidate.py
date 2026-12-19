"""Check the native V2 spawn matcher without starting a child."""

import os
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input

PRIMARY = "https://github.com/openai/codex/issues/33314#issuecomment-7871493430"
MATCHING = "https://github.com/openai/codex/issues/57539"


class AgentDispatchCandidate(unittest.TestCase):
    def test_native_v2_spawn_matches_canonical_and_legacy_handlers_once(self):
        def respond(_request, index):
            if index != 0:
                return []
            return [call("spawn-reviewer", "spawn_agent", {
                "task_name": "reviewer",
                "agent_type": "explorer",
                "message": "Return a scripted review result.",
            }, namespace="collaboration")]

        binary = os.environ.get("CODEX_TEST_BINARY", "/usr/bin/codex")
        stop = {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": "Exercise the parent matchers without starting a child.",
        }}
        groups = [
            ("PreToolUse", "^spawn_agent$|^Agent$", {}),
            ("PreToolUse", ".*spawn_agent$", stop),
        ]
        config = "\n[features]\nmulti_agent_v2 = true\n"
        with fixture(binary, respond, groups, config) as (app, scratch, _, log, requests):
            parent_id = start_thread(app, scratch)
            app.run_turn(parent_id, [text_input("Dispatch the reviewer fixture.")])

            completions = [event["params"]["run"] for event in app.notifications
                           if event["method"] == "hook/completed"]
            self.assertCountEqual([run["displayOrder"] for run in completions], [0, 1])
            by_order = {run["displayOrder"]: run["status"] for run in completions}
            self.assertEqual(by_order, {0: "completed", 1: "blocked"})

            captured = records(log)
            self.assertEqual([event["tool_use_id"] for event in captured], ["spawn-reviewer"] * 2)
            self.assertEqual([event["tool_name"] for event in captured], ["collaborationspawn_agent"] * 2)
            started_threads = [event["params"]["thread"]["id"] for event in app.notifications
                               if event["method"] == "thread/started"]
            self.assertFalse(set(started_threads) - {parent_id})
            self.assertEqual(len(requests), 2)
