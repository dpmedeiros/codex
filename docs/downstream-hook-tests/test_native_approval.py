"""Stock CLI characterization for conditional human approvals."""

import os
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input

PRIMARY = "https://github.com/openai/codex/issues/28437#issuecomment-7871490260"
ASK = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "ask",
                              "permissionDecisionReason": "Approve this exact test action."}}


class NativeApprovalStock(unittest.TestCase):
    def check_tool(self, tool, arguments, base, expected):
        def respond(_request, index):
            return [call("test-action", tool, arguments)] if index == 0 else []

        binary = os.environ.get("CODEX_TEST_BINARY", "/usr/bin/codex")
        groups = [("PreToolUse", ".*", ASK), ("PermissionRequest", ".*", {})]
        with fixture(binary, respond, groups) as (app, scratch, _home, log, requests):
            marker = scratch / "marker.txt"
            marker.write_text(base, encoding="utf-8")
            app.run_turn(start_thread(app, scratch), [text_input("Run the fixed test action.")])
            captured = records(log)
            self.assertEqual([event["tool_use_id"] for event in captured], ["test-action"])
            self.assertEqual(captured[0]["hook_event_name"], "PreToolUse")
            self.assertEqual(app.pending_approvals, [])
            self.assertEqual(marker.read_text(encoding="utf-8"), expected)
            self.assertGreaterEqual(len(requests), 2)

    def test_stock_ask_warns_and_a_permitted_bash_action_runs(self):
        self.check_tool("exec_command", {"cmd": "printf 'first\\n' >> marker.txt", "login": False},
                        "base\n", "base\nfirst\n")

    def test_stock_ask_warns_and_a_permitted_patch_runs(self):
        patch = "*** Begin Patch\n*** Update File: marker.txt\n@@\n-base\n+first\n*** End Patch"
        self.check_tool("apply_patch", patch, "base\n", "first\n")
