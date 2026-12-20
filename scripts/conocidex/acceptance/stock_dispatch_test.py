"""Capture the tool name used by stock Codex for a V2 native spawn."""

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
from stock_outcome_test import write_profile


def spawn_item():
    return {
        "type": "function_call", "id": "fc_spawn", "call_id": "spawn",
        "namespace": "collaboration", "name": "spawn_agent", "status": "completed",
        "arguments": json.dumps({"task_name": "fixture", "message": "Return a synthetic result."}),
    }


def dispatch_hooks_config(base):
    hooks = []
    for label, matcher in (("canonical", "^(spawn_agent|Agent)$"), ("suffix", "spawn_agent$")):
        log = shlex.quote(str(base / f"{label}.jsonl"))
        deny = json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Fixture stops the spawn before child creation.",
        }})
        command = f"cat >> {log}; printf '\\n' >> {log}; printf '%s\\n' {shlex.quote(deny)}"
        hooks.append({"matcher": matcher, "hooks": [{"type": "command", "command": command}]})
    return {"hooks": {"PreToolUse": hooks}}


def dispatch_hooks(app, checkout):
    result = app.request("hooks/list", {"cwds": [str(checkout)]})["data"]
    if len(result) != 1 or result[0]["errors"]:
        raise AssertionError(result)
    return [hook for hook in result[0]["hooks"] if hook["eventName"] == "preToolUse"]


def register_fixture_trust(executable, profile, checkout, config):
    with contextlib.closing(AppServer(executable, profile, checkout)) as app:
        app.initialize()
        hooks = dispatch_hooks(app, checkout)
    if len(hooks) != 2 or any(hook["trustStatus"] != "untrusted" for hook in hooks):
        raise AssertionError(hooks)
    with config.open("a", encoding="utf-8") as handle:
        for hook in hooks:
            fingerprint = hook["currentHash"].split("/")
            handle.write(f"\n[hooks.state.{json.dumps(hook['key'])}]\ntrusted_hash = {json.dumps(fingerprint[0])}\n")
            if len(fingerprint) == 2:
                handle.write(f"trusted_content_hash = {json.dumps(fingerprint[1])}\n")


class StockDispatchAcceptance(unittest.TestCase):
    def test_v2_native_namespace_misses_exact_matcher_and_matches_suffix(self):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        with tempfile.TemporaryDirectory(prefix="codex-dispatch-stock-") as directory:
            base = Path(directory).resolve()
            checkout = base / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
            profile = base / "profile"
            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedResponses) as server:
                server.script = queue.Queue()
                server.requests = queue.Queue()
                server.script.put((0, spawn_item()))
                server.script.put((1, final_item("denied")))
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.run_stock_spawn(executable, checkout, profile, base, server)
                finally:
                    server.shutdown()

            self.assertTrue(server.script.empty())
            self.assertEqual(server.requests.qsize(), 2)
            first = server.requests.get_nowait()
            self.assertTrue(any(
                tool.get("type") == "namespace" and tool.get("name") == "collaboration"
                and any(item.get("name") == "spawn_agent" for item in tool.get("tools", []))
                for tool in first["tools"]
            ), "Fixture requires exposed native V2 collaboration tool.")
            next_request = server.requests.get_nowait()
            output = next(item["output"] for item in next_request["input"]
                          if item.get("type") == "function_call_output" and item.get("call_id") == "spawn")
            self.assertIn("Fixture stops the spawn before child creation", str(output))
            self.assertFalse((base / "canonical.jsonl").exists())
            captured = (base / "suffix.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(captured), 1)
            recorded = json.loads(captured[0])
            self.assertEqual(recorded["tool_name"], "collaborationspawn_agent")
            self.assertEqual(recorded["tool_use_id"], "spawn")
            print("Trusted exact matcher missed the native V2 spawn. The suffix matcher caught it and blocked creation.")

    def run_stock_spawn(self, executable, checkout, profile, base, server):
        config = write_profile(profile, base / "unused.jsonl", server.server_port)
        text = config.read_text(encoding="utf-8").replace("gpt-5.4", "gpt-5.5")
        config.write_text(text.replace("hooks = true", "hooks = true\nmulti_agent_v2 = true"), encoding="utf-8")
        (profile / "hooks.json").write_text(json.dumps(dispatch_hooks_config(base)), encoding="utf-8")
        register_fixture_trust(executable, profile, checkout, config)
        with contextlib.closing(AppServer(executable, profile, checkout)) as app:
            app.initialize()
            self.assertEqual([hook["trustStatus"] for hook in dispatch_hooks(app, checkout)], ["trusted", "trusted"])
            thread = app.request("thread/start", {"cwd": str(checkout)})
            self.assertEqual(thread["sandbox"]["type"], "readOnly")
            self.assertEqual(app.turn(thread["thread"]["id"], "Start the synthetic reviewer.")["status"], "completed")


if __name__ == "__main__":
    unittest.main()
