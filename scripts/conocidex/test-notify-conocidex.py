"""Exercise the service's notification against a disposable state directory and command stubs."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parent
NOTIFIER = SCRIPTS / "notify-conocidex.sh"
INVOCATION_ID = "0123456789abcdef0123456789abcdef"
OTHER_INVOCATION_ID = "11111111111111111111111111111111"
CANDIDATE = "abcdef0123456789abcdef0123456789abcdef01"
OLD_REVISION = "0123456789abcdef0123456789abcdef01234567"

STUB_NOTIFY = """\
import json
import os
from pathlib import Path
import sys

capture = Path(os.environ["FIXTURE_CAPTURE"])
with (capture / "notify.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if os.environ.get("FIXTURE_NOTIFY_ERROR"):
    print("synthetic notification daemon unavailable", file=sys.stderr)
    sys.exit(7)
"""

STUB_JOURNAL = """\
import json
import os
from pathlib import Path
import sys

capture = Path(os.environ["FIXTURE_CAPTURE"])
with (capture / "journal.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
print("Disposable journal lines for this service invocation")
"""

STUB_BUSCTL = """\
import os
from pathlib import Path
import sys

assert "NameHasOwner" in sys.argv[1:]
assert sys.argv[-1] == "org.freedesktop.Notifications"
daemon_ready = (Path(os.environ["FIXTURE_CAPTURE"]) / "daemon-ready").exists()
print("b false" if os.environ.get("FIXTURE_LOGGED_OUT") and not daemon_ready else "b true")
"""

STUB_GDBUS = """\
import os
from pathlib import Path
import sys

assert sys.argv[1] == "wait"
assert sys.argv[-1] == "org.freedesktop.Notifications"
invocation = os.environ.get("FIXTURE_PENDING_ON_READINESS")
if not invocation:
    sys.exit(1)
pending = Path(os.environ["CONOCIDEX_STATE_DIR"]) / "notifications" / f"{invocation}.pending"
pending.write_text("success\\nexited\\n0\\n")
(Path(os.environ["FIXTURE_CAPTURE"]) / "daemon-ready").touch()
"""


def create_stub(path, source):
    path.write_text(f"#!{sys.executable}\n{source}", encoding="utf-8")
    path.chmod(0o755)


class NotifyConocidex(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="conocidex-notify-test-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = self.root / "Conocidex & test data"
        self.reports = self.state / "notifications"
        self.reports.mkdir(parents=True)
        self.report = self.reports / INVOCATION_ID
        self.log = self.state / "logs" / "20261222T160000Z-42.log"
        self.log.parent.mkdir()
        self.log.write_text("Disposable updater log.\n", encoding="utf-8")

        tools = self.root / "bin"
        tools.mkdir()
        create_stub(tools / "notify-send", STUB_NOTIFY)
        create_stub(tools / "journalctl", STUB_JOURNAL)
        create_stub(tools / "busctl", STUB_BUSCTL)
        create_stub(tools / "gdbus", STUB_GDBUS)
        self.env = {
            "HOME": str(self.root),
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "CONOCIDEX_STATE_DIR": str(self.state),
            "CONOCIDEX_NOTIFY": "1",
            "FIXTURE_CAPTURE": str(self.root),
            "INVOCATION_ID": INVOCATION_ID,
        }

    def write_report(self, stage, *, revision=CANDIDATE, revision_kind="candidate", detail="",
                     log=None, invocation_id=INVOCATION_ID):
        log = self.log if log is None else log
        (self.reports / invocation_id).write_text(
            f"revision={revision}\nrevision_kind={revision_kind}\nstage={stage}\ndetail={detail}\nlog={log}\n",
            encoding="utf-8",
        )

    def run_notifier(self, result="success", *, exit_code="exited", exit_status="0", **extra_env):
        return subprocess.run(
            ["bash", str(NOTIFIER)],
            cwd=self.root,
            env=dict(self.env, SERVICE_RESULT=result, EXIT_CODE=exit_code, EXIT_STATUS=exit_status, **extra_env),
            capture_output=True,
            text=True,
            timeout=15,
        )

    def captured_calls(self, command):
        path = self.root / f"{command}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def flush_pending(self, **extra_env):
        return subprocess.run(
            ["bash", str(NOTIFIER), "--pending"],
            cwd=self.root,
            env=dict(self.env, INVOCATION_ID=OTHER_INVOCATION_ID, **extra_env),
            capture_output=True,
            text=True,
            timeout=15,
        )

    def assert_notification(self, result, outcome, revision, log, *, urgency="normal"):
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.captured_calls("notify")
        self.assertEqual(len(calls), 1, calls)
        arguments = calls[0]
        self.assertIn(f"Conocidex update {outcome}", arguments[-2])
        self.assertIn(f"--urgency={urgency}", arguments)
        message = arguments[-1]
        if revision:
            self.assertIn(revision, message.lower())
        self.assertIn(f'href="{log.as_uri()}"', message)
        self.assertTrue(
            any(log.as_uri() in arg for arg in arguments[:-2]),
            f"The desktop's link hint did not reference {log.as_uri()}: {arguments}",
        )
        return message

    def test_unit_dispatches_after_the_service_exits_without_masking_its_result(self):
        service = (SCRIPTS / "conocidex-update.service").read_text(encoding="utf-8")
        self.assertRegex(service, r"(?m)^ExecStopPost=\s*-.*notify-conocidex\.sh(?:\s|$)")

    def test_graphical_session_starts_the_pending_notification_delivery(self):
        service = (SCRIPTS / "conocidex-notifications.service").read_text(encoding="utf-8")
        self.assertRegex(service, r"(?m)^ExecStart=.*notify-conocidex\.sh --pending$")
        self.assertRegex(service, r"(?m)^WantedBy=graphical-session\.target$")

    def test_success_reports_the_built_revision_and_exact_log(self):
        self.write_report("complete")
        self.assert_notification(self.run_notifier(), "succeeded", CANDIDATE, self.log)
        self.assertEqual(self.captured_calls("journal"), [])

    def test_compiler_failure_uses_child_stage_and_names_a_recovery_step(self):
        self.write_report("build-preflight")
        self.report.with_suffix(".stage").write_text("compile\n", encoding="utf-8")
        result = self.run_notifier("exit-code", exit_status="41")
        body = self.assert_notification(result, "failed", CANDIDATE, self.log, urgency="critical")
        self.assertRegex(body.lower(), r"compil|rust|cargo")
        self.assertRegex(body.lower(), r"check|verify|fix")
        self.assertRegex(body.lower(), r"dependency|dependencies|disk|rustup")

    def test_regression_failure_points_to_first_failed_test_before_retrying(self):
        self.write_report("build-preflight")
        self.report.with_suffix(".stage").write_text("regression\n", encoding="utf-8")
        result = self.run_notifier("exit-code", exit_status="42")
        body = self.assert_notification(result, "failed", CANDIDATE, self.log, urgency="critical")
        self.assertIn("regression", body.lower())
        self.assertRegex(body.lower(), r"(first|fail(?:ed|ing)).{0,35}(test|fixture)")
        self.assertRegex(body.lower(), r"fix|reproduce|prepare-only")

    def test_publication_failure_requests_remote_ref_check_before_retry(self):
        self.write_report("publish")
        result = self.run_notifier("exit-code", exit_status="1")
        body = self.assert_notification(result, "failed", CANDIDATE, self.log, urgency="critical")
        self.assertRegex(body.lower(), r"publish|publication|push")
        self.assertRegex(body.lower(), r"remote.{0,24}(tips|refs|branch)")
        self.assertRegex(body.lower(), r"retry|rerun")

    def test_install_failure_distinguishes_published_candidate_from_active_installation(self):
        self.write_report("install", revision_kind="published")
        result = self.run_notifier("exit-code", exit_status="1")
        body = self.assert_notification(result, "failed", CANDIDATE, self.log, urgency="critical")
        self.assertIn("install", body.lower())
        self.assertRegex(body.lower(), r"installed|active|source-revision")
        self.assertRegex(body.lower(), r"permission|disk|path|space")

    def test_missing_run_report_exports_only_this_invocations_journal(self):
        self.write_report("complete", revision=OLD_REVISION, invocation_id=OTHER_INVOCATION_ID)
        result = self.run_notifier("timeout", exit_code="killed", exit_status="TERM")
        fallback = self.log.parent / f"notification-{INVOCATION_ID}.log"
        body = self.assert_notification(result, "failed", None, fallback, urgency="critical")
        self.assertRegex(body.lower(), r"revision.{0,25}(unknown|unavailable|not selected)")
        self.assertNotIn(OLD_REVISION, body)
        self.assertRegex(body.lower(), r"start|preflight")
        self.assertRegex(body.lower(), r"check|inspect|review")
        calls = self.captured_calls("journal")
        self.assertEqual(len(calls), 1, calls)
        for key in ("_SYSTEMD_INVOCATION_ID", "USER_INVOCATION_ID"):
            self.assertIn(f"{key}={INVOCATION_ID}", calls[0])
        self.assertNotIn(OTHER_INVOCATION_ID, " ".join(calls[0]))
        self.assertIn("Disposable journal lines", fallback.read_text(encoding="utf-8"))

    def test_link_fallback_preserves_failure_stage_when_dated_log_is_missing(self):
        self.write_report("rebase", detail="feature/<fake>&branch")
        self.log.unlink()
        result = self.run_notifier("exit-code", exit_status="1")
        fallback = self.log.parent / f"notification-{INVOCATION_ID}.log"
        body = self.assert_notification(result, "failed", CANDIDATE, fallback, urgency="critical")
        self.assertRegex(body.lower(), r"rebas(e|ing)")
        self.assertNotRegex(body, r"<fake>")
        self.assertRegex(body.lower(), r"conflict|prepare-only")

    def test_unavailable_notification_daemon_does_not_fail_the_completion_hook(self):
        self.write_report("complete")
        result = self.run_notifier(FIXTURE_NOTIFY_ERROR="1")
        self.assert_notification(result, "succeeded", CANDIDATE, self.log)
        self.assertRegex(f"{result.stdout}\n{result.stderr}".lower(), r"notifi.{0,45}(unavailable|failed|queued)")
        pending = self.report.with_suffix(".pending")
        self.assertTrue(pending.is_file())
        self.assertEqual(pending.read_text(encoding="utf-8").splitlines(), ["success", "exited", "0"])

    def test_graphical_login_retries_queued_failure_once_with_the_original_log(self):
        self.write_report("publish")
        result = self.run_notifier("exit-code", exit_status="1", FIXTURE_NOTIFY_ERROR="1")
        self.assert_notification(result, "failed", CANDIDATE, self.log, urgency="critical")
        self.write_report("complete", revision=OLD_REVISION, invocation_id=OTHER_INVOCATION_ID)

        for _ in range(2):
            replay = self.flush_pending()
            self.assertEqual(replay.returncode, 0, replay.stderr)

        calls = self.captured_calls("notify")
        self.assertEqual(len(calls), 2, calls)
        first_attempt, delivered = calls
        self.assertIn("Conocidex update failed", delivered[-2])
        self.assertIn(CANDIDATE, delivered[-1])
        self.assertNotIn(OLD_REVISION, delivered[-1])
        self.assertEqual(delivered, first_attempt)

    def test_logged_out_delivery_is_queued_until_a_desktop_is_available(self):
        self.write_report("complete")
        result = self.run_notifier(FIXTURE_LOGGED_OUT="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.captured_calls("notify"), [])
        pending = self.report.with_suffix(".pending")
        self.assertTrue(pending.is_file())

        replay = self.flush_pending(FIXTURE_LOGGED_OUT="1")
        self.assertEqual(replay.returncode, 0, replay.stderr)
        self.assertEqual(self.captured_calls("notify"), [])
        self.assertTrue(pending.is_file())

        self.assert_notification(self.flush_pending(), "succeeded", CANDIDATE, self.log)
        self.assertFalse(pending.exists())

    def test_login_delivers_a_run_queued_during_desktop_startup(self):
        self.write_report("complete")
        pending = self.report.with_suffix(".pending")
        self.assertFalse(pending.exists())
        result = self.flush_pending(FIXTURE_LOGGED_OUT="1", FIXTURE_PENDING_ON_READINESS=INVOCATION_ID)
        self.assert_notification(result, "succeeded", CANDIDATE, self.log)
        self.assertFalse(pending.exists())
        self.assert_notification(self.flush_pending(), "succeeded", CANDIDATE, self.log)


if __name__ == "__main__":
    unittest.main()
