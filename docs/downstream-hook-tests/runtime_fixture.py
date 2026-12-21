"""Credential-free app-server fixture for downstream Codex hook tests."""

import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import queue
import shlex
import subprocess
import sys
import tempfile
import threading


def call(call_id, name, arguments, namespace=None):
    if isinstance(arguments, str):
        item = {"type": "custom_tool_call", "input": arguments}
    else:
        item = {"type": "function_call", "arguments": json.dumps(arguments)}
    item.update(call_id=call_id, name=name)
    if namespace is not None:
        item["namespace"] = namespace
    return {"type": "response.output_item.done", "item": item}


def stream(response_id, outputs):
    created = {"type": "response.created", "response": {"id": response_id}}
    usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
    completed = {"type": "response.completed", "response": {"id": response_id, "usage": usage}}
    events = [created, *outputs, completed]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with self.server.lock:
            index = len(self.server.requests)
            self.server.requests.append(request)
            outputs = self.server.respond(request, index)
        body = stream(f"response-{index}", outputs)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class App:
    def __init__(self, binary, workspace, config_dir):
        self.messages = queue.Queue()
        self.notifications = []
        self.pending_approvals = []
        self.next_id = 0
        # Import only subprocess settings. No tokens or real user configuration.
        env = {name: os.environ[name] for name in ("PATH", "LANG") if name in os.environ}
        env.update(HOME=str(config_dir.parent), CODEX_HOME=str(config_dir))
        self.process = subprocess.Popen(
            [binary, "app-server", "--stdio"],
            cwd=workspace,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        threading.Thread(target=self.read_messages, daemon=True).start()

    def start(self):
        self.request("initialize", {"clientInfo": {"name": "hook-test-fixture", "version": "1"},
                                    "capabilities": {"experimentalApi": True, "requiredHumanApproval": True}})
        self.send({"method": "initialized"})

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)
        finally:
            self.process.stdin.close()
            self.process.stdout.close()

    def read_messages(self):
        try:
            for line in self.process.stdout:
                self.messages.put(json.loads(line))
        finally:
            self.messages.put(None)

    def receive(self):
        message = self.messages.get(timeout=25)
        if message is None:
            raise AssertionError("app-server shut down before replying")
        if "method" in message and "id" in message:
            self.pending_approvals.append(message)
            raise AssertionError(f"Unexpected server request {message['method']}")
        if "method" in message:
            self.notifications.append(message)
        return message

    def send(self, message):
        print(json.dumps(message), file=self.process.stdin, flush=True)

    def request(self, method, params):
        self.next_id += 1
        self.send({"id": self.next_id, "method": method, "params": params})
        while True:
            message = self.receive()
            if message.get("id") == self.next_id:
                if "error" in message:
                    raise AssertionError(f"{method} failed: {message['error']}")
                return message["result"]

    def run_turn(self, thread_id, inputs):
        self.request("turn/start", {"threadId": thread_id, "input": inputs})
        while True:
            message = self.receive()
            if message.get("method") == "turn/completed" and message["params"]["threadId"] == thread_id:
                turn = message["params"]["turn"]
                if turn["status"] != "completed":
                    raise AssertionError(f"Turn ended with {turn['status']}: {turn.get('error')}")
                return


def text_input(text):
    return {"type": "text", "text": text, "text_elements": []}


def add_hooks(config_dir, groups, log):
    script = config_dir / "capture.py"
    script.write_text(
        "import json, pathlib, sys\n"
        "with pathlib.Path(sys.argv[1]).open('a') as capture:\n"
        "    capture.write(json.dumps(json.load(sys.stdin)) + '\\n')\n"
        "print(sys.argv[2])\n",
        encoding="utf-8",
    )
    hooks = {}
    for event, matcher, output in groups:
        command = shlex.join([sys.executable, str(script), str(log), json.dumps(output)])
        handler = {"type": "command", "command": command}
        hooks.setdefault(event, []).append({"matcher": matcher, "hooks": [handler]})
    (config_dir / "hooks.json").write_text(json.dumps({"hooks": hooks}), encoding="utf-8")


def trust_fixture(binary, workspace, config_dir, config, expected_count):
    with contextlib.closing(App(binary, workspace, config_dir)) as app:
        app.start()
        inventory = app.request("hooks/list", {"cwds": [str(workspace)]})["data"][0]
    entries = [entry for entry in inventory["hooks"] if entry["sourcePath"] == str(config_dir / "hooks.json")]
    if inventory["errors"] or len(entries) != expected_count:
        raise AssertionError(f"Fixture hook discovery failed: {inventory}")
    blocks = []
    for entry in entries:
        declaration, separator, content = entry["currentHash"].partition("/")
        blocks.append(f"\n[hooks.state.{json.dumps(entry['key'])}]\ntrusted_hash = {json.dumps(declaration)}\n")
        if separator:
            blocks.append(f"trusted_content_hash = {json.dumps(content)}\n")
    config.write_text(config.read_text(encoding="utf-8") + "".join(blocks), encoding="utf-8")


@contextlib.contextmanager
def fixture(binary, respond, groups, extra_config=""):
    with tempfile.TemporaryDirectory(prefix="codex-hook-fixture-") as path:
        base = Path(path)
        workspace = base / "scratch"
        config_dir = base / ".codex"
        workspace.mkdir()
        config_dir.mkdir()
        log = base / "hooks.jsonl"
        config = config_dir / "config.toml"
        with ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server:
            server.requests = []
            server.respond = respond
            server.lock = threading.Lock()
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                config.write_text(
                    'model = "gpt-5.5"\nmodel_provider = "fixture"\napproval_policy = "on-request"\n'
                    'sandbox_mode = "workspace-write"\n'
                    '\n[model_providers.fixture]\nname = "Local fixture"\nwire_api = "responses"\n'
                    f'base_url = "http://127.0.0.1:{server.server_port}/v1"\n'
                    'request_max_retries = 0\nstream_max_retries = 0\n'
                    '\n[analytics]\nenabled = false\n' + extra_config,
                    encoding="utf-8",
                )
                add_hooks(config_dir, groups, log)
                trust_fixture(binary, workspace, config_dir, config, len(groups))
                with contextlib.closing(App(binary, workspace, config_dir)) as app:
                    app.start()
                    yield app, workspace, config_dir, log, server.requests
            finally:
                server.shutdown()
                thread.join()


def records(log):
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def start_thread(app, workspace):
    return app.request("thread/start", {"cwd": str(workspace)})["thread"]["id"]
