"""Verify that bypassed hook execution does not convey guide proof."""

from functools import partial
import json
import os
import unittest
from unittest import mock

import runtime_fixture
from runtime_fixture import fixture, records, text_input
from test_guide_evidence import CALL, DENIAL, guide_hook_declaration
from test_guide_evidence import request_contains_guide, respond_with_mixed_patch
from test_guide_delivery import COMPLETE_CODE, WRITING


approve_fixture_hook = runtime_fixture.trust_fixture


def establish_fixture_trust(status, binary, workspace, config_dir, config, expected_count):
    if status == "untrusted":
        return
    approve_fixture_hook(binary, workspace, config_dir, config, expected_count)
    if status == "modified":
        path = config_dir / "hooks.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        document["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 12
        path.write_text(json.dumps(document), encoding="utf-8")


class GuideEvidenceTrustCandidate(unittest.TestCase):
    def test_bypassed_handler_runs_without_guide_evidence(self):
        binary = os.environ.get("CODEX_TEST_BINARY")
        if not binary:
            self.skipTest("Set CODEX_TEST_BINARY to the candidate executable.")
        for status in ("trusted", "untrusted", "modified"):
            with self.subTest(trust_status=status):
                self.check_trust_case(binary, status)

    def check_trust_case(self, binary, status):
        setup_trust = partial(establish_fixture_trust, status)
        groups = [("PreToolUse", "apply_patch", DENIAL)]
        with mock.patch.multiple(runtime_fixture, add_hooks=guide_hook_declaration, trust_fixture=setup_trust):
            with fixture(binary, respond_with_mixed_patch, groups) as (app, scratch, home, log, requests):
                inventory = app.request("hooks/list", {"cwds": [str(scratch)]})["data"][0]
                hooks = [hook for hook in inventory["hooks"] if hook["sourcePath"] == str(home / "hooks.json")]
                self.assertEqual([hook["trustStatus"] for hook in hooks], [status])

                thread = app.request("thread/start", {
                    "cwd": str(scratch), "developerInstructions": WRITING + "\n" + COMPLETE_CODE,
                    "config": {"bypass_hook_trust": status != "trusted"},
                })["thread"]["id"]
                app.run_turn(thread, [text_input("Propose the fixed mixed patch.")])

                inputs = requests[0]["input"]
                self.assertTrue(request_contains_guide(inputs, "developer", WRITING))
                self.assertTrue(request_contains_guide(inputs, "developer", COMPLETE_CODE))
                captured = records(log)
                self.assertEqual([event["tool_use_id"] for event in captured], [CALL])
                self.assertFalse((scratch / "src" / "a.rs").exists())
                self.assertFalse((scratch / "docs" / "a.md").exists())
                self.assert_evidence(captured[0], status)

    def assert_evidence(self, event, status):
        payload = json.dumps(event)
        self.assertNotIn(WRITING, payload)
        self.assertNotIn(COMPLETE_CODE, payload)
        if status == "trusted":
            self.assertEqual(event.get("guides"), [
                {"id": "coding", "revision": "r2", "delivery": "confirmed"},
                {"id": "writing", "revision": "r1", "delivery": "confirmed"},
            ])
            self.assertIn("input_ref", event)
            return
        self.assertFalse("guides" in event or "input_ref" in event,
                         f"{status} hook received evidence through the ordinary execution bypass")
