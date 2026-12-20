"""Check guide delivery against the full HTTP request that produced a patch.

Run with CODEX_TEST_BIN set to an absolute path to the downstream CLI.
The proposed opt-in is guideRequirements on a v2 PreToolUse command
handler. The fixture uses fresh root threads and a loopback Responses
endpoint. No model service or account credentials are used.
"""

import contextlib
from dataclasses import dataclass
import hashlib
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

from stock_approval_test import find_pre_tool_hook
from stock_approval_test import trust_ask_fixture
from stock_outcome_test import AppServer
from stock_outcome_test import ScriptedResponses
from stock_outcome_test import final_item
from stock_outcome_test import write_profile


CODING_OLD = "Coding revision one\nCODING-OLD-F4FE\n"
CODING_PARTIAL = "Coding revision two\nCODING-FIRST-3FA9\n"
CODING_CURRENT = CODING_PARTIAL + "CODING-LAST-1D4B\n"
WRITING_CURRENT = "Writing revision one\nWRITING-7CFA\n"
CANARIES = ("CODING-OLD-F4FE", "CODING-FIRST-3FA9", "CODING-LAST-1D4B", "WRITING-7CFA")
SOURCE = "src/edit.rs"
DOCUMENTATION = "docs/edit.md"
INITIAL = "base\n"
UPDATED = "updated\n"
PATCH = f"""*** Begin Patch
*** Update File: {SOURCE}
@@
-base
+updated
*** Update File: {DOCUMENTATION}
@@
-base
+updated
*** End Patch"""
DENIAL = "The guide checks require confirmation of both revisions"


@dataclass(frozen=True)
class GuideCase:
    label: str
    preload: str
    coding: bool
    writing: bool


CASES = (
    GuideCase("coding-only", CODING_CURRENT, coding=True, writing=False),
    GuideCase("partial-coding", WRITING_CURRENT + "\n" + CODING_OLD + "\n" + CODING_PARTIAL,
              coding=False, writing=True),
    GuideCase("complete", CODING_CURRENT + "\n" + WRITING_CURRENT, coding=True, writing=True),
)


def guide_requirements(profile):
    directory = profile / "guides"
    directory.mkdir()
    entries = []
    for name, revision, body in (("coding", "r2", CODING_CURRENT), ("writing", "r1", WRITING_CURRENT)):
        path = directory / f"{name}.md"
        contents = body.encode()
        path.write_bytes(contents)
        entries.append({
            "id": name, "revision": revision, "path": str(path),
            "sha256": hashlib.sha256(contents).hexdigest(),
        })
    return entries


def write_guide_profile(profile, log, port):
    config = write_profile(profile, log, port)
    settings = config.read_text(encoding="utf-8")
    config.write_text(
        settings.replace("gpt-5.4", "gpt-5.5")
        .replace('"never"', '"on-request"')
        .replace('"read-only"', '"workspace-write"'),
        encoding="utf-8",
    )
    script = profile / "capture.py"
    script.write_text(
        """import json
from pathlib import Path
import sys

payload = json.load(sys.stdin)
with Path(sys.argv[1]).open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(payload) + "\\n")
required = {("coding", "r2"), ("writing", "r1")}
confirmed = {(entry["id"], entry["revision"]) for entry in payload.get("guides", [])
             if entry.get("delivery") == "confirmed"}
if not required <= confirmed:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": sys.argv[2],
    }}))
""",
        encoding="utf-8",
    )
    command = shlex.join([sys.executable, "-B", str(script), str(log), DENIAL])
    handler = {
        "type": "command", "command": command, "inputVersion": 2,
        "guideRequirements": guide_requirements(profile),
    }
    hooks = {"hooks": {"PreToolUse": [{"matcher": "^apply_patch$", "hooks": [handler]}]}}
    (profile / "hooks.json").write_text(json.dumps(hooks), encoding="utf-8")
    return config


def setup_checkout(base, case):
    checkout = base / case.label
    checkout.mkdir()
    subprocess.run(["git", "init", "--quiet", str(checkout)], check=True, timeout=10)
    for relative in (SOURCE, DOCUMENTATION):
        path = checkout / relative
        path.parent.mkdir()
        path.write_text(INITIAL, encoding="utf-8")
    return checkout


def patch_item(label):
    return {
        "type": "custom_tool_call", "id": f"ct_{label}", "call_id": label,
        "name": "apply_patch", "input": PATCH, "status": "completed",
    }


def developer_spans(request):
    return [
        part["text"]
        for item in request["input"]
        if item.get("role") == "developer" and isinstance(item.get("content"), list)
        for part in item["content"]
        if part.get("type") == "input_text"
    ]


def guide_status(present):
    return "confirmed" if present else "absent"


class GuideDeliveryAcceptance(unittest.TestCase):
    def test_patch_evidence_matches_complete_revisions_in_its_own_http_request(self):
        executable = os.environ.get("CODEX_TEST_BIN", "/usr/bin/codex")
        with tempfile.TemporaryDirectory(prefix="codex-guide-delivery-") as directory:
            base = Path(directory).resolve()
            checkouts = [setup_checkout(base, case) for case in CASES]
            profile = base / "profile"
            log = base / "guide-evidence.jsonl"
            with http.server.ThreadingHTTPServer(("127.0.0.1", 0), ScriptedResponses) as server:
                server.script = queue.Queue()
                server.requests = queue.Queue()
                threading.Thread(target=server.serve_forever, daemon=True).start()
                try:
                    self.run_calls(executable, profile, log, checkouts, server)
                finally:
                    server.shutdown()

            self.assertTrue(server.script.empty())
            self.assertEqual(server.requests.qsize(), 2 * len(CASES))
            requests = [server.requests.get_nowait() for _ in range(2 * len(CASES))]
            captures = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line]
            self.assertEqual([capture["tool_use_id"] for capture in captures], [case.label for case in CASES])

            observations = [
                self.assert_http_oracle(case, request)
                for case, request in zip(CASES, requests[::2], strict=True)
            ]
            for capture in captures:
                self.assertEqual((capture["hook_event_name"], capture["tool_name"]), ("PreToolUse", "apply_patch"))
                for canary in CANARIES:
                    self.assertNotIn(canary, json.dumps(capture))
            print("Verified HTTP input cases and captured three patch hook invocations.", flush=True)

            for case, capture, expected, checkout, continuation in zip(
                CASES, captures, observations, checkouts, requests[1::2], strict=True
            ):
                with self.subTest(case=case.label):
                    if "guides" not in capture:
                        self.assert_stock_fallback(case, checkout, continuation)
                        self.fail("Patch hook did not receive per-guide delivery metadata.")
                    self.assert_candidate_evidence(capture, expected)
                    observed = UPDATED if case.coding and case.writing else INITIAL
                    for relative in (SOURCE, DOCUMENTATION):
                        self.assertEqual((checkout / relative).read_text(encoding="utf-8"), observed)

            if any("guides" not in capture for capture in captures):
                return
            callers = {capture["caller"]["agent_id"] for capture in captures}
            self.assertEqual(len(callers), len(CASES))
            self.assertTrue(all(callers))
            sends = {capture["input_ref"]["send_id"] for capture in captures}
            self.assertTrue(all(sends))
            self.assertEqual(len(sends), len(CASES))

    def run_calls(self, executable, profile, log, checkouts, server):
        config = write_guide_profile(profile, log, server.server_port)
        trust_ask_fixture(executable, profile, checkouts[0], config)
        with contextlib.closing(AppServer(executable, profile, checkouts[0])) as app:
            app.initialize()
            for index, (case, checkout) in enumerate(zip(CASES, checkouts, strict=True)):
                self.assertEqual(find_pre_tool_hook(app, checkout)["trustStatus"], "trusted")
                thread = app.request("thread/start", {"cwd": str(checkout), "developerInstructions": case.preload})
                self.assertEqual(thread["sandbox"]["type"], "workspaceWrite")
                server.script.put((index * 2, patch_item(case.label)))
                server.script.put((index * 2 + 1, final_item(case.label)))
                result = app.turn(thread["thread"]["id"], "Update both synthetic example files.")
                self.assertEqual(result["status"], "completed")

    def assert_http_oracle(self, case, request):
        self.assertFalse(request.get("previous_response_id"))
        spans = developer_spans(request)
        self.assertTrue(any(case.preload in span for span in spans))
        present_coding = any(CODING_CURRENT in span for span in spans)
        present_writing = any(WRITING_CURRENT in span for span in spans)
        self.assertEqual((present_coding, present_writing), (case.coding, case.writing))
        if case.label == "partial-coding":
            self.assertTrue(any(CODING_OLD in span and CODING_PARTIAL in span for span in spans))
        return {
            ("coding", "r2", guide_status(present_coding)),
            ("writing", "r1", guide_status(present_writing)),
        }

    def assert_stock_fallback(self, case, checkout, continuation):
        for relative in (SOURCE, DOCUMENTATION):
            self.assertEqual((checkout / relative).read_text(encoding="utf-8"), INITIAL)
        outputs = [
            item.get("output") for item in continuation["input"]
            if item.get("call_id") == case.label and item.get("type") == "custom_tool_call_output"
        ]
        self.assertEqual(len(outputs), 1)
        self.assertIn(DENIAL, str(outputs[0]))

    def assert_candidate_evidence(self, payload, expected):
        self.assertIsNone(payload.get("transcript_path"))
        self.assertTrue(payload["input_ref"]["request_id"])
        self.assertGreaterEqual(payload["input_ref"]["attempt"], 1)
        self.assertEqual(len(payload["guides"]), 2)
        self.assertEqual(set().union(*(set(entry) for entry in payload["guides"])), {"id", "revision", "delivery"})
        reported = {(entry["id"], entry["revision"], entry["delivery"]) for entry in payload["guides"]}
        self.assertEqual(reported, expected)
        self.assertEqual({path["path"] for path in payload["paths"]}, {SOURCE, DOCUMENTATION})


if __name__ == "__main__":
    unittest.main()
