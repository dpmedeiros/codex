"""Exercise per-caller guide evidence on the downstream HTTP patch route."""

import hashlib
import json
import os
import unittest
from unittest import mock

import runtime_fixture
from runtime_fixture import call, fixture, records, text_input
from test_guide_delivery import COMPLETE_CODE, PARTIAL_CODE, PATCH, WRITING


DENIAL = {"hookSpecificOutput": {
    "hookEventName": "PreToolUse", "permissionDecision": "deny",
    "permissionDecisionReason": "Do not apply the synthetic guide evidence fixture.",
}}
CALL = "mixed-patch"


def register_guide(config_dir, guide_id, revision, text):
    contents = text.encode("utf-8")
    path = config_dir / "guides" / f"{guide_id}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(contents)
    return {"id": guide_id, "revision": revision, "path": str(path),
            "sha256": hashlib.sha256(contents).hexdigest()}


def guide_hook_declaration(config_dir, groups, log):
    add_legacy_hooks(config_dir, groups, log)
    path = config_dir / "hooks.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    handler = config["hooks"]["PreToolUse"][0]["hooks"][0]
    handler.update(inputVersion=2, guideRequirements=[
        register_guide(config_dir, "coding", "r2", COMPLETE_CODE),
        register_guide(config_dir, "writing", "r1", WRITING),
    ])
    path.write_text(json.dumps(config), encoding="utf-8")


add_legacy_hooks = runtime_fixture.add_hooks


def respond_with_mixed_patch(request, _index):
    if any(item.get("call_id") == CALL for item in request["input"]):
        return []
    return [call(CALL, "apply_patch", PATCH)]


def request_contains_guide(inputs, role, text):
    return any(
        text in item.get("text", "")
        for message in inputs if message.get("type") == "message" and message.get("role") == role
        for item in message["content"]
    )


class GuideEvidenceCandidate(unittest.TestCase):
    def test_two_receiving_threads_and_unattributed_complete_input(self):
        binary = os.environ.get("CODEX_TEST_BINARY")
        if not binary:
            self.skipTest("Set CODEX_TEST_BINARY to the candidate executable.")
        groups = [("PreToolUse", "apply_patch", DENIAL)]
        cases = (
            (WRITING + "\n" + COMPLETE_CODE, "Propose a mixed patch.", "confirmed"),
            (WRITING + "\n" + PARTIAL_CODE, "Propose a mixed patch.", "absent"),
            (WRITING, COMPLETE_CODE, "unknown"),
        )
        with mock.patch.object(runtime_fixture, "add_hooks", guide_hook_declaration):
            with fixture(binary, respond_with_mixed_patch, groups) as (app, scratch, _home, log, requests):
                send_ids = set()
                for developer, prompt, expected in cases:
                    with self.subTest(coding=expected):
                        start = len(requests)
                        thread = app.request("thread/start", {
                            "cwd": str(scratch), "developerInstructions": developer,
                        })["thread"]["id"]
                        app.run_turn(thread, [text_input(prompt)])
                        inputs = requests[start]["input"]
                        self.assertTrue(request_contains_guide(inputs, "developer", WRITING))
                        self.assertEqual(request_contains_guide(inputs, "developer", COMPLETE_CODE),
                                         expected == "confirmed")
                        self.assertEqual(request_contains_guide(inputs, "user", COMPLETE_CODE),
                                         expected == "unknown")
                        capture = records(log)[-1]
                        self.assert_evidence(capture, thread, expected)
                        send_ids.add(capture["input_ref"]["send_id"])
                self.assertEqual(len(records(log)), len(cases))
                self.assertEqual(len(send_ids), len(cases))
                self.assertFalse((scratch / "src" / "a.rs").exists())
                self.assertFalse((scratch / "docs" / "a.md").exists())

    def assert_evidence(self, capture, thread, coding):
        self.assertEqual(capture["tool_use_id"], CALL)
        self.assertEqual(capture["caller"]["agent_id"], thread)
        self.assertTrue(capture["input_ref"]["request_id"])
        self.assertGreater(capture["input_ref"]["attempt"], 0)
        self.assertEqual(capture["guides"], [
            {"id": "coding", "revision": "r2", "delivery": coding},
            {"id": "writing", "revision": "r1", "delivery": "confirmed"},
        ])
        self.assertEqual(capture["paths"], [
            {"op": "add", "path": "src/a.rs"}, {"op": "add", "path": "docs/a.md"},
        ])
        self.assertIsNone(capture["tool_input"])
        self.assertIsNone(capture["transcript_path"])
        encoded = json.dumps(capture)
        self.assertNotIn(WRITING, encoded)
        self.assertNotIn(COMPLETE_CODE, encoded)
