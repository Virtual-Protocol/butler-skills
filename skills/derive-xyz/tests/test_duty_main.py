"""A duty its owner filed on their main wallet trades their own Derive account, as a chat does; a duty
that only lacks its wallet still may only read."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
import derive  # noqa: E402
import rail  # noqa: E402

MAIN = {"id": "svc-1", "env": {"SPEND_FROM": "main"}, "isDedicatedAllowance": False}
OWN = {"walletId": "w-1", "address": "0x" + "2" * 40, "chainType": "ethereum", "status": "active", "boundDutyId": "svc-1"}
BUY = ["buy", "--instrument", "ETH-20270129-5000-C", "--size", "1", "--max-cost", "5", "--idempotency-key", "k"]
CLOSE = ["close", "--instrument", "ETH-20270129-5000-C", "--size", "1", "--min-proceeds", "1", "--idempotency-key", "k"]


class OnTheMainWallet(unittest.TestCase):
    def go(self, argv, duties=(MAIN,), wallets=(), env=None):
        """(exit code, answer, what the command ran with or None)."""
        ran = []

        def command(args):
            ran.append({"wallet": rail.WALLET["override"], "auto": rail.AUTO_EXECUTE, "in_duty": rail.IN_DUTY,
                        "on_main": rail.ON_MAIN, "reports": derive.reports_copy(), "leader": derive.leader_duty()})
            return {"venue": "derive"}

        def run_json(argv, what):
            rows = {"/wallets": ("wallets", wallets), "/duties": ("duties", duties)}[argv[2]]
            if rows[1] is None:
                raise rail.Unreadable("down")
            return {rows[0]: list(rows[1])}
        out = io.StringIO()
        env = {"BEVO_SERVICE_ID": "svc-1", "BEVO_SESSION_ID": "agent:main:bevo:duty:svc-1"} if env is None else env
        names = ("trade", "login", "deposit", "withdraw", "cancel", "home")
        with mock.patch.dict(os.environ, env), mock.patch.object(rail, "run_json", run_json), \
                mock.patch.object(rail, "resume_watches", lambda: None), mock.patch.object(rail, "_after", lambda *a: None), \
                mock.patch.dict(rail.WALLET, {"override": None}), \
                contextlib.ExitStack() as stack, contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            for name in ("BEVO_SERVICE_ID", "BEVO_SESSION_ID", "BEVO_COPY_SKILLS", "BEVO_VERIFY"):
                if name not in env:
                    os.environ.pop(name, None)
            for name in names:
                stack.enter_context(mock.patch.object(derive, name, command))
            code = derive.main(argv)
        self.addCleanup(setattr, rail, "ON_MAIN", False)
        self.addCleanup(setattr, rail, "IN_DUTY", False)
        self.addCleanup(setattr, rail, "AUTO_EXECUTE", False)
        return code, json.loads(out.getvalue()), ran[0] if ran else None

    def test_it_buys_and_sells_as_the_main_wallet_and_says_so(self):
        for argv in (BUY, CLOSE, ["setup"]):
            code, out, ran = self.go(argv)
            self.assertEqual((code, out["walletScope"]), (0, "main"), argv)
            self.assertEqual((ran["wallet"], ran["auto"], ran["in_duty"], ran["on_main"]), (None, False, True, True))

    def test_its_trades_are_never_offered_for_copying(self):
        _, _, ran = self.go(BUY)
        self.assertEqual((ran["reports"], ran["leader"]), (False, False))

    def test_a_duty_that_only_lacks_its_wallet_is_refused(self):
        for duty in ({**MAIN, "env": {"SPEND_FROM": "own"}}, {**MAIN, "env": None}, {**MAIN, "env": {}},
                     {**MAIN, "isDedicatedAllowance": True}):
            code, out, ran = self.go(BUY, duties=[duty])
            self.assertEqual((code, out["ok"], ran), (2, False, None), duty)

    def test_another_dutys_mark_does_not_count(self):
        code, _, ran = self.go(BUY, duties=[{**MAIN, "id": "svc-2"}, {**MAIN, "env": {"SPEND_FROM": "own"}}])
        self.assertEqual((code, ran), (2, None))

    def test_unread_it_does_nothing_and_may_try_again(self):
        for duties, wallets in ((None, ()), ((), ()), ((MAIN,), None)):
            code, out, ran = self.go(BUY, duties=duties, wallets=wallets)
            self.assertEqual((code, out["error"]["code"], ran), (1, "unreadable", None))

    def test_its_own_wallet_wins_over_the_mark(self):
        code, out, ran = self.go(BUY, wallets=[OWN])
        self.assertEqual((code, ran["wallet"].lower(), ran["auto"], ran["on_main"]), (0, OWN["address"], True, False))
        self.assertNotIn("walletScope", out)

    def test_sending_home_still_needs_its_own_wallet(self):
        code, _, ran = self.go(["home", "--idempotency-key", "k"])
        self.assertEqual((code, ran), (2, None))

    def test_a_chat_is_unchanged(self):
        code, out, ran = self.go(BUY, env={})
        self.assertEqual((code, ran["in_duty"], ran["on_main"]), (0, False, False))
        self.assertNotIn("walletScope", out)

    def test_its_key_is_kept_as_the_main_wallets_and_no_background_run_starts(self):
        seen = []

        def fake(argv, **kw):
            seen.append(argv)
            os.write(int(argv[argv.index("--fd") + 1]), b'{"ok": true}')
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        with mock.patch.object(rail, "ON_MAIN", True), mock.patch.object(rail, "IN_DUTY", True):
            with mock.patch.object(rail.subprocess, "run", fake), contextlib.suppress(Exception):
                rail._vault("keygen", "0x" + "1" * 40)
            with mock.patch.object(rail.shutil, "which", lambda name: "/bin/" + name), \
                    mock.patch.object(rail, "_spawn_watch", side_effect=AssertionError("started")):
                self.assertEqual(rail.watch({"waiting_for": "approval"}, "k"), {"waiting_for": "approval"})
        self.assertTrue(seen)
        self.assertNotIn("--duty", seen[0])


if __name__ == "__main__":
    unittest.main()
