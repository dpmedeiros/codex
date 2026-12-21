"""Exercise invalid asks and the legacy behavior of unprotected hooks."""

import os
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input
from test_native_approval import PRIMARY

ORIGINAL = "base\n"
CHANGED = "base\nfirst\n"


class NativeApprovalProtection(unittest.TestCase):
    def check_ask(self, reason, enabled, expected_bytes):
        def respond(_request, index):
            if index != 0:
                return []
            arguments = {"cmd": "printf 'first\\n' >> marker.txt", "login": False}
            return [call("checked-action", "exec_command", arguments)]

        binary = os.environ.get("CODEX_TEST_BINARY", "/usr/bin/codex")
        reply = {"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": reason,
        }}
        groups = [("PreToolUse", "Bash", reply)]
        switch_value = "true" if enabled else "false"
        config = f"\n[features]\npre_tool_use_human_approval = {switch_value}\n"
        with fixture(binary, respond, groups, config) as (app, scratch, home, log, _):
            source_path = str(home / "hooks.json")
            inventory = app.request("hooks/list", {"cwds": [str(scratch)]})["data"][0]
            self.assertEqual(inventory["errors"], [])
            handlers = [hook for hook in inventory["hooks"] if hook["sourcePath"] == source_path]
            self.assertEqual(len(handlers), 1)
            self.assertEqual(handlers[0]["trustStatus"], "trusted")

            marker = scratch / "marker.txt"
            marker.write_text(ORIGINAL, encoding="utf-8")
            app.run_turn(start_thread(app, scratch), [text_input("Run the fixed fixture command.")])

            self.assertEqual([event["tool_use_id"] for event in records(log)], ["checked-action"])
            completed = [event["params"]["run"] for event in app.notifications
                         if event["method"] == "hook/completed" and event["params"]["run"]["sourcePath"] == source_path]
            self.assertEqual(len(completed), 1)
            self.assertEqual(completed[0]["executionMode"], "sync")
            self.assertEqual(completed[0]["status"], "failed")
            self.assertEqual(app.pending_approvals, [])
            self.assertEqual(marker.read_bytes(), expected_bytes.encode())

    def test_protected_ask_with_a_numeric_reason_blocks_bash_writes(self):
        self.check_ask(42, enabled=True, expected_bytes=ORIGINAL)

    def test_legacy_handler_with_feature_off_keeps_ordinary_bash_behavior(self):
        for reason in ("Approve this exact test action.", 42):
            with self.subTest(reason=reason):
                self.check_ask(reason, enabled=False, expected_bytes=CHANGED)
