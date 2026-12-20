"""Execute JavaScript through the staged CLI's standalone Code Mode companion."""

import json
import os
from pathlib import Path
import unittest

from runtime_fixture import call, fixture, start_thread, text_input


CALL = "companion-smoke"
EXPECTED = "conocidex-companion-2021"
CONFIG = """
[features]
code_mode = true

[features.code_mode_host]
enabled = true
disable_in_process_fallback = true
"""


def respond(_request, attempt):
    if attempt == 0:
        return [call(CALL, "exec", "text('conocidex-companion-' + (43 * 47));")]
    if attempt == 1:
        return []
    raise AssertionError(f"Unexpected model request {attempt}")


class CodeModeHostSmoke(unittest.TestCase):
    def test_bundled_companion_executes_a_code_mode_cell(self):
        binary = Path(os.environ["CODEX_TEST_BINARY"]).resolve(strict=True)
        companion = binary.with_name("codex-code-mode-host")
        self.assertTrue(companion.is_file() and os.access(companion, os.X_OK), companion)

        with fixture(str(binary), respond, [], CONFIG) as (app, scratch, _home, _log, requests):
            app.run_turn(start_thread(app, scratch), [text_input("Evaluate the fixed Code Mode cell.")])
            self.assertEqual(len(requests), 2)
            self.assertTrue(any(tool.get("name") == "exec" for tool in requests[0]["tools"]))
            outputs = [
                item["output"]
                for item in requests[1]["input"]
                if item.get("call_id") == CALL and item["type"] == "custom_tool_call_output"
            ]
            self.assertEqual(len(outputs), 1)
            self.assertIn(EXPECTED, json.dumps(outputs[0]))


if __name__ == "__main__":
    unittest.main()
