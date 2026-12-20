"""Exercise structured Bash PostToolUse alongside a legacy handler.

Set CODEX_TEST_BIN to a downstream executable and run this module in the same
directory as the frozen stock_outcome_test.py fixture. Both use read-only tool
permissions and a scripted localhost Responses server. The stock CLI is
expected to fail these structured assertions.
"""

import contextlib
import http.server
import json
import os
from pathlib import Path
import queue
import shlex
import subprocess
import tempfile
import threading
import unittest

from stock_outcome_test import AppServer
from stock_outcome_test import CAT
from stock_outcome_test import ScriptedResponses
from stock_outcome_test import TEXT
from stock_outcome_test import TRUNCATED
from stock_outcome_test import fill_script
from stock_outcome_test import sanitise_payload
from stock_outcome_test import shell_result
from stock_outcome_test import write_profile


def capture_handler(log, version=None):
    quoted_log = shlex.quote(str(log))
    handler = {"type": "command", "command": f"cat >> {quoted_log}; printf '\\n' >> {quoted_log}"}
    if version is not None:
        handler["inputVersion"] = version
    return handler


def capture_inventory(app, checkout):
    results = app.request("hooks/list", {"cwds": [str(checkout)]})["data"]
    if len(results) != 1 or results[0]["errors"]:
        raise AssertionError(f"Hook inventory contains unexpected diagnostics: {results}")
    return [hook for hook in results[0]["hooks"] if hook["eventName"] == "postToolUse"]


def trust_both_handlers(profile, executable, checkout, config):
    with contextlib.closing(AppServer(executable, profile, checkout)) as app:
        app.initialize()
        hooks = capture_inventory(app, checkout)
    if len(hooks) != 2 or any(hook["trustStatus"] != "untrusted" for hook in hooks):
        raise AssertionError(f"Expected two distinct untrusted capture hooks: {hooks}")

    with config.open("a", encoding="utf-8") as handle:
        for hook in hooks:
            fingerprint = hook["currentHash"].split("/")
            handle.write(f"\n[hooks.state.{json.dumps(hook['key'])}]\n")
            handle.write(f"trusted_hash = {json.dumps(fingerprint[0])}\n")
            if len(fingerprint) == 2:
                handle.write(f"trusted_content_hash = {json.dumps(fingerprint[1])}\n")


def read_payloads(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


def assert_command_pair(test, payloads):
    succeeded, failed, truncated = payloads
    test.assertEqual((succeeded["tool_response"], failed["tool_response"]), (TEXT, TEXT))
    test.assertEqual((succeeded["tool_input"]["command"], failed["tool_input"]["command"]), (CAT, CAT))
    test.assertLess(len(truncated["tool_response"]), 32768)
    test.assertRegex(truncated["tool_response"].lower(), r"truncat|omitt")


def assert_structured_control(test, payloads):
    succeeded, failed, truncated = [payload["execution"] for payload in payloads]
    for execution, status in ((succeeded, 0), (failed, 1), (truncated, 0)):
        test.assertEqual(execution["state"], "exited")
        test.assertIs(type(execution["exit_code"]), int)
        test.assertEqual(execution["exit_code"], status)
    for execution in (succeeded, failed):
        test.assertIs(execution["response_truncated"], False)
        test.assertIs(execution["collection_truncated"], False)
        test.assertIs(execution["earlier_output"], False)
        test.assertIs(execution["complete"], True)
    test.assertIs(truncated["response_truncated"], True)
    test.assertIs(truncated["collection_truncated"], False)
    test.assertIs(truncated["complete"], False)


class VersionedBashPostToolUseAcceptance(unittest.TestCase):
    def test_downstream_distinguishes_status_and_truncation_with_legacy_handler_present(self):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        with tempfile.TemporaryDirectory(prefix="codex-outcome-candidate-") as directory:
            base = Path(directory).resolve()
            checkout = base / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
            required = checkout / "REQUIRED.md"
            required.touch()
            (checkout / "GUIDE.md").write_text(TEXT, encoding="utf-8")

            legacy_log = base / "legacy.jsonl"
            structured_log = base / "structured.jsonl"
            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedResponses) as server:
                server.script = queue.Queue()
                server.requests = queue.Queue()
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.run_script(base, checkout, required, legacy_log, structured_log, executable, server)
                finally:
                    server.shutdown()

            legacy = read_payloads(legacy_log)
            structured = read_payloads(structured_log)
            for payloads in (legacy, structured):
                self.assertEqual([item["tool_use_id"] for item in payloads], ["success", "failure", "truncated"])
                self.assertTrue(all(item["hook_event_name"] == "PostToolUse" for item in payloads))
                self.assertTrue(all(item["tool_name"] == "Bash" for item in payloads))
                assert_command_pair(self, payloads)

            for prior, new in zip(legacy, structured, strict=True):
                self.assertNotIn("execution", prior)
                self.assertIn("execution", new)
                self.assertEqual({key: new[key] for key in prior}, prior)
            assert_structured_control(self, structured)
            for payload in structured:
                print(json.dumps(sanitise_payload(payload), sort_keys=True))

    def run_script(self, base, checkout, required, legacy_log, structured_log, executable, server):
        profile = base / "profile"
        config = write_profile(profile, legacy_log, server.server_port)
        handlers = [capture_handler(legacy_log), capture_handler(structured_log, version=2)]
        hooks = {"hooks": {"PostToolUse": [{"matcher": "^Bash$", "hooks": handlers}]}}
        (profile / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
        trust_both_handlers(profile, executable, checkout, config)
        with contextlib.closing(AppServer(executable, profile, checkout)) as app:
            app.initialize()
            inventory = capture_inventory(app, checkout)
            self.assertEqual([hook["trustStatus"] for hook in inventory], ["trusted", "trusted"])
            thread = app.request("thread/start", {"cwd": str(checkout)})
            self.assertEqual(thread["sandbox"]["type"], "readOnly")
            self.assertEqual(thread["approvalPolicy"], "never")
            thread_id = thread["thread"]["id"]

            self.assertEqual(shell_result(CAT, checkout), (0, TEXT, ""))
            fill_script(server, 0, "success", CAT, 1000)
            self.assertEqual(app.turn(thread_id, "Read the two guides.")["status"], "completed")
            required.unlink()
            self.assertEqual(shell_result(CAT, checkout), (1, TEXT, ""))
            fill_script(server, 1, "failure", CAT, 1000)
            self.assertEqual(app.turn(thread_id, "Read the two guides again.")["status"], "completed")
            fill_script(server, 2, "truncated", TRUNCATED, 128)
            self.assertEqual(app.turn(thread_id, "Produce a large synthetic line.")["status"], "completed")

        self.assertTrue(server.script.empty())
        self.assertEqual(server.requests.qsize(), 6)


if __name__ == "__main__":
    unittest.main()
