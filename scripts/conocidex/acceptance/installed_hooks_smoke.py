"""Verify both installed hook packages against a local synthetic model."""

import argparse
import contextlib
import http.server
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
from unittest.mock import patch

from runtime_fixture import App, call, start_thread, stream, text_input

MARKET = "agent-plugin-marketplace"
HOOK_TYPES = {"engineering-writing": "sessionStart", "independent-implementation": "preToolUse"}
START = "Synthetic fresh thread writing reminder."
AFTER = "Synthetic writing reminder after manual compaction."
JAVA = "Test the installed javap guard."
GUARD_COMMANDS = {
    "shim-probe": "command -v javap",
    "deny-javap": "javap",
    "permit-search": "grep -F javap terms.txt",
}
JAVA_DENIAL = "javap is not allowed. Download the sources jar"


def request_texts(body):
    return [(item.get("role"), part.get("text", ""))
            for item in body.get("input", []) if isinstance(item.get("content"), list)
            for part in item["content"]]


def assistant_done(sequence):
    item = {"id": f"msg_{sequence}", "type": "message", "status": "completed", "role": "assistant",
            "content": [{"type": "output_text", "text": "Synthetic reply.", "annotations": []}]}
    return {"type": "response.output_item.done", "output_index": 0, "item": item}


class InstalledHookResponses(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, request))
        sequence = len(self.server.requests)
        if self.path == "/v1/responses/compact":
            content_type = "application/json"
            body = json.dumps({
                "object": "response.compaction", "id": f"compact_{sequence}", "created_at": 1,
                "output": [{"type": "compaction", "id": "cmp_smoke", "encrypted_content": "synthetic"}],
                "usage": {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
            }).encode()
        elif self.path == "/v1/responses":
            content_type = "text/event-stream"
            outputs = [assistant_done(sequence)]
            if ("user", JAVA) in request_texts(request) and not any(
                item.get("call_id") in GUARD_COMMANDS for item in request["input"]
            ):
                outputs = [call(call_id, "exec_command", {"cmd": cmd, "login": False})
                           for call_id, cmd in GUARD_COMMANDS.items()]
            body = stream(f"response-{sequence}", outputs)
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextlib.contextmanager
def provider():
    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), InstalledHookResponses) as server:
        server.requests = []
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def prepare_packages(installed_root, home, independent_version):
    versions = {"engineering-writing": "0.5.16", "independent-implementation": independent_version or "0.2.44"}
    definitions = {}
    for name, version in versions.items():
        original = installed_root / MARKET / name / version
        destination = home / "plugins" / "cache" / MARKET / name / version
        shutil.copytree(original, destination, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        manifest = json.loads((destination / "plugin.json").read_bytes())
        assert manifest["name"] == name and manifest["version"] == version, manifest
        extension = manifest["extensions"]["com.openai"]
        filename = destination / extension["hooks"]
        hook = next(iter(json.loads(filename.read_bytes())["hooks"].values()))[0]["hooks"][0]
        command = hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(destination)).replace(
            "${PLUGIN_ROOT}", str(destination)
        )
        assert filename.read_bytes() == (original / extension["hooks"]).read_bytes(), name
        definitions[name] = (filename, command)
    return definitions


def inventory(app, scratch, definitions, expected_trust):
    data = app.request("hooks/list", {"cwds": [str(scratch)]})["data"]
    assert len(data) == 1 and not data[0]["errors"], data
    entries = {entry["pluginId"]: entry for entry in data[0]["hooks"] if entry.get("pluginId")}
    assert len(entries) == len(definitions), entries
    for name, (filename, command) in definitions.items():
        entry = entries[f"{name}@{MARKET}"]
        assert paths_match(entry, filename, command), entry
        assert entry["eventName"] == HOOK_TYPES[name] and entry["trustStatus"] == expected_trust, entry
    return entries


def paths_match(entry, filename, command):
    return Path(entry["sourcePath"]) == filename and entry["command"] == command


def trust_config(entries):
    stanzas = []
    for entry in entries.values():
        declaration, separator, content = entry["currentHash"].partition("/")
        stanzas.append(f"\n[hooks.state.{json.dumps(entry['key'])}]\ntrusted_hash = {json.dumps(declaration)}\n")
        if separator:
            stanzas.append(f"trusted_content_hash = {json.dumps(content)}\n")
    return "".join(stanzas)


def assert_reminder(marker, requests, reminder):
    relevant = [request_texts(body) for path, body in requests if path == "/v1/responses"
                and ("user", marker) in request_texts(body)]
    assert len(relevant) == 1, (marker, len(relevant))
    copies = sum(text.count(reminder) for role, text in relevant[0] if role == "developer")
    assert copies == 1, (marker, copies)
    print(f"PASS: exact developer reminder for {marker}")


def complete_compaction(app, thread_id):
    app.request("thread/compact/start", {"threadId": thread_id})
    while True:
        event = app.receive()
        if event.get("method") == "turn/completed":
            assert event["params"]["threadId"] == thread_id, event
            assert event["params"]["turn"]["status"] == "completed", event
            return


def assert_java_guard(requests, scratch, shim):
    followups = [body for path, body in requests if path == "/v1/responses"]
    outputs = {item.get("call_id"): item.get("output") for body in followups for item in body.get("input", [])
               if item.get("type") == "function_call_output"}
    assert str(shim) in json.dumps(outputs.get("shim-probe")), outputs
    assert JAVA_DENIAL in json.dumps(outputs.get("deny-javap")), outputs
    assert "search-result javap" in json.dumps(outputs.get("permit-search")), outputs
    assert JAVA_DENIAL not in json.dumps(outputs.get("permit-search")), outputs
    assert not (scratch / "javap-ran").exists()
    print("PASS: direct javap was denied before execution and a grep containing javap ran")


def write_config(filename, provider_port, entries=None):
    settings = f'''model = "gpt-5.4"
model_provider = "fixture"
approval_policy = "never"
sandbox_mode = "workspace-write"

[model_providers.fixture]
name = "Local smoke fixture"
base_url = "http://127.0.0.1:{provider_port}/v1"
wire_api = "responses"
request_max_retries = 0
stream_max_retries = 0

[analytics]
enabled = false
'''
    for name in HOOK_TYPES:
        settings += f'\n[plugins."{name}@{MARKET}"]\nenabled = true\n'
    if entries:
        settings += trust_config(entries)
    filename.write_text(settings, encoding="utf-8")


def run_smoke(binary, installed_root, independent_version):
    with tempfile.TemporaryDirectory(prefix="codex-installed-hooks-") as temp, provider() as server:
        parent = Path(temp)
        scratch = parent / "scratch"
        scratch.mkdir()
        home = parent / "profile"
        definitions = prepare_packages(installed_root, home, independent_version)
        config = home / "config.toml"
        shim = scratch / "javap"
        shim.write_text("#!/bin/sh\nprintf 'unexpected execution\\n' > javap-ran\n", encoding="utf-8")
        shim.chmod(0o700)
        (scratch / "terms.txt").write_text("search-result javap\n", encoding="utf-8")
        write_config(config, server.server_port)
        with patch.dict(os.environ, {"PATH": f"{scratch}:{os.environ['PATH']}"}):
            with contextlib.closing(App(binary, scratch, home)) as app:
                app.start()
                entries = inventory(app, scratch, definitions, "untrusted")
            write_config(config, server.server_port, entries)
            with contextlib.closing(App(binary, scratch, home)) as app:
                app.start()
                inventory(app, scratch, definitions, "trusted")
                print("PASS: verified package versions and both exact hook commands are trusted")
                writing_hook, command = definitions["engineering-writing"]
                reminder = command.removeprefix('echo "').removesuffix('"')
                assert (writing_hook.parent.parent / "skills/engineering-writing/SKILL.md").is_file()
                thread_id = start_thread(app, scratch)
                app.run_turn(thread_id, [text_input(START)])
                assert_reminder(START, server.requests, reminder)
                cutoff = len(server.requests)
                complete_compaction(app, thread_id)
                compact_requests = [path for path, _ in server.requests[cutoff:]]
                assert compact_requests in (["/v1/responses"], ["/v1/responses/compact"]), compact_requests
                print(f"PASS: explicit thread compaction completed via {compact_requests[0]}")
                cutoff = len(server.requests)
                app.run_turn(thread_id, [text_input(AFTER)])
                assert_reminder(AFTER, server.requests[cutoff:], reminder)
                cutoff = len(server.requests)
                app.run_turn(thread_id, [text_input(JAVA)])
                assert_java_guard(server.requests[cutoff:], scratch, shim)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary")
    parser.add_argument("installed_root", type=Path)
    parser.add_argument("--independent-version", default="")
    args = parser.parse_args()
    run_smoke(str(Path(args.binary).resolve(strict=True)), args.installed_root, args.independent_version)
