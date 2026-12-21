"""Show what the parent hook receives before a native agent dispatch."""

import os
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input

PRIMARY = "https://github.com/openai/codex/issues/33314#issuecomment-7871493430"


class AgentDispatchStock(unittest.TestCase):
    def test_v2_parent_sees_requested_profile_without_resolved_dispatch_fields(self):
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
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Characterize the parent event without starting a child.",
        }}
        groups = [("PreToolUse", "^spawn_agent$|^Agent$", {}),
                  ("PreToolUse", ".*spawn_agent$", stop)]
        with fixture(binary, respond, groups, "\n[features]\nmulti_agent_v2 = true\n") as (app, scratch, _, log, _):
            app.run_turn(start_thread(app, scratch), [text_input("Dispatch the reviewer fixture.")])
            captured = records(log)
            self.assertEqual(len(captured), 1, captured)
            launch = captured[0]
            self.assertEqual(launch["tool_name"], "collaborationspawn_agent")
            self.assertEqual(launch["tool_use_id"], "spawn-reviewer")
            self.assertEqual(launch["tool_input"]["agent_type"], "explorer")
            self.assertNotIn("agent_id", launch)
            self.assertNotIn("dispatch", launch)
