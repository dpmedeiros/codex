"""Check the proposed PreSkillUse gate on explicit skill selection.

Run with CODEX_TEST_BIN set to the isolated downstream CLI. The fixture
exercises two fresh root threads. Child attribution has separate acceptance
coverage requirements.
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
from stock_outcome_test import ScriptedResponses
from stock_outcome_test import fill_script
from stock_outcome_test import write_profile
from stock_skill_test import SKILL_NAME
from stock_skill_test import run_explicit_turn
from stock_skill_test import write_skill


def write_skill_gate(profile, log, port):
    config = write_profile(profile, log, port)
    path_arg = shlex.quote(str(log))
    response = shlex.quote(json.dumps({
        "decision": "block", "reason": "Fixture denied the review skill before activation.",
    }))
    command = f"cat >> {path_arg}; printf '\\n' >> {path_arg}; printf '%s\\n' {response}"
    definitions = {"hooks": {"PreSkillUse": [
        {"matcher": f"^{SKILL_NAME}$", "hooks": [{"type": "command", "command": command}]}
    ]}}
    (profile / "hooks.json").write_text(json.dumps(definitions), encoding="utf-8")
    return config


def pre_skill_inventory(app, checkout):
    result = app.request("hooks/list", {"cwds": [str(checkout)]})["data"]
    if len(result) != 1 or result[0]["errors"]:
        raise AssertionError(f"Could not load the PreSkillUse definition: {result}")
    hooks = [hook for hook in result[0]["hooks"] if hook["eventName"] == "preSkillUse"]
    if len(hooks) != 1:
        raise AssertionError(f"Expected one PreSkillUse handler, found {hooks}")
    return hooks[0]


def trust_skill_gate(executable, profile, checkout, config):
    with contextlib.closing(AppServer(executable, profile, checkout)) as app:
        app.initialize()
        hook = pre_skill_inventory(app, checkout)
    if hook["trustStatus"] != "untrusted":
        raise AssertionError(f"Unexpected initial PreSkillUse trust status: {hook['trustStatus']}")
    fingerprint = hook["currentHash"].split("/")
    with config.open("a", encoding="utf-8") as handle:
        handle.write(f"\n[hooks.state.{json.dumps(hook['key'])}]\n")
        handle.write(f"trusted_hash = {json.dumps(fingerprint[0])}\n")
        if len(fingerprint) == 2:
            handle.write(f"trusted_content_hash = {json.dumps(fingerprint[1])}\n")


def read_events(log):
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]


class NoUnexpectedModelRequests(ScriptedResponses):
    def do_POST(self):
        self.server.received.put(self.path)
        super().do_POST()


class SkillAdmissionAcceptance(unittest.TestCase):
    def test_pre_skill_gate_ignores_inspection_and_blocks_each_explicit_selection(self):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        with tempfile.TemporaryDirectory(prefix="codex-skill-admission-") as directory:
            base = Path(directory).resolve()
            checkout = base / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
            profile = base / "profile"
            log = base / "pre-skill.jsonl"
            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), NoUnexpectedModelRequests) as server:
                server.script = queue.Queue()
                server.requests = queue.Queue()
                server.received = queue.Queue()
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.run_calls(executable, checkout, profile, log, server)
                finally:
                    server.shutdown()

            self.assertTrue(server.script.empty())
            self.assertEqual(server.received.qsize(), 2)
            events = read_events(log)
            self.assertEqual([item["hook_event_name"] for item in events], ["PreSkillUse", "PreSkillUse"])
            self.assertEqual([item["skill"]["id"] for item in events], [SKILL_NAME, SKILL_NAME])
            invocation_ids = [item["invocation_id"] for item in events]
            self.assertTrue(all(invocation_ids))
            self.assertEqual(len(set(invocation_ids)), 2)
            caller_ids = [item["caller"]["agent_id"] for item in events]
            self.assertTrue(all(caller_ids))
            self.assertEqual(len(set(caller_ids)), 2)

    def run_calls(self, executable, checkout, profile, log, server):
        config = write_skill_gate(profile, log, server.server_port)
        skill = write_skill(profile)
        trust_skill_gate(executable, profile, checkout, config)
        with contextlib.closing(AppServer(executable, profile, checkout)) as app:
            app.initialize()
            self.assertEqual(pre_skill_inventory(app, checkout)["trustStatus"], "trusted")
            thread = app.request("thread/start", {"cwd": str(checkout)})
            self.assertEqual(thread["sandbox"]["type"], "readOnly")
            fill_script(server, 0, "inspect", "cat " + shlex.quote(str(skill)), 1000)
            self.assertEqual(app.turn(thread["thread"]["id"], "Inspect the skill file.")["status"], "completed")
            self.assertEqual(read_events(log), [])
            self.assertEqual(server.received.qsize(), 2)

            for expected in (1, 2):
                thread = app.request("thread/start", {"cwd": str(checkout)})
                run_explicit_turn(app, thread["thread"]["id"], skill)
                self.assertEqual(len(read_events(log)), expected)
                self.assertEqual(server.received.qsize(), 2,
                                 "A blocked skill dispatched a request to the synthetic provider.")


if __name__ == "__main__":
    unittest.main()
