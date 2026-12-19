"""Two live prompt decisions on the same path using a scripted app-server client."""

import os
import unittest
from unittest.mock import patch

import runtime_fixture
from runtime_fixture import App, call, fixture, start_thread, text_input
from test_native_approval import ASK, PRIMARY


class ApprovalClient(App):
    def __init__(self, binary, workspace, config_dir):
        super().__init__(binary, workspace, config_dir)
        self.marker = workspace / "marker.txt"
        self.approvals = []

    def receive(self):
        while True:
            message = self.messages.get(timeout=25)
            if message is None:
                raise AssertionError("app-server shut down before replying")
            if "method" in message and "id" in message:
                self.answer_approval(message)
                continue
            if "method" in message:
                self.notifications.append(message)
            return message

    def answer_approval(self, message):
        allowed_methods = {"item/commandExecution/requestApproval", "item/fileChange/requestApproval"}
        if message["method"] not in allowed_methods:
            raise AssertionError(f"Unexpected server request {message['method']}")
        if len(self.approvals) >= 2:
            raise AssertionError("Unexpected third approval request")
        decision = "accept" if not self.approvals else "decline"
        self.approvals.append((message, self.marker.read_text(encoding="utf-8")))
        self.send({"id": message["id"], "result": {"decision": decision}})


def patch_body(before, after):
    return f"*** Begin Patch\n*** Update File: marker.txt\n@@\n-{before}\n+{after}\n*** End Patch"


class NativeApprovalCandidate(unittest.TestCase):
    def check_two_actions(self, tool, arguments, after_first, approval_method):
        def respond(_request, index):
            if index >= len(arguments):
                return []
            return [call(f"same-path-{index}", tool, arguments[index])]

        binary = os.environ.get("CODEX_TEST_BINARY", "/usr/bin/codex")
        groups = [("PreToolUse", ".*", ASK)]
        config = "\n[features]\npre_tool_use_human_approval = true\n"
        with (
            patch.object(runtime_fixture, "App", ApprovalClient),
            fixture(binary, respond, groups, config) as (app, scratch, _home, _log, _requests),
        ):
            marker = scratch / "marker.txt"
            marker.write_text("base\n", encoding="utf-8")
            app.run_turn(start_thread(app, scratch), [text_input("Try two fixed changes to the same file.")])

            contents = marker.read_text(encoding="utf-8")
            self.assertEqual(len(app.approvals), 2, f"Expected two fresh approval prompts. Final marker: {contents!r}")
            self.assertEqual([value for _, value in app.approvals], ["base\n", after_first])
            requests = [request for request, _ in app.approvals]
            self.assertEqual([request["method"] for request in requests], [approval_method, approval_method])
            self.assertNotEqual(requests[0]["id"], requests[1]["id"])
            params = [request["params"] for request in requests]
            self.assertEqual([values["itemId"] for values in params], ["same-path-0", "same-path-1"])
            callback_ids = [values["approvalId"] for values in params]
            self.assertEqual(len(set(callback_ids)), 2)
            for values in params:
                self.assertIn(ASK["hookSpecificOutput"]["permissionDecisionReason"], values["reason"])
            self.assertEqual(contents, after_first)

    def test_declined_second_bash_command_leaves_only_first_write(self):
        self.check_two_actions(
            "exec_command",
            [{"cmd": f"printf '{text}\\n' >> marker.txt", "login": False} for text in ("first", "second")],
            "base\nfirst\n",
            "item/commandExecution/requestApproval",
        )

    def test_declined_second_patch_leaves_first_version(self):
        self.check_two_actions(
            "apply_patch",
            [patch_body("base", "first"), patch_body("first", "second")],
            "first\n",
            "item/fileChange/requestApproval",
        )
