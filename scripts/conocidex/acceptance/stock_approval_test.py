"""Characterize stock 0.179.0 PreToolUse ask under normal workspace permissions."""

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
from stock_outcome_test import ScriptedResponses
from stock_outcome_test import final_item
from stock_outcome_test import fill_script
from stock_outcome_test import write_profile


def patch_item(call_id, previous, desired):
    return {
        "type": "custom_tool_call",
        "id": f"ct_{call_id}",
        "call_id": call_id,
        "name": "apply_patch",
        "input": f"*** Begin Patch\n*** Update File: edit.txt\n@@\n-{previous}\n+{desired}\n*** End Patch",
        "status": "completed",
    }


def write_approval_profile(profile, log, port):
    config = write_profile(profile, log, port)
    stock_config = config.read_text(encoding="utf-8")
    config.write_text(stock_config.replace('gpt-5.4', 'gpt-5.5').replace('"never"', '"on-request"').replace('"read-only"', '"workspace-write"'),
                      encoding="utf-8")
    reason = "Fixture needs a person to approve this exact action."
    result = json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "ask", "permissionDecisionReason": reason,
    }})
    log_arg = shlex.quote(str(log))
    command = f"cat >> {log_arg}; printf '\\n' >> {log_arg}; printf '%s\\n' {shlex.quote(result)}"
    definitions = {"hooks": {"PreToolUse": [
        {"matcher": "^(Bash|apply_patch)$", "hooks": [{"type": "command", "command": command}]}
    ]}}
    (profile / "hooks.json").write_text(json.dumps(definitions), encoding="utf-8")
    return config


def find_pre_tool_hook(app, checkout):
    result = app.request("hooks/list", {"cwds": [str(checkout)]})["data"]
    if len(result) != 1 or result[0]["errors"]:
        raise AssertionError(result)
    hooks = [hook for hook in result[0]["hooks"] if hook["eventName"] == "preToolUse"]
    if len(hooks) != 1:
        raise AssertionError(hooks)
    return hooks[0]


def trust_ask_fixture(executable, profile, checkout, config):
    with contextlib.closing(AppServer(executable, profile, checkout)) as app:
        app.initialize()
        hook = find_pre_tool_hook(app, checkout)
    if hook["trustStatus"] != "untrusted":
        raise AssertionError(hook)
    fingerprint = hook["currentHash"].split("/")
    with config.open("a", encoding="utf-8") as handle:
        handle.write(f"\n[hooks.state.{json.dumps(hook['key'])}]\n")
        handle.write(f"trusted_hash = {json.dumps(fingerprint[0])}\n")
        if len(fingerprint) == 2:
            handle.write(f"trusted_content_hash = {json.dumps(fingerprint[1])}\n")


class StockApprovalAcceptance(unittest.TestCase):
    def test_stock_ask_never_creates_approval_and_both_permitted_actions_run(self):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        with tempfile.TemporaryDirectory(prefix="codex-ask-stock-") as directory:
            base = Path(directory).resolve()
            checkout = base / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
            target = checkout / "edit.txt"
            target.write_text("base\n", encoding="utf-8")
            profile = base / "profile"
            log = base / "pre.jsonl"

            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedResponses) as server:
                server.script = queue.Queue()
                server.requests = queue.Queue()
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.run_stock_calls(executable, checkout, profile, log, server)
                finally:
                    server.shutdown()

            payloads = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
            self.assertEqual([(item["tool_name"], item["tool_use_id"]) for item in payloads], [
                ("Bash", "bash-first"), ("Bash", "bash-second"),
                ("apply_patch", "patch-first"), ("apply_patch", "patch-second"),
            ])
            self.assertEqual((checkout / "marker").read_text(encoding="utf-8"), "first\nsecond\n")
            self.assertEqual(target.read_text(encoding="utf-8"), "two\n")
            self.assertTrue(server.script.empty())
            self.assertEqual(server.requests.qsize(), 8)
            print("Both Bash calls and both same-file patches ran without a callback.")

    def run_stock_calls(self, executable, checkout, profile, log, server):
        config = write_approval_profile(profile, log, server.server_port)
        trust_ask_fixture(executable, profile, checkout, config)
        with contextlib.closing(AppServer(executable, profile, checkout)) as app:
            app.initialize()
            self.assertEqual(find_pre_tool_hook(app, checkout)["trustStatus"], "trusted")
            thread = app.request("thread/start", {"cwd": str(checkout)})
            self.assertEqual(thread["approvalPolicy"], "on-request")
            self.assertEqual(thread["sandbox"]["type"], "workspaceWrite")
            thread_id = thread["thread"]["id"]

            for index, line in enumerate(("first", "second")):
                call_id = f"bash-{line}"
                command = "printf '%s\\n' " + line + " >> marker"
                fill_script(server, index, call_id, command, 1000)
                self.assertEqual(app.turn(thread_id, f"Append {line} to the marker.")["status"], "completed")
            self.assertEqual((checkout / "marker").read_text(encoding="utf-8"), "first\nsecond\n")

            for index, (label, previous, desired) in enumerate((("first", "base", "one"), ("second", "one", "two"))):
                call_id = f"patch-{label}"
                server.script.put((4 + index * 2, patch_item(call_id, previous, desired)))
                server.script.put((5 + index * 2, final_item(call_id)))
                self.assertEqual(app.turn(thread_id, f"Change edit.txt to {desired}.")["status"], "completed")
                self.assertEqual((checkout / "edit.txt").read_text(encoding="utf-8"), desired + "\n")


if __name__ == "__main__":
    unittest.main()
