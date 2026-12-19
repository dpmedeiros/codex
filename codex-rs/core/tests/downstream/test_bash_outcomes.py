"""Exercise Bash PostToolUse through a real Codex CLI and synthetic Responses."""

import argparse
from contextlib import contextmanager
import http.server
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest


COMMAND = "cat GUIDE.md REQUIRED.md 2>/dev/null"
OUTPUT = "Run tests.\n"
SPILL_COMMAND = "printf BEGIN; head -c 16000 /dev/zero | tr '\\000' x; printf END"
POLL_COMMAND = "printf 'first chunk\\n'; read -r line < release; printf 'last chunk\\n'; exit 7"
COLLECTION_CAP_BYTES = 1024 * 1024
CAPPED_CHUNK_BYTES = 1280 * 1024
CAPPED_CHUNK_END = "early collection complete\n"
CAPPED_POLL_COMMAND = (
    f"head -c {CAPPED_CHUNK_BYTES} /dev/zero | tr '\\000' x; "
    "printf 'early collection complete\\n'; read -r line < release; printf 'last chunk\\n'"
)
CAPTURE = (
    "import json, pathlib, sys\n"
    "with pathlib.Path(sys.argv[1]).open('a', encoding='utf-8') as log:\n"
    "    log.write(json.dumps(json.load(sys.stdin)) + '\\n')\n"
)


def event(kind, **payload):
    return {"type": kind, **payload}


def command_item(call_id, command, **options):
    args = {"cmd": command, "shell": "/bin/bash", "login": False, **options}
    return {"type": "function_call", "call_id": call_id,
            "name": "exec_command", "arguments": json.dumps(args)}


def poll_item(output, call_id="poll-call"):
    match = re.search(r"session ID (\d+)", output)
    if not match:
        raise AssertionError("running command did not return its session ID")
    args = {"session_id": int(match[1]), "chars": "", "yield_time_ms": 5_000}
    return {"type": "function_call", "call_id": call_id,
            "name": "write_stdin", "arguments": json.dumps(args)}


def release_command(project):
    with (project / "release").open("w", encoding="utf-8") as pipe:
        pipe.write("continue\n")


def assert_collection_was_capped(output):
    omitted = CAPPED_CHUNK_BYTES + len(CAPPED_CHUNK_END) - COLLECTION_CAP_BYTES
    if f"... {omitted} bytes omitted ..." not in output or CAPPED_CHUNK_END not in output:
        raise AssertionError("first tool result did not contain the observed collection omission and end marker")


def sse(index, item):
    response_id = f"fixture-response-{index}"
    events = [
        event("response.created", response={"id": response_id}),
        event("response.output_item.done", item=item),
        event("response.completed", response={"id": response_id, "usage": {
            "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
        }}),
    ]
    return "".join(f"data: {json.dumps(entry)}\n\n" for entry in events).encode()


class ScriptedTurns:
    def __init__(self, project, legacy):
        self.project = project
        self.legacy = legacy
        self.requests = []

    def response(self, request):
        self.requests.append(request)
        stage = len(self.requests)
        if stage == 1:
            return sse(stage, command_item("read-both", COMMAND))
        if stage == 2:
            (self.project / "REQUIRED.md").unlink()
            return sse(stage, command_item("missing-required", COMMAND))
        if stage == 3:
            return sse(stage, command_item("render-cut", SPILL_COMMAND, max_output_tokens=50))
        if stage == 4:
            return sse(stage, command_item("poll-start", POLL_COMMAND, yield_time_ms=200))
        if stage == 5:
            output = tool_output(request, "poll-start")
            if "first chunk\n" not in output or "last chunk\n" in output:
                raise AssertionError(f"did not observe the first collection: {output!r}")
            if len(read_captures(self.legacy)) != 3:
                raise AssertionError("received PostToolUse before the command finished")
            poll = poll_item(output)
            threading.Thread(target=release_command, args=(self.project,), daemon=True).start()
            return sse(stage, poll)
        if stage == 6:
            return sse(stage, command_item("capped-start", CAPPED_POLL_COMMAND, yield_time_ms=2_500))
        if stage == 7:
            output = tool_output(request, "capped-start")
            assert_collection_was_capped(output)
            if len(read_captures(self.legacy)) != 4:
                raise AssertionError("received PostToolUse before the capped command finished")
            poll = poll_item(output, "capped-poll")
            threading.Thread(target=release_command, args=(self.project,), daemon=True).start()
            return sse(stage, poll)
        if stage == 8:
            return sse(stage, {"type": "message", "id": "done", "role": "assistant",
                               "content": [{"type": "output_text", "text": "Done."}]})
        raise ValueError(f"unexpected additional request {stage}")


class ResponsesHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        incoming = self.rfile.read(int(self.headers["Content-Length"]))
        payload = self.server.turns.response(json.loads(incoming))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_):
        return


@contextmanager
def scripted_server(project, legacy):
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ResponsesHandler) as server:
        server.turns = ScriptedTurns(project, legacy)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", server.turns
        finally:
            server.shutdown()
            worker.join()


def tool_output(request, call_id):
    for item in request["input"]:
        if item.get("type") == "function_call_output" and item.get("call_id") == call_id:
            return item["output"]
    raise AssertionError(f"fixture did not observe model output for {call_id}")


def setup_hooks(profile, candidate):
    capture_script = profile / "capture.py"
    capture_script.write_text(CAPTURE, encoding="utf-8")
    legacy_log = profile / "legacy.jsonl"
    versioned_log = profile / "versioned.jsonl"
    handlers = [{"type": "command", "command": shlex.join(
        [sys.executable, str(capture_script), str(legacy_log)]
    )}]
    if candidate:
        handlers.append({"type": "command", "command": shlex.join(
            [sys.executable, str(capture_script), str(versioned_log)]
        ), "inputVersion": 2})
    (profile / "hooks.json").write_text(json.dumps({
        "hooks": {"PostToolUse": [{"matcher": "Bash", "hooks": handlers}]},
    }), encoding="utf-8")
    return legacy_log, versioned_log, {handler["command"] for handler in handlers}


def rpc(method, params=None, request_id=None):
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    if request_id is not None:
        message["id"] = request_id
    return json.dumps(message)


def local_environment(profile):
    return {"HOME": str(profile), "CODEX_HOME": str(profile), "PATH": os.defpath,
            "LANG": "C.UTF-8", "NO_PROXY": "127.0.0.1"}


def trust_fixture_hooks(binary, project, profile, commands):
    messages = [
        rpc("initialize", {"clientInfo": {"name": "dev-fixture", "version": "1.0.0"}}, 1),
        rpc("initialized"),
        rpc("hooks/list", {"cwds": [str(project)]}, 2),
    ]
    # Keep stdin open while requests execute. Closing stdin first stops app-server.
    with subprocess.Popen([binary, "app-server"], env=local_environment(profile), cwd=project,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True) as process:
        try:
            process.stdin.write("\n".join(messages) + "\n")
            process.stdin.flush()
            response = read_hook_inventory(process)
        finally:
            process.terminate()
            process.wait(timeout=5)
    hooks = response["data"][0]["hooks"]
    fixture_hooks = [hook for hook in hooks if hook.get("command") in commands]
    assert len(fixture_hooks) == len(commands), f"fixture hook discovery mismatch: {hooks!r}"
    config = profile / "config.toml"
    with config.open("a", encoding="utf-8") as config_file:
        for hook in fixture_hooks:
            key, current_hash = map(json.dumps, (hook["key"], hook["currentHash"]))
            config_file.write(f"\n[hooks.state.{key}]\ntrusted_hash = {current_hash}\n")


def read_hook_inventory(process):
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        for _ in range(10):
            if not selector.select(timeout=2):
                raise TimeoutError("hook inventory request timed out")
            line = process.stdout.readline()
            if not line:
                break
            message = json.loads(line)
            if message.get("id") == 2:
                if "result" not in message:
                    raise RuntimeError(f"hook inventory failed: {message!r}")
                return message["result"]
    raise RuntimeError("app-server stopped before replying with hook inventory")


def read_captures(log):
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def run_fixture(binary, project, profile, candidate):
    (project / "GUIDE.md").write_text(OUTPUT, encoding="utf-8")
    (project / "REQUIRED.md").touch()
    os.mkfifo(project / "release")
    legacy, versioned, commands = setup_hooks(profile, candidate)
    with scripted_server(project, legacy) as (origin, turns):
        (profile / "config.toml").write_text(f"""
model = "gpt-5.2"
model_provider = "fixture"
approval_policy = "never"
sandbox_mode = "read-only"
web_search = "disabled"

[features]
hooks = true
unified_exec = true
code_mode = false

[model_providers.fixture]
name = "Fixture"
base_url = {json.dumps(origin)}
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0
""", encoding="utf-8")
        trust_fixture_hooks(binary, project, profile, commands)
        proc = subprocess.run([binary, "exec", "--skip-git-repo-check", "--json", "Run fixture."],
                              cwd=project, env=local_environment(profile), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=40)
        if proc.returncode:
            raise RuntimeError(f"codex exec failed ({proc.returncode}): {proc.stderr}\n{proc.stdout}")
    return turns.requests, read_captures(legacy), read_captures(versioned) if candidate else None


def payloads_by_call(payloads):
    return {payload["tool_use_id"]: payload for payload in payloads}


class TestFixtureHelpers(unittest.TestCase):
    def test_shell_arguments_are_encoded_without_changing_command(self):
        item = command_item("id", COMMAND, max_output_tokens=1)
        self.assertEqual(json.loads(item["arguments"])["cmd"], COMMAND)
        self.assertEqual(json.loads(item["arguments"])["max_output_tokens"], 1)

    def test_model_output_is_selected_by_exact_call_id(self):
        request = {"input": [{"type": "function_call_output", "call_id": "x", "output": "wrong"},
                             {"type": "function_call_output", "call_id": "xy", "output": "right"}]}
        self.assertEqual(tool_output(request, "xy"), "right")
        with self.assertRaisesRegex(AssertionError, "missing"):
            tool_output(request, "missing")

    def test_poll_uses_the_reported_session_id_and_an_independent_call_id(self):
        item = poll_item("Process running with session ID 7531\nOutput:\nfirst chunk\n")
        self.assertEqual(item["call_id"], "poll-call")
        self.assertEqual(json.loads(item["arguments"])["session_id"], 7531)
        with self.assertRaisesRegex(AssertionError, "session ID"):
            poll_item("Process exited with code 0")

    def test_model_render_warning_alone_does_not_establish_collection_loss(self):
        output = "Warning: truncated output (original token count: 320000)\n" + CAPPED_CHUNK_END
        with self.assertRaisesRegex(AssertionError, "collection omission"):
            assert_collection_was_capped(output)


class CheckBashOutcomes(unittest.TestCase):
    def check_legacy_captures(self, requests, captures):
        self.assertEqual(len(requests), 8)
        self.assertEqual(len(captures), 5)
        by_call = payloads_by_call(captures)
        for call_id, exit_code in (("read-both", 0), ("missing-required", 1)):
            with self.subTest(call=call_id):
                self.assertEqual(by_call[call_id]["tool_response"], OUTPUT)
                self.assertEqual(by_call[call_id]["tool_input"], {"command": COMMAND})
                self.assertNotIn("execution", by_call[call_id])
                index = 1 if exit_code == 0 else 2
                self.assertIn(f"exited with code {exit_code}", tool_output(requests[index], call_id))
        self.assertLess(len(by_call["render-cut"]["tool_response"]), 16008)
        self.assertNotIn("poll-call", by_call)
        self.assertEqual(by_call["poll-start"]["tool_input"], {"command": POLL_COMMAND})
        self.assertEqual(by_call["poll-start"]["tool_response"], "last chunk\n")
        self.assertIn("exited with code 7", tool_output(requests[5], "poll-call"))
        self.assertNotIn("execution", by_call["poll-start"])
        self.assertNotIn("capped-poll", by_call)
        self.assertEqual(by_call["capped-start"]["tool_input"], {"command": CAPPED_POLL_COMMAND})
        self.assertEqual(by_call["capped-start"]["tool_response"], "last chunk\n")
        self.assertIn("exited with code 0", tool_output(requests[7], "capped-poll"))
        self.assertNotIn("execution", by_call["capped-start"])

    def check_candidate_captures(self, captures, legacy):
        self.assertEqual(len(captures), 5)
        by_call = payloads_by_call(captures)
        legacy_by_call = payloads_by_call(legacy)
        expected = (
            ("read-both", 0, False, False, False),
            ("missing-required", 1, False, False, False),
            ("render-cut", 0, False, True, False),
            ("poll-start", 7, False, False, True),
            ("capped-start", 0, True, False, True),
        )
        for call_id, exit_code, collection_truncated, response_truncated, earlier in expected:
            with self.subTest(call=call_id):
                payload = by_call[call_id]
                self.assertEqual(payload["tool_response"], legacy_by_call[call_id]["tool_response"])
                self.assertIn("execution", payload, f"{call_id} missing the v2 execution object")
                execution = payload["execution"]
                self.assertEqual(execution["state"], "exited")
                self.assertIs(type(execution["exit_code"]), int)
                self.assertEqual(execution["exit_code"], exit_code)
                self.assertEqual(execution["failure"], "nonzero_exit" if exit_code else None)
                self.assertIs(execution["collection_truncated"], collection_truncated,
                              f"{call_id} collection history must survive terminal polling")
                self.assertIs(execution["response_truncated"], response_truncated)
                self.assertIs(execution["earlier_output"], earlier)
                self.assertIs(execution["complete"], not (collection_truncated or response_truncated or earlier))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codex", type=lambda value: str(Path(value).resolve()))
    parser.add_argument("--expect", choices=("stock", "candidate"), required=True)
    args = parser.parse_args()
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(TestFixtureHelpers)
    if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
        return 1
    with tempfile.TemporaryDirectory(prefix="codex-bash-outcomes-") as fixture:
        project, profile = (Path(fixture) / name for name in ("project", "profile"))
        project.mkdir()
        profile.mkdir()
        requests, legacy, versioned = run_fixture(args.codex, project, profile, args.expect == "candidate")
    checks = CheckBashOutcomes()
    checks.check_legacy_captures(requests, legacy)
    if versioned is not None:
        checks.check_candidate_captures(versioned, legacy)
    print(f"Bash outcome fixture passed for {args.expect}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
