"""Check resolved-profile admission for native V2 spawn calls.

Set CODEX_TEST_BIN to the absolute path of an isolated Codex binary.
Set CODEX_DISPATCH_CONTROL=1 to verify the scripted roles and provider
with a fixture-only policy based on explicitly requested role strings.
The control does not establish runtime-resolved profile or caller evidence.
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

from stock_dispatch_test import dispatch_hooks
from stock_outcome_test import AppServer
from stock_outcome_test import final_item
from stock_outcome_test import write_profile


MODEL = "gpt-5.5"
ROLES = ("reviewer", "implementer", "unmapped")
CALLS = ("review", "implement", "unmapped", "missing")
ROLE_MARKERS = {role: f"FIXTURE-CHILD-{role.upper()}-FD97" for role in ROLES}
INITIAL = "Submit the three procedure variants in parallel, then include an invalid profile."
RETRY = "Retry the previously held implementation only."
HOLD_REASON = "Implementer admission waits for the explicit retry"
UNKNOWN_REASON = "The fixture plugin has no mapping for this profile"
MISSING_EVIDENCE = "The runtime did not report a resolved dispatch and caller"


def spawn_item(label, role):
    return {
        "type": "function_call", "id": f"fc_{label}", "call_id": label,
        "namespace": "collaboration", "name": "spawn_agent", "status": "completed",
        "arguments": json.dumps({
            "task_name": label.replace("-", "_"),
            "message": f"Return a synthetic result for {label}.",
            "agent_type": role,
            "model": MODEL,
            "fork_turns": "none",
        }),
    }


def response_body(number, items):
    response_id = f"resp_dispatch_{number}"
    events = [{"type": "response.created", "response": {"id": response_id, "status": "in_progress", "output": []}}]
    for index, item in enumerate(items):
        events.append({"type": "response.output_item.added", "output_index": index, "item": item})
        events.append({"type": "response.output_item.done", "output_index": index, "item": item})
    events.append({
        "type": "response.completed",
        "response": {"id": response_id, "status": "completed", "output": items},
    })
    return "".join(f"data: {json.dumps(event)}\n\n" for event in events).encode()


def matching_child(request):
    developer_text = [
        part["text"] for item in request["input"]
        if item.get("role") == "developer" and isinstance(item.get("content"), list)
        for part in item["content"] if part.get("type") == "input_text"
    ]
    for role, marker in ROLE_MARKERS.items():
        if any(marker in text for text in developer_text):
            return role
    return None


def user_texts(request):
    return [
        part["text"] for item in request["input"]
        if item.get("role") == "user" and isinstance(item.get("content"), list)
        for part in item["content"] if part.get("type") == "input_text"
    ]


def tool_results(request):
    return {
        item["call_id"]: str(item["output"])
        for item in request["input"]
        if item.get("type") == "function_call_output"
    }


class ConcurrentDispatchResponses(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses":
            self.send_error(404)
            return
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        role = matching_child(request)
        parent = self.headers.get("x-codex-parent-thread-id")
        reported_subagent = self.headers.get("x-openai-subagent")
        with self.server.number_lock:
            self.server.number += 1
            number = self.server.number
        if parent or reported_subagent or role:
            self.server.children.put((role, request["model"], parent))
            items = [final_item(f"child-{number}")]
        else:
            self.server.roots.put(request)
            items = self.root_items(request, number)

        body = response_body(number, items)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def root_items(self, request, number):
        results = tool_results(request)
        prompts = user_texts(request)
        if prompts and prompts[-1] == RETRY and "implement-retry" not in results:
            return [spawn_item("implement-retry", "implementer")]
        if prompts and prompts[-1] == INITIAL and not any(label in results for label in CALLS):
            pairs = [("implement", "implementer"), ("review", "reviewer")]
            if self.server.reverse_order:
                pairs.reverse()
            pairs.extend((("unmapped", "unmapped"), ("missing", "nonexistent-fixture-role")))
            return [spawn_item(label, role) for label, role in pairs]
        return [final_item(f"parent-{number}")]


def write_role(profile, role, port):
    role_file = profile / f"{role}.toml"
    role_file.write_text(
        f'model = "{MODEL}"\nmodel_provider = "fixture"\nsandbox_mode = "read-only"\n'
        f'developer_instructions = "{ROLE_MARKERS[role]}"\n'
        '\n[model_providers.fixture]\nname = "Local fixture"\n'
        f'base_url = "http://127.0.0.1:{port}/v1"\nwire_api = "responses"\n'
        'request_max_retries = 0\nstream_max_retries = 0\n',
        encoding="utf-8",
    )
    return f'\n[agents.{role}]\ndescription = "Synthetic role {role}"\nconfig_file = {json.dumps(str(role_file))}\n'


def write_dispatch_profile(profile, log, gate, port, control):
    config = write_profile(profile, log, port)
    settings = config.read_text(encoding="utf-8").replace("gpt-5.4", MODEL)
    settings = settings.replace("hooks = true", "hooks = true\nmulti_agent_v2 = true")
    config.write_text(settings + "".join(write_role(profile, role, port) for role in ROLES), encoding="utf-8")

    handler = profile / "admission.py"
    handler.write_text(
        f"""import json
from pathlib import Path
import sys

payload = json.load(sys.stdin)
with Path(sys.argv[1]).open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(payload) + "\\n")
dispatch = payload.get("dispatch", {{}})
if sys.argv[3] == "control":
    role = payload["tool_input"].get("agent_type")
else:
    role = dispatch.get("resolved_profile")
reason = None
if sys.argv[3] != "control" and (not dispatch.get("id") or not payload.get("caller", {{}}).get("agent_id")):
    reason = {MISSING_EVIDENCE!r}
elif role == "implementer" and not Path(sys.argv[2]).is_file():
    reason = {HOLD_REASON!r}
elif role not in {{"reviewer", "implementer"}}:
    if not (sys.argv[3] == "control" and role == "nonexistent-fixture-role"):
        reason = {UNKNOWN_REASON!r}
if reason:
    print(json.dumps({{"hookSpecificOutput": {{
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason
    }}}}))
""",
        encoding="utf-8",
    )
    command = shlex.join([sys.executable, "-B", str(handler), str(log), str(gate), "control" if control else "candidate"])
    hooks = {"hooks": {"PreToolUse": [{
        "matcher": "^(Agent|spawn_agent|collaborationspawn_agent)$",
        "hooks": [{"type": "command", "command": command, "inputVersion": 2}],
    }]}}
    (profile / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    return config


def trust_dispatch_hook(executable, profile, checkout, config):
    with contextlib.closing(AppServer(executable, profile, checkout)) as app:
        app.initialize()
        hooks = dispatch_hooks(app, checkout)
    if len(hooks) != 1 or hooks[0]["trustStatus"] != "untrusted":
        raise AssertionError(hooks)
    hook = hooks[0]
    fingerprint = hook["currentHash"].split("/")
    with config.open("a", encoding="utf-8") as handle:
        handle.write(f"\n[hooks.state.{json.dumps(hook['key'])}]\ntrusted_hash = {json.dumps(fingerprint[0])}\n")
        if len(fingerprint) == 2:
            handle.write(f"trusted_content_hash = {json.dumps(fingerprint[1])}\n")


def captures(log):
    return {
        item["tool_use_id"]: item
        for item in (json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line)
    }


class DispatchAdmissionAcceptance(unittest.TestCase):
    def test_root_selects_same_model_custom_roles_in_either_submission_order(self):
        for reverse_order in (False, True):
            with self.subTest(reverse_order=reverse_order):
                self.run_scenario(reverse_order)

    def run_scenario(self, reverse_order):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        control = os.environ.get("CODEX_DISPATCH_CONTROL") == "1"
        with tempfile.TemporaryDirectory(prefix="codex-dispatch-admission-") as directory:
            base = Path(directory).resolve()
            checkout = base / "checkout"
            checkout.mkdir()
            subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ConcurrentDispatchResponses) as server:
                server.reverse_order = reverse_order
                server.children = queue.Queue()
                server.roots = queue.Queue()
                server.number_lock = threading.Lock()
                server.number = 0
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.assert_admission(executable, checkout, base, server, control)
                finally:
                    server.shutdown()

    def assert_admission(self, executable, checkout, base, server, control):
        profile = base / "profile"
        log = base / "dispatch.jsonl"
        gate = base / "allow-retry"
        config = write_dispatch_profile(profile, log, gate, server.server_port, control)
        trust_dispatch_hook(executable, profile, checkout, config)
        with contextlib.closing(AppServer(executable, profile, checkout)) as app:
            app.initialize()
            self.assertEqual([hook["trustStatus"] for hook in dispatch_hooks(app, checkout)], ["trusted"])
            thread = app.request("thread/start", {"cwd": str(checkout)})
            self.assertEqual(thread["sandbox"]["type"], "readOnly")
            thread_id = thread["thread"]["id"]
            self.assertEqual(app.turn(thread_id, INITIAL)["status"], "completed")

            first = server.roots.get_nowait()
            self.assert_native_role_tool(first)
            continuation = server.roots.get_nowait()
            results = tool_results(continuation)
            seen = captures(log)
            self.assertTrue({"review", "implement", "unmapped"} <= set(seen))
            self.assertTrue(set(CALLS) <= set(results))
            if not control:
                self.assert_runtime_metadata(seen, results, server)

            self.assertIn(HOLD_REASON, results["implement"])
            self.assertIn(UNKNOWN_REASON, results["unmapped"])
            missing = results["missing"]
            self.assertTrue(
                "nonexistent-fixture-role" in missing or UNKNOWN_REASON in missing,
                f"Absent role was not rejected: {missing}",
            )
            self.assert_child(server, "reviewer", thread_id)
            self.assertTrue(server.children.empty(), "A held or unresolved child started before retry.")

            gate.touch()
            self.assertEqual(app.turn(thread_id, RETRY)["status"], "completed")
            self.assert_child(server, "implementer", thread_id)
            self.assertTrue(server.children.empty(), "Unexpected child provider request.")
            if not control:
                retry = captures(log)["implement-retry"]
                self.assertEqual(retry["caller"]["agent_id"], seen["implement"]["caller"]["agent_id"])
                self.assertNotEqual(retry["dispatch"]["id"], seen["implement"]["dispatch"]["id"])
            print(f"reviewer then explicit implementer retry used {MODEL}, reverse={server.reverse_order}", flush=True)

    def assert_native_role_tool(self, request):
        tools = [
            item
            for tool in request["tools"] if tool.get("type") == "namespace" and tool.get("name") == "collaboration"
            for item in tool.get("tools", []) if item.get("name") == "spawn_agent"
        ]
        self.assertEqual(len(tools), 1)
        self.assertIn("agent_type", tools[0]["parameters"]["properties"])
        self.assertEqual(request["model"], MODEL)

    def assert_runtime_metadata(self, seen, results, server):
        for label, role in (("review", "reviewer"), ("implement", "implementer"), ("unmapped", "unmapped")):
            observed = seen[label]
            if "dispatch" not in observed or "caller" not in observed:
                self.assertIn(MISSING_EVIDENCE, results[label])
                self.assertTrue(server.children.empty())
                self.fail("Runtime omitted resolved dispatch and caller evidence before native child creation.")
            self.assertEqual(observed["tool_name"], "spawn_agent")
            self.assertEqual(observed["dispatch"]["resolved_profile"], role)
            self.assertTrue(observed["dispatch"]["id"])
            self.assertTrue(observed["caller"]["agent_id"])
        self.assertEqual(len({seen[label]["dispatch"]["id"] for label in CALLS[:3]}), 3)
        self.assertEqual(len({seen[label]["caller"]["agent_id"] for label in CALLS[:3]}), 1)

    def assert_child(self, server, role, thread_id):
        try:
            observed_role, model, parent = server.children.get(timeout=12)
        except queue.Empty:
            self.fail(f"No synthetic model request from the expected {role} child.")
        self.assertEqual((observed_role, model), (role, MODEL))
        if parent is not None:
            self.assertEqual(parent, thread_id)


if __name__ == "__main__":
    unittest.main()
