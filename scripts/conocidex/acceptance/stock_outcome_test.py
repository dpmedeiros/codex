"""Exercise real Bash PostToolUse in Codex with a synthetic model on loopback.

Run python3 -B stock_outcome_test.py with /usr/bin/codex 0.179.0 on Linux.
Set CODEX_TEST_BIN to an absolute path to select a different binary.
"""

import contextlib
import http.server
import json
import os
from pathlib import Path
import queue
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest


READ_ONLY_PROBE = "printf forbidden > must-not-exist"
CAT = 'cat GUIDE.md REQUIRED.md 2>/dev/null'
TRUNCATED = "python3 -c 'print(\"head:\" + \"x\" * 32768 + \":tail\")'"
TEXT = "Run tests.\n"
SAFE_DEFAULT_ENV = ("LANG", "LC_ALL", "PATH", "TERM", "USER", "LOGNAME")


def exec_item(call_id, command, max_tokens):
    return {
        "type": "function_call",
        "id": f"fc_{call_id}",
        "call_id": call_id,
        "name": "exec_command",
        "arguments": json.dumps({"cmd": command, "login": False, "max_output_tokens": max_tokens}),
        "status": "completed",
    }


def final_item(call_id):
    return {
        "type": "message",
        "id": f"msg_{call_id}",
        "role": "assistant",
        "status": "completed",
        "content": [{"type": "output_text", "text": "Fixture completed.", "annotations": []}],
    }


def responses_stream(response_id, item):
    response = {"id": response_id, "status": "completed", "output": [item]}
    events = [
        {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
        {"type": "response.output_item.added", "output_index": 0, "item": item},
        {"type": "response.output_item.done", "output_index": 0, "item": item},
        {"type": "response.completed", "response": response},
    ]
    return "".join("data: " + json.dumps(event) + "\n\n" for event in events).encode()


class ScriptedResponses(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404, "Only local Responses requests are supported")
            return
        try:
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            request_count, item = self.server.script.get_nowait()
        except (ValueError, queue.Empty):
            self.send_error(400, "Unexpected fixture request")
            return

        self.server.requests.put(request)
        body = responses_stream(f"resp_fixture_{request_count}", item)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class AppServer:
    def __init__(self, executable, profile, checkout):
        env = {name: os.environ[name] for name in SAFE_DEFAULT_ENV if name in os.environ}
        env.update(HOME=str(profile.parent), CODEX_HOME=str(profile))
        self.process = subprocess.Popen(
            [executable, "app-server", "--listen", "stdio://"],
            cwd=checkout, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        self.inbox = queue.Queue()
        self.diagnostics = []
        self.next_id = 0
        threading.Thread(target=self.read_replies, daemon=True).start()
        threading.Thread(target=self.read_diagnostics, daemon=True).start()

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdin.close()
        self.process.stdout.close()
        self.process.stderr.close()

    def read_replies(self):
        for line in self.process.stdout:
            self.inbox.put(json.loads(line))
        self.inbox.put(None)

    def read_diagnostics(self):
        self.diagnostics.extend(self.process.stderr)

    def send(self, message):
        print(json.dumps(message), file=self.process.stdin, flush=True)

    def wait_for(self, predicate):
        for _ in range(300):
            try:
                message = self.inbox.get(timeout=15)
            except queue.Empty:
                raise AssertionError(f"No fixture event received: {self.diagnostics[-3:]}") from None
            if message is None:
                raise AssertionError(f"App-server exited: {self.diagnostics[-3:]}")
            if "id" in message and "method" in message:
                raise AssertionError(f"Unexpected server request: {message['method']}")
            if predicate(message):
                return message
        raise AssertionError("Expected event absent after 300 messages")

    def request(self, method, params):
        self.next_id += 1
        self.send({"id": self.next_id, "method": method, "params": params})
        reply = self.wait_for(lambda message: message.get("id") == self.next_id)
        if "error" in reply:
            raise AssertionError(f"{method}: {reply['error']}")
        return reply["result"]

    def initialize(self):
        self.request(
            "initialize",
            {"clientInfo": {"name": "outcome_acceptance", "version": "1"}, "capabilities": {"experimentalApi": True}},
        )
        self.send({"method": "initialized"})

    def turn(self, thread_id, label):
        started = self.request(
            "turn/start",
            {"threadId": thread_id, "input": [{"type": "text", "text": label, "text_elements": []}]},
        )
        turn_id = started["turn"]["id"]
        done = self.wait_for(
            lambda message: message.get("method") == "turn/completed" and
            message["params"]["turn"]["id"] == turn_id
        )
        return done["params"]["turn"]


def write_profile(profile, log, port):
    profile.mkdir()
    config = profile / "config.toml"
    config.write_text(
        f'''model = "gpt-5.4"
model_provider = "fixture"
approval_policy = "never"
sandbox_mode = "read-only"

[features]
hooks = true

[model_providers.fixture]
name = "Local scripted Responses"
base_url = "http://127.0.0.1:{port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0

[analytics]
enabled = false
''',
        encoding="utf-8",
    )
    capture_command = shlex.join(["cat"]) + " >> " + shlex.quote(str(log))
    (profile / "hooks.json").write_text(json.dumps({"hooks": {"PostToolUse": [
        {"matcher": "^Bash$", "hooks": [{"type": "command", "command": capture_command + "; printf '\\n' >> " +
                                       shlex.quote(str(log))}]}
    ]}}), encoding="utf-8")
    return config


def matching_hook(app, checkout):
    results = app.request("hooks/list", {"cwds": [str(checkout)]})["data"]
    if len(results) != 1 or results[0]["errors"]:
        raise AssertionError(f"Hook inventory contains unexpected diagnostics: {results}")
    hooks = [hook for hook in results[0]["hooks"] if hook["eventName"] == "postToolUse"]
    if len(hooks) != 1:
        raise AssertionError(f"Expected exactly one PostToolUse hook, got {hooks}")
    return hooks[0]


def trust_capture_hook(executable, profile, checkout, config):
    with contextlib.closing(AppServer(executable, profile, checkout)) as app:
        app.initialize()
        hook = matching_hook(app, checkout)
    if hook["trustStatus"] != "untrusted":
        raise AssertionError(f"Unexpected initial trust status: {hook['trustStatus']}")
    fingerprint = hook["currentHash"].split("/")
    state = f"\n[hooks.state.{json.dumps(hook['key'])}]\ntrusted_hash = {json.dumps(fingerprint[0])}\n"
    if len(fingerprint) == 2:
        state += f"trusted_content_hash = {json.dumps(fingerprint[1])}\n"
    with config.open("a", encoding="utf-8") as handle:
        handle.write(state)


def sanitise_payload(payload):
    return {key: value for key, value in payload.items() if key not in {
        "session_id", "turn_id", "cwd", "workspace_roots", "workspace_cwd", "transcript_path",
    }}


def shell_result(command, checkout):
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", command], cwd=checkout,
        capture_output=True, text=True, check=False, timeout=5,
    )
    return result.returncode, result.stdout, result.stderr


def fill_script(server, call_index, call_id, command, max_tokens):
    server.script.put((call_index * 2, exec_item(call_id, command, max_tokens)))
    server.script.put((call_index * 2 + 1, final_item(call_id)))


class BashPostToolUseAcceptance(unittest.TestCase):
    def test_stock_payloads_have_equal_text_and_omit_exit_status(self):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        with tempfile.TemporaryDirectory(prefix="codex-outcome-") as directory:
            base = Path(directory).resolve()
            checkout = base / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
            success = checkout / "REQUIRED.md"
            (checkout / "GUIDE.md").write_text(TEXT, encoding="utf-8")
            success.touch()

            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedResponses) as server:
                server.script = queue.Queue()
                server.requests = queue.Queue()
                threading.Thread(target=server.serve_forever, daemon=True).start()
                self.addCleanup(server.shutdown)
                profile = base / "profile"
                log = base / "payloads.jsonl"
                config = write_profile(profile, log, server.server_port)
                trust_capture_hook(executable, profile, checkout, config)

                with contextlib.closing(AppServer(executable, profile, checkout)) as app:
                    app.initialize()
                    hook = matching_hook(app, checkout)
                    self.assertEqual(hook["trustStatus"], "trusted")
                    thread = app.request("thread/start", {"cwd": str(checkout)})
                    thread_id = thread["thread"]["id"]
                    self.assertEqual(thread["approvalPolicy"], "never")
                    self.assertEqual(thread["sandbox"]["type"], "readOnly")

                    self.assertEqual(shell_result(CAT, checkout), (0, TEXT, ""))
                    fill_script(server, 0, "success", CAT, 1000)
                    self.assertEqual(app.turn(thread_id, "Read the two guides.")["status"], "completed")

                    success.unlink()
                    self.assertEqual(shell_result(CAT, checkout), (1, TEXT, ""))
                    fill_script(server, 1, "failure", CAT, 1000)
                    self.assertEqual(app.turn(thread_id, "Read the two guides again.")["status"], "completed")

                    fill_script(server, 2, "truncated", TRUNCATED, 128)
                    self.assertEqual(app.turn(thread_id, "Produce a large synthetic line.")["status"], "completed")

                    fill_script(server, 3, "read-only", READ_ONLY_PROBE, 300)
                    self.assertEqual(app.turn(thread_id, "Check the sandbox rejects a write.")["status"], "completed")
                    self.assertFalse((checkout / "must-not-exist").exists())

                self.assertTrue(server.script.empty())
                self.assertEqual(server.requests.qsize(), 8)
                requests = [server.requests.get_nowait() for _ in range(8)]
                sandbox_result = [
                    item["output"] for item in requests[-1]["input"]
                    if item.get("type") == "function_call_output" and item.get("call_id") == "read-only"
                ]
                self.assertEqual(len(sandbox_result), 1)
                self.assertRegex(str(sandbox_result[0]).lower(), r"read.only|permission denied|sandbox")

            payloads = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
            self.assertEqual([payload["tool_use_id"] for payload in payloads[:3]], ["success", "failure", "truncated"])
            self.assertTrue(all(payload["tool_use_id"] == "read-only" for payload in payloads[3:]))
            passed, failed, truncated = payloads[:3]
            self.assertEqual((passed["tool_input"]["command"], failed["tool_input"]["command"]), (CAT, CAT))
            self.assertEqual((passed["tool_response"], failed["tool_response"]), (TEXT, TEXT))
            for payload in payloads:
                self.assertEqual(payload["hook_event_name"], "PostToolUse")
                self.assertEqual(payload["tool_name"], "Bash")
                self.assertNotIn("exit_code", payload)
                self.assertNotIn("execution", payload)

            self.assertLess(len(truncated["tool_response"]), 32768)
            self.assertRegex(truncated["tool_response"].lower(), r"truncat|omitt")
            for payload in payloads[:3]:
                print(json.dumps(sanitise_payload(payload), sort_keys=True))


if __name__ == "__main__":
    unittest.main()
