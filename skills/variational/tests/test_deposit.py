import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import deposit as d

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts", "deposit.py")
KEY = "var:fund:5usd:20261217-1200:deposit"
NEXT = "Now call follow_up with action \"schedule\", pid 4242"


class Done:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout
        self.returncode = returncode


def status_run(body, calls=None):
    def run(argv, **kw):
        if calls is not None:
            calls.append((list(argv), kw.get("env") or {}))
        return Done(json.dumps(body) if isinstance(body, dict) else body, 1)

    return run


class CheckTableTest(unittest.TestCase):
    def picture(self, body):
        return d.check(KEY, "5", "0.1", env={}, run=status_run(body))

    def test_pending_approval_moves_nothing(self):
        self.assertEqual(self.picture({"status": "pending_approval"}), {"updates": [], "final": False})

    def test_queued_moves_nothing(self):
        self.assertEqual(self.picture({"status": "queued"}), {"updates": [], "final": False})

    def test_running_is_active(self):
        self.assertEqual(
            self.picture({"status": "running"}),
            {"updates": [{"stage": {"index": 0, "state": "active"}}], "final": False},
        )

    def test_done_is_done_with_amount_less_fee(self):
        got = self.picture({"status": "done", "summary": "Deposited 5 USDC into Variational."})
        self.assertEqual(
            got,
            {
                "updates": [{"stage": {"index": 0, "state": "done"}, "received": {"amount": "4.9", "symbol": "USDC"}}],
                "final": True,
            },
        )

    def test_done_without_a_readable_fee_has_no_received(self):
        got = d.check(KEY, "5", "unknown", env={}, run=status_run({"status": "done"}))
        self.assertEqual(got, {"updates": [{"stage": {"index": 0, "state": "done"}}], "final": True})

    def failure(self, body):
        got = self.picture(body)
        self.assertTrue(got["final"])
        self.assertEqual(len(got["updates"]), 1)
        update = got["updates"][0]
        self.assertEqual(update["stage"], {"index": 0, "state": "failed"})
        self.assertEqual(update["failure"]["amount"], {"amount": "5", "symbol": "USDC"})
        return update["failure"]

    def test_not_done_fails_at_source(self):
        f = self.failure({"status": "not_done", "summary": "Butler's wallet has 1 USDC on Arbitrum"})
        self.assertEqual((f["moneyAt"], f["reasonCode"]), ("source", "depositNotDone"))
        self.assertEqual(f["moneyAtLabel"], "Your wallet on Arbitrum")
        self.assertEqual(f["reason"], "Butler's wallet has 1 USDC on Arbitrum")

    def test_rejected_fails_at_source(self):
        f = self.failure({"status": "rejected", "summary": "the owner declined the card; nothing was done"})
        self.assertEqual((f["moneyAt"], f["reasonCode"]), ("source", "cardRejected"))

    def test_expired_card_fails_at_source(self):
        f = self.failure({"status": "failed", "code": "SITE_CARD_EXPIRED"})
        self.assertEqual((f["moneyAt"], f["reasonCode"]), ("source", "cardExpired"))
        self.assertNotIn("reason", f)

    def test_failed_run_is_in_transit(self):
        f = self.failure({"status": "failed", "code": "SITE_FAILED", "summary": "x" * 400})
        self.assertEqual((f["moneyAt"], f["reasonCode"]), ("inTransit", "depositFailed"))
        self.assertEqual(f["moneyAtLabel"], "Arbitrum")
        self.assertEqual(len(f["reason"]), d.REASON_MAX)

    def test_unknown_is_in_transit(self):
        f = self.failure({"status": "unknown", "summary": "the outcome is unclear"})
        self.assertEqual((f["moneyAt"], f["reasonCode"]), ("inTransit", "outcomeUnknown"))

    def test_unreadable_answers_raise(self):
        for body in (
            {"status": "unknown_outcome"},
            {"status": "not_found"},
            {"status": "unrecognized"},
            {},
            "not json",
            "",
        ):
            with self.subTest(body=body):
                with self.assertRaises(d.Unreadable):
                    self.picture(body)

    def test_missing_acp_is_unreadable(self):
        def run(argv, **kw):
            raise FileNotFoundError("acp")

        with self.assertRaises(d.Unreadable):
            d.check(KEY, "5", "0.1", env={}, run=run)

    def test_timeout_is_unreadable(self):
        def run(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 30)

        with self.assertRaises(d.Unreadable):
            d.check(KEY, "5", "0.1", env={}, run=run)

    def test_check_is_one_status_read(self):
        calls = []
        d.check(KEY, "5", "0.1", env={"PATH": "/bin"}, run=status_run({"status": "running"}, calls))
        self.assertEqual(len(calls), 1)
        argv, env = calls[0]
        self.assertEqual(argv, ["acp", "site", "status", KEY, "--json"])
        self.assertEqual(env["BUTLER_SITE_WAIT_MS"], "0")
        self.assertEqual(env["BUTLER_OUTPUT"], "json")

    def test_check_cli_exits_non_zero_when_unreadable(self):
        with tempfile.TemporaryDirectory() as bin_dir:
            write_bin(bin_dir, "acp", "echo 'oops'\nexit 1\n")
            res = subprocess.run(
                [sys.executable, SCRIPT, "--check", "--amount", "5", "--fee", "0.1", "--idempotency-key", KEY],
                capture_output=True,
                text=True,
                env={**os.environ, "PATH": bin_dir + os.pathsep + os.environ.get("PATH", "")},
            )
        self.assertEqual(res.returncode, 1)
        self.assertEqual(res.stdout, "")

    def test_check_cli_prints_the_picture(self):
        with tempfile.TemporaryDirectory() as bin_dir:
            write_bin(bin_dir, "acp", "echo '{\"idempotencyKey\": \"k\", \"status\": \"running\"}'\nexit 0\n")
            res = subprocess.run(
                [sys.executable, SCRIPT, "--check", "--amount", "5", "--fee", "0.1", "--idempotency-key", KEY],
                capture_output=True,
                text=True,
                env={**os.environ, "PATH": bin_dir + os.pathsep + os.environ.get("PATH", "")},
            )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout)["updates"], [{"stage": {"index": 0, "state": "active"}}])


def write_bin(directory, name, body):
    path = os.path.join(directory, name)
    with open(path, "w") as handle:
        handle.write("#!/bin/sh\n" + body)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


FAKE_ACP = textwrap.dedent(
    """\
    echo "filed $*" >> "$LOG"
    echo "Filed for your approval: the card is in this chat."
    echo "approvalId: 77"
    i=0
    while [ ! -f "$LOG.started" ] && [ $i -lt 20 ]; do sleep 0.1; i=$((i+1)); done
    if [ -f "$LOG.started" ]; then echo "acp saw start" >> "$LOG"; fi
    echo "still pending_approval after waiting. Do NOT re-run it."
    exit ${ACP_EXIT:-0}
    """
)

FAKE_ACP_REFUSED = textwrap.dedent(
    """\
    echo "filed $*" >> "$LOG"
    echo "SITE_WITHDRAWAL_LANDING: a withdrawal is landing" >&2
    exit 1
    """
)

FAKE_ACTIVITY = textwrap.dedent(
    """\
    echo "start $*" >> "$LOG"
    touch "$LOG.started"
    printf '%s\\n' "$ACTIVITY_ANSWER"
    exit ${ACTIVITY_EXIT:-0}
    """
)

GOOD_ANSWER = json.dumps(
    {"ok": True, "enabled": True, "activityId": "a-1", "ref": KEY, "watch": {"pid": 4242, "log": "/x", "next": NEXT}}
)


class FileDepositTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = os.path.join(self.tmp.name, "bin")
        os.mkdir(self.bin)
        self.log = os.path.join(self.tmp.name, "log")
        open(self.log, "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def run_script(self, acp=FAKE_ACP, activity=FAKE_ACTIVITY, answer=GOOD_ANSWER, extra=None):
        write_bin(self.bin, "acp", acp)
        if activity is not None:
            write_bin(self.bin, "bevo-activity", activity)
        env = {
            "PATH": self.bin + os.pathsep + "/usr/bin:/bin",
            "LOG": self.log,
            "ACTIVITY_ANSWER": answer,
            "HOME": self.tmp.name,
        }
        env.update(extra or {})
        res = subprocess.run(
            [sys.executable, SCRIPT, "--amount", "5", "--fee", "0.1", "--idempotency-key", KEY],
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
        )
        with open(self.log) as handle:
            return res, handle.read().splitlines()

    def acp_lines(self, out):
        return [line for line in out.splitlines() if not line.startswith("{")]

    def test_files_the_same_command_and_starts_after_the_card_is_filed(self):
        res, log = self.run_script()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(log[0], "filed site variational deposit --amount 5 --fee 0.1 --idempotency-key " + KEY)
        self.assertTrue(log[1].startswith("start start --ref " + KEY + " --spec "))
        self.assertEqual(log[2], "acp saw start")
        start = log[1]
        self.assertIn("--approval-id 77 --watch --every 20 --deadline-min 60 -- ", start)
        self.assertIn(SCRIPT.split(os.sep)[-1] + " --check --amount 5 --fee 0.1 --idempotency-key " + KEY, start)
        self.assertNotIn("--card-stage", start)
        spec = json.loads(start.split(" --spec ")[1].split(" --approval-id ")[0])
        self.assertEqual(spec["title"], {"key": "deposit", "venue": "Variational"})
        self.assertEqual(spec["stages"], [{"key": "deposit", "venue": "Variational"}])
        self.assertEqual(spec["amount"], {"amount": "5", "symbol": "USDC"})
        self.assertNotIn("expectMinutes", spec)
        lines = res.stdout.splitlines()
        self.assertEqual(
            lines[:3],
            [
                "Filed for your approval: the card is in this chat.",
                "approvalId: 77",
                "still pending_approval after waiting. Do NOT re-run it.",
            ],
        )
        last = json.loads(lines[-1])
        self.assertEqual(last["liveActivity"], {"activityId": "a-1"})
        self.assertTrue(last["data"]["next"].endswith(NEXT))
        self.assertIn("acp site status " + KEY, last["data"]["next"])

    def baseline(self):
        res, log = self.run_script(activity=None)
        self.assertEqual([line for line in log if line.startswith("start")], [])
        return res

    def test_no_helper_changes_nothing(self):
        res = self.baseline()
        self.assertEqual(res.returncode, 0)
        self.assertEqual(
            res.stdout.splitlines(),
            [
                "Filed for your approval: the card is in this chat.",
                "approvalId: 77",
                "still pending_approval after waiting. Do NOT re-run it.",
            ],
        )

    def test_failing_helper_changes_nothing(self):
        want = self.baseline().stdout
        for answer, code in (
            (GOOD_ANSWER, 1),
            (json.dumps({"ok": True, "enabled": False, "activityId": None}), 0),
            (json.dumps({"ok": True, "enabled": False, "activityId": None, "duty": True}), 0),
            (json.dumps({"ok": False, "error": "unknown_outcome"}), 0),
            (json.dumps({"ok": True, "enabled": True, "activityId": "a-1"}), 0),
            ("not json", 0),
        ):
            with self.subTest(answer=answer, code=code):
                os.path.exists(self.log + ".started") and os.unlink(self.log + ".started")
                res, _ = self.run_script(answer=answer, extra={"ACTIVITY_EXIT": str(code)})
                self.assertEqual(res.returncode, 0)
                self.assertEqual(res.stdout, want)

    def test_helper_that_hangs_changes_nothing(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

        got = d.start_card(KEY, "5", "0.1", "77", {"PATH": "/x"}, run=run, which=lambda name, path=None: "/x/bevo-activity")
        self.assertIsNone(got)
        self.assertEqual(len(calls), 1)

    def test_duty_never_starts(self):
        res, log = self.run_script(extra={"BEVO_SESSION_ID": "agent:main:bevo:duty:1234"})
        self.assertEqual(res.returncode, 0)
        self.assertEqual([line for line in log if line.startswith("start")], [])
        self.assertFalse(any(line.startswith("{") for line in res.stdout.splitlines()))

    def test_refused_filing_never_starts(self):
        res, log = self.run_script(acp=FAKE_ACP_REFUSED)
        self.assertEqual(res.returncode, 1)
        self.assertEqual([line for line in log if line.startswith("start")], [])
        self.assertEqual(res.stdout, "")
        self.assertIn("SITE_WITHDRAWAL_LANDING", res.stderr)

    def test_acp_failure_keeps_its_code_and_prints_no_card_line(self):
        res, log = self.run_script(extra={"ACP_EXIT": "1"})
        self.assertEqual(res.returncode, 1)
        self.assertFalse(any(line.startswith("{") for line in res.stdout.splitlines()))

    def test_no_start_before_the_approval_line(self):
        started = []
        lines = ["idempotencyKey: " + KEY + "\n", "Filed for your approval\n", "approvalId: 9\n", "done\n"]
        seen = []

        class Proc:
            def __init__(self):
                self.stdout = self

            def __iter__(self):
                for line in lines:
                    seen.append(line)
                    yield line

            def wait(self):
                return 0

        def start(key, amount, fee, approval_id, env):
            started.append((len(seen), approval_id))
            return None

        out = io.StringIO()
        code = d.deposit(KEY, "5", "0.1", env={}, out=out, popen=lambda *a, **k: Proc(), start=start)
        self.assertEqual(code, 0)
        self.assertEqual(started, [(3, "9")])
        self.assertEqual(out.getvalue(), "".join(lines))

    def test_missing_acp(self):
        def popen(*a, **k):
            raise FileNotFoundError("acp")

        out = io.StringIO()
        self.assertEqual(d.deposit(KEY, "5", "0.1", env={}, out=out, popen=popen), 1)
        self.assertEqual(out.getvalue(), "")

    def test_odd_amount_files_without_a_card(self):
        self.assertIsNone(
            d.start_card(KEY, "1e3", "0.1", "77", {}, run=None, which=lambda name, path=None: "/x/bevo-activity")
        )


if __name__ == "__main__":
    unittest.main()
