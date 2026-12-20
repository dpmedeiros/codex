"""Verify ordinary tool calls and sandbox enforcement with stock and candidate executables."""

import os
import unittest

from runtime_fixture import call, fixture, text_input


def respond(_request, attempt):
    if attempt == 0:
        return [call("shell", "exec_command", {"cmd": "printf 'shell ran\\n' > marker.txt", "login": False})]
    if attempt == 1:
        patch = "*** Begin Patch\n*** Add File: document.md\n+ordinary patch\n*** End Patch"
        return [call("patch", "apply_patch", patch)]
    if attempt == 2:
        return []
    raise AssertionError(f"Unexpected model request {attempt}")


class OrdinaryRuntime(unittest.TestCase):
    def test_ordinary_shell_and_patch_preserve_sandbox_boundaries(self):
        binary = os.environ["CODEX_TEST_BINARY"]
        cases = (
            ("workspace-write", "workspaceWrite", "shell ran\n", True),
            ("read-only", "readOnly", "original\n", False),
        )
        for sandbox, expected_policy, marker_contents, patch_written in cases:
            with self.subTest(sandbox=sandbox):
                self.check_writes(binary, sandbox, expected_policy, marker_contents, patch_written)

    def check_writes(self, binary, sandbox, expected_policy, marker_contents, patch_written):
        with fixture(binary, respond, []) as (app, scratch, _home, _log, requests):
            marker = scratch / "marker.txt"
            document = scratch / "document.md"
            marker.write_text("original\n", encoding="utf-8")
            snapshot = app.request("thread/start", {
                "cwd": str(scratch), "sandbox": sandbox, "approvalPolicy": "never",
            })
            self.assertEqual(snapshot["sandbox"]["type"], expected_policy)
            self.assertEqual(snapshot["approvalPolicy"], "never")
            app.run_turn(snapshot["thread"]["id"], [text_input("Run the two ordinary tool calls.")])

            self.assertEqual(len(requests), 3)
            for request, call_id in zip(requests[1:], ("shell", "patch"), strict=True):
                outputs = [item for item in request["input"] if item.get("call_id") == call_id
                           and item["type"] in ("function_call_output", "custom_tool_call_output")]
                self.assertEqual(len(outputs), 1, call_id)
            self.assertEqual(marker.read_text(encoding="utf-8"), marker_contents)
            self.assertEqual(document.exists(), patch_written)
            if patch_written:
                self.assertEqual(document.read_text(encoding="utf-8"), "ordinary patch\n")


if __name__ == "__main__":
    unittest.main()
