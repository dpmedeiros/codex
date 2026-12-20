"""Characterize stock skill loading separately from shell inspection."""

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
from stock_outcome_test import matching_hook
from stock_outcome_test import trust_capture_hook
from stock_outcome_test import write_profile


SKILL_NAME = "fixture-review"
SKILL_CANARY = "FROZEN-SKILL-BODY-7F80"


def write_skill(profile):
    path = profile / "skills" / SKILL_NAME / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: {SKILL_NAME}\ndescription: Synthetic code review skill\n---\n\n{SKILL_CANARY}\n",
                    encoding="utf-8")
    return path


def run_explicit_turn(app, thread_id, skill):
    started = app.request(
        "turn/start", {
            "threadId": thread_id,
            "input": [{"type": "skill", "name": SKILL_NAME, "path": str(skill)},
                      {"type": "text", "text": "Run the selected procedure.", "text_elements": []}],
        },
    )
    turn_id = started["turn"]["id"]
    done = app.wait_for(lambda message: message.get("method") == "turn/completed" and
                        message["params"]["turn"]["id"] == turn_id)
    return done["params"]["turn"]["status"]


class StockSkillAcceptance(unittest.TestCase):
    def test_stock_explicit_skill_body_reaches_two_fresh_threads_and_cat_remains_bash(self):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        with tempfile.TemporaryDirectory(prefix="codex-skill-stock-") as directory:
            base = Path(directory).resolve()
            checkout = base / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
            profile = base / "profile"
            log = base / "bash.jsonl"

            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedResponses) as server:
                server.script = queue.Queue()
                server.requests = queue.Queue()
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.run_stock_calls(executable, checkout, profile, log, server)
                finally:
                    server.shutdown()

            self.assertTrue(server.script.empty())
            self.assertEqual(server.requests.qsize(), 4)
            requests = [server.requests.get_nowait() for _ in range(4)]
            self.assertNotIn(SKILL_CANARY, json.dumps(requests[0]["input"]))
            for request in requests[1:]:
                self.assertIn(SKILL_CANARY, json.dumps(request["input"]))
            payloads = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
            self.assertEqual([(item["hook_event_name"], item["tool_use_id"]) for item in payloads],
                             [("PostToolUse", "inspect")])
            self.assertIn(SKILL_CANARY, payloads[0]["tool_response"])
            print("Shell inspection emitted Bash PostToolUse. Two fresh explicit selections delivered the skill body.")

    def run_stock_calls(self, executable, checkout, profile, log, server):
        config = write_profile(profile, log, server.server_port)
        skill = write_skill(profile)
        trust_capture_hook(executable, profile, checkout, config)
        with contextlib.closing(AppServer(executable, profile, checkout)) as app:
            app.initialize()
            self.assertEqual(matching_hook(app, checkout)["trustStatus"], "trusted")
            thread = app.request("thread/start", {"cwd": str(checkout)})["thread"]["id"]
            fill_script(server, 0, "inspect", "cat " + shlex.quote(str(skill)), 1000)
            self.assertEqual(app.turn(thread, "Inspect the file without selecting it.")["status"], "completed")

            for index in range(2):
                thread = app.request("thread/start", {"cwd": str(checkout)})["thread"]["id"]
                server.script.put((index + 2, final_item(f"explicit-{index}")))
                self.assertEqual(run_explicit_turn(app, thread, skill), "completed")


if __name__ == "__main__":
    unittest.main()
