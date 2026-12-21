"""Check how a trusted prompt hook affects outgoing model requests."""

import os
import unittest

from runtime_fixture import call, fixture, records, text_input

PROMPT = "Synthetic request to test the reasoning effort hook."
FEATURE = "\n[features]\nreasoning_effort_override = true\n"


def hook(effort, *, block=False):
    output = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "reasoningEffort": effort,
        },
    }
    if block:
        output.update(decision="block", reason="Fixture blocked the opening prompt.")
    return [("UserPromptSubmit", None, output)]


def thread_with_high_effort(app, workspace):
    return app.request("thread/start", {
        "cwd": str(workspace),
        "config": {"model_reasoning_effort": "high"},
    })["thread"]["id"]


def turn(app, thread, prompt, **options):
    app.request("turn/start", {"threadId": thread, "input": [text_input(prompt)], **options})
    while True:
        event = app.receive()
        if event.get("method") == "turn/completed" and event["params"]["threadId"] == thread:
            return event["params"]["turn"]


def effective_effort(request):
    for item in reversed(request["input"]):
        if item["type"] == "configuration_update" and item.get("reasoning"):
            return item["reasoning"]["effort"]
    return request["reasoning"]["effort"]


class PromptEffort(unittest.TestCase):
    def setUp(self):
        self.binary = os.environ["CODEX_TEST_BINARY"]

    def test_effort_reaches_each_request_of_the_turn_and_expires(self):
        def respond(_request, attempt):
            if attempt == 0:
                return [call("shell", "exec_command", {"cmd": "printf fixture", "login": False})]
            return []

        with fixture(self.binary, respond, hook("low"), FEATURE) as (
            app, workspace, _profile, log, requests,
        ):
            thread = thread_with_high_effort(app, workspace)
            self.assertEqual(turn(app, thread, PROMPT)["status"], "completed")
            self.assertEqual([effective_effort(request) for request in requests], ["low", "low"])
            first = records(log)
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["prompt"], PROMPT)
            self.assertIn("low", first[0]["supported_reasoning_efforts"])

            scheduled = turn(app, thread, "A scheduled follow-up.", turnTrigger="automation")
            self.assertEqual(scheduled["status"], "completed")
            self.assertEqual([effective_effort(request) for request in requests], ["low", "low", "high"])
            self.assertNotIn("supported_reasoning_efforts", records(log)[-1])

    def test_unsupported_effort_leaves_the_session_effort_in_effect(self):
        with fixture(self.binary, lambda *_: [], hook("fixture-unsupported"), FEATURE) as (
            app, workspace, _profile, log, requests,
        ):
            app.run_turn(thread_with_high_effort(app, workspace), [text_input(PROMPT)])
            self.assertEqual([effective_effort(request) for request in requests], ["high"])
            self.assertEqual(records(log)[0]["prompt"], PROMPT)

    def test_blocked_prompt_does_not_reach_the_provider(self):
        with fixture(self.binary, lambda *_: [], hook("low", block=True), FEATURE) as (
            app, workspace, _profile, log, requests,
        ):
            turn(app, thread_with_high_effort(app, workspace), PROMPT)
            self.assertEqual(records(log)[0]["prompt"], PROMPT)
            self.assertEqual(requests, [])


if __name__ == "__main__":
    unittest.main()
