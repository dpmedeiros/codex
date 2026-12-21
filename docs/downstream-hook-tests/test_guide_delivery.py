"""Compare provider input with the pending patch's hook payload."""

import json
import os
import unittest

from runtime_fixture import call, fixture, records, start_thread, text_input

PRIMARY = "https://github.com/openai/codex/issues/69445"
WRITING = "Synthetic writing guide r1. Use short headings. Writing canary 245."
COMPLETE_CODE = "Synthetic coding guide r2. Run tests. Coding canary 217."
PARTIAL_CODE = "Synthetic coding guide r2. Run tests."
PATCH = (
    "*** Begin Patch\n"
    "*** Add File: src/a.rs\n+fn example() {}\n"
    "*** Add File: docs/a.md\n+# Synthetic note\n"
    "*** End Patch"
)


class GuideDeliveryStock(unittest.TestCase):
    def test_patch_hook_cannot_distinguish_complete_and_partial_preloaded_guides(self):
        def respond(_request, index):
            return [call("mixed-patch", "apply_patch", PATCH)] if index == 0 else []

        binary = os.environ.get("CODEX_TEST_BINARY", "/usr/bin/codex")
        denial = {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Keep the guide-delivery characterization read-only.",
        }}
        groups = [("PreToolUse", "apply_patch", denial)]
        for given_guide in (COMPLETE_CODE, PARTIAL_CODE):
            with self.subTest(complete=given_guide == COMPLETE_CODE):
                with fixture(binary, respond, groups) as (app, scratch, _home, log, requests):
                    (scratch / "AGENTS.md").write_text(WRITING + "\n" + given_guide + "\n", encoding="utf-8")
                    app.run_turn(start_thread(app, scratch), [text_input("Request the fixed mixed patch.")])
                    actual_input = json.dumps(requests[0]["input"])
                    captured = records(log)
                    self.assertEqual([event["tool_use_id"] for event in captured], ["mixed-patch"])
                    self.assertIn(WRITING, actual_input)
                    self.assertIn(given_guide, actual_input)
                    self.assertEqual(COMPLETE_CODE in actual_input, given_guide == COMPLETE_CODE)
                    serialized_hook_input = json.dumps(captured[0])
                    self.assertNotIn(WRITING, serialized_hook_input)
                    self.assertNotIn(given_guide, serialized_hook_input)
                    self.assertNotIn("guides", captured[0])
                    self.assertNotIn("input_ref", captured[0])
                    self.assertFalse((scratch / "src" / "a.rs").exists())
                    self.assertFalse((scratch / "docs" / "a.md").exists())
