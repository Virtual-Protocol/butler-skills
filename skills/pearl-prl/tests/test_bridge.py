import contextlib
import io
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "scripts"))
import bridge  # noqa: E402

KEY_IN = "prl-buy-1:bridge-in"
KEY_OUT = "prl-sell-1:bridge-out"
MINT_TX = "0x" + "cd" * 32
FILED_IN = ("Filed for your approval: the WPRL → PRL bridge into \"pearl\" is a card in this chat.\n"
            "approvalId: 41\nidempotencyKey: prl-buy-1:bridge-in\n")
FILED_OUT = ("Filed for your approval: the PRL → WPRL bridge out of \"pearl\" is a card in this chat.\n"
             "approvalId: 42\nLeaves the Pearl wallet: 500 PRL.\nidempotencyKey: prl-sell-1:bridge-out\n")
ENABLED = json.dumps({"ok": True, "enabled": True, "activityId": "a1b2", "ref": "pearl:x",
                      "watch": {"pid": 77, "log": "/tmp/x.log", "next": "Now call follow_up with pid 77."}}, indent=2)
FAKE = """#!{python}
import json, os, sys, time
name = os.path.basename(sys.argv[0])
conf = json.load(open(os.environ["FAKE_CONF"])).get(name, {{}})
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps([name] + sys.argv[1:]) + "\\n")
time.sleep(conf.get("sleep", 0))
sys.stdout.write(conf.get("out", ""))
sys.exit(conf.get("code", 0))
"""


def ledger(status, outcome=None, state="manual", response=None, reason=None):
    row = {"key": "k", "state": state, "approvalId": 41, "approvalStatus": status, "approvalOutcome": outcome,
           "approvalFailureReason": reason, "response": response}
    return row


def stages(result):
    return [(u["stage"]["index"], u["stage"]["state"]) for u in result["updates"]]


class PictureTest(unittest.TestCase):
    def test_card_not_approved_yet_moves_nothing(self):
        self.assertEqual(bridge.picture("bridge-prl", ledger("pending"), "10"), {"updates": [], "final": False})

    def test_card_signing_is_stage_zero_active(self):
        self.assertEqual(bridge.picture("bridge-prl", ledger("signed"), "10"),
                         {"updates": [{"stage": {"index": 0, "state": "active"}}], "final": False})

    def test_card_declined_ends_without_updates(self):
        for status in ("rejected", "expired", "superseded"):
            self.assertEqual(bridge.picture("bridge-wprl", ledger(status), "10"), {"updates": [], "final": True})

    def test_card_failed_fails_stage_zero_in_transit(self):
        got = bridge.picture("bridge-prl", ledger("failed", reason="the batch reverted"), "10")
        self.assertTrue(got["final"])
        self.assertEqual(stages(got), [(0, "failed")])
        self.assertEqual(got["updates"][0]["failure"], {"moneyAt": "inTransit", "moneyAtLabel": "PearlBridge",
                                                        "amount": {"amount": "10", "symbol": "WPRL"},
                                                        "reasonCode": "sendFailed", "reason": "the batch reverted"})

    def test_confirmed_without_outcome_waits_on_the_bridge(self):
        for outcome in (None, {"state": None, "pearlTxId": None}, {"state": "pending"}, "junk"):
            got = bridge.picture("bridge-prl", ledger("confirmed", outcome), "10")
            self.assertEqual(stages(got), [(0, "done"), (1, "waiting")])
            self.assertFalse(got["final"])

    def test_burn_unlocked_is_done(self):
        got = bridge.picture("bridge-prl", ledger("confirmed", {"state": "unlocked", "pearlTxId": "ab" * 32}), "10")
        self.assertEqual(got, {"updates": [{"stage": {"index": 0, "state": "done"}},
                                           {"stage": {"index": 1, "state": "done"}}], "final": True})

    def test_burn_failure_states_fail_stage_one_in_transit(self):
        for word in ("failed", "rejected", "refunded", "cancelled", "reverted"):
            got = bridge.picture("bridge-prl", ledger("confirmed", {"state": word}), "10")
            self.assertTrue(got["final"])
            self.assertEqual(stages(got), [(0, "done"), (1, "failed")])
            failure = got["updates"][1]["failure"]
            self.assertEqual(failure["moneyAt"], "inTransit")
            self.assertEqual(failure["reasonCode"], "bridgeFailed")
            self.assertIn(word, failure["reason"])

    def test_mint_minted_is_done_with_the_ethereum_tx(self):
        got = bridge.picture("bridge-wprl", ledger("confirmed", {"state": "minted", "mintTxHash": MINT_TX}), "500")
        self.assertTrue(got["final"])
        self.assertEqual(got["updates"][1], {"stage": {"index": 1, "state": "done",
                                                       "tx": {"hash": MINT_TX, "chainId": 1}}})

    def test_mint_minted_with_a_bad_hash_has_no_tx(self):
        got = bridge.picture("bridge-wprl", ledger("confirmed", {"state": "minted", "mintTxHash": "0x12"}), "500")
        self.assertEqual(got["updates"][1], {"stage": {"index": 1, "state": "done"}})

    def test_mint_still_moving_states_wait(self):
        for word in ("queued", "under_review", "submitted_stuck", "confirming"):
            got = bridge.picture("bridge-wprl", ledger("confirmed", {"state": word}), "500")
            self.assertEqual(stages(got), [(0, "done"), (1, "waiting")])
            self.assertFalse(got["final"])

    def test_mint_failure_fails_stage_one(self):
        got = bridge.picture("bridge-wprl", ledger("confirmed", {"state": "refunded"}), "500")
        self.assertTrue(got["final"])
        self.assertEqual(got["updates"][1]["failure"]["amount"], {"amount": "500", "symbol": "PRL"})

    def test_hands_free_row_is_through(self):
        got = bridge.picture("bridge-prl", ledger(None, state="executed"), "10")
        self.assertEqual(stages(got), [(0, "done"), (1, "waiting")])


class FakeBins(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bin = os.path.join(self.tmp.name, "bin")
        os.makedirs(self.bin)
        self.conf_path = os.path.join(self.tmp.name, "conf.json")
        self.log_path = os.path.join(self.tmp.name, "log.jsonl")
        self.conf = {}
        env = {"PATH": f"{self.bin}:/usr/bin:/bin", "FAKE_CONF": self.conf_path, "FAKE_LOG": self.log_path,
               "BEVO_SESSION_ID": "agent:main:bevo:main:abcdabcdabcdabcd"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("BEVO_ACTIVITY_CARD", "BEVO_ACTIVITY_LAST"):
            os.environ.pop(name, None)

    def fake(self, name, out="", code=0, sleep=0):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(FAKE.format(python=sys.executable))
        os.chmod(path, 0o755)
        self.conf[name] = {"out": out, "code": code, "sleep": sleep}
        with open(self.conf_path, "w") as f:
            json.dump(self.conf, f)

    def calls(self):
        if not os.path.exists(self.log_path):
            return []
        with open(self.log_path) as f:
            return [json.loads(line) for line in f if line.strip()]

    def names(self):
        return [c[0] for c in self.calls()]

    def run_main(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = bridge.main(argv)
        return code, out.getvalue()


class CheckTest(FakeBins):
    def run_check(self, card, leg="bridge-prl", key=KEY_IN, amount="10"):
        env = {} if card is None else {"BEVO_ACTIVITY_CARD": json.dumps(card)}
        with mock.patch.dict(os.environ, env):
            return self.run_main(["check", "--leg", leg, "--idempotency-key", key, "--amount", amount])

    def test_pending_card_reads_nothing(self):
        self.fake("bevo-read", json.dumps(ledger("confirmed")))
        code, out = self.run_check({"state": "manual", "approvalStatus": "pending"})
        self.assertEqual((code, json.loads(out)), (0, {"updates": [], "final": False}))
        self.assertEqual(self.calls(), [])

    def test_ended_card_is_final_without_a_read(self):
        self.fake("bevo-read", json.dumps(ledger("confirmed")))
        code, out = self.run_check({"state": "manual", "approvalStatus": "rejected"})
        self.assertEqual((code, json.loads(out)), (0, {"updates": [], "final": True}))
        self.assertEqual(self.calls(), [])

    def test_confirmed_card_reads_the_ledger_row_only(self):
        row = ledger("confirmed", {"state": "minted", "mintTxHash": MINT_TX})
        self.fake("bevo-read", "approval 42: confirmed\n" + json.dumps(row, indent=2) + "\n")
        code, out = self.run_check({"state": "manual", "approvalStatus": "confirmed"}, leg="bridge-wprl",
                                   key=KEY_OUT, amount="500")
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["final"])
        self.assertEqual(self.calls(), [["bevo-read", "request", KEY_OUT, "--route", "pearl_bridge_out"]])

    def test_no_card_view_reads_the_row(self):
        self.fake("bevo-read", json.dumps(ledger("signed")))
        code, out = self.run_check(None)
        self.assertEqual(json.loads(out), {"updates": [{"stage": {"index": 0, "state": "active"}}], "final": False})
        self.assertEqual(self.names(), ["bevo-read"])

    def test_unreadable_ledger_exits_non_zero_and_never_reports_failed(self):
        self.fake("bevo-read", "could not reach", code=1)
        code, out = self.run_check({"state": "manual", "approvalStatus": "confirmed"})
        self.assertEqual((code, out), (1, ""))

    def test_missing_bevo_read_exits_non_zero(self):
        code, out = self.run_check({"state": "manual", "approvalStatus": "confirmed"})
        self.assertEqual((code, out), (1, ""))

    def test_check_never_runs_a_money_command(self):
        self.fake("bevo-read", json.dumps(ledger("confirmed", {"state": "unlocked"})))
        self.fake("bevo-wallet")
        self.fake("bevo-activity", ENABLED)
        self.run_check({"state": "manual", "approvalStatus": "confirmed"})
        self.assertEqual(self.names(), ["bevo-read"])


class WrapperTest(FakeBins):
    IN_ARGS = ["--wallet", "pearl", "--amount", "10.5", "--idempotency-key", KEY_IN]
    OUT_ARGS = ["--wallet", "pearl", "--all", "--idempotency-key", KEY_OUT]

    def test_bridge_in_runs_the_same_command_then_starts_the_card(self):
        self.fake("bevo-wallet", FILED_IN)
        self.fake("bevo-activity", ENABLED)
        code, out = self.run_main(["bridge-prl", *self.IN_ARGS])
        self.assertEqual(code, 0)
        calls = self.calls()
        self.assertEqual(calls[0], ["bevo-wallet", "bridge-prl", *self.IN_ARGS])
        self.assertEqual([c[0] for c in calls], ["bevo-wallet", "bevo-activity"])
        start = calls[1]
        self.assertEqual(start[1:3], ["start", "--ref"])
        self.assertEqual(start[3], f"pearl:{KEY_IN}")
        spec = json.loads(start[start.index("--spec") + 1])
        self.assertEqual(spec["amount"], {"amount": "10.5", "symbol": "WPRL"})
        self.assertEqual(spec["title"], {"key": "bridge", "chain": "Pearl"})
        self.assertNotIn("expectMinutes", spec)
        tail = start[start.index("--approval-key"):]
        self.assertEqual(tail[:8], ["--approval-key", KEY_IN, "--route", "pearl_bridge_in", "--watch",
                                    "--card-stage", "0", "--every"])
        check = start[start.index("--") + 1:]
        self.assertEqual(check[1:], [bridge.SELF, "check", "--leg", "bridge-prl", "--idempotency-key", KEY_IN,
                                     "--amount", "10.5"])
        self.assertTrue(out.startswith(FILED_IN))
        extra = json.loads(out[len(FILED_IN):])
        self.assertEqual(extra["data"]["liveActivity"], {"activityId": "a1b2"})
        self.assertTrue(extra["data"]["next"].endswith("Now call follow_up with pid 77."))

    def test_bridge_out_fast_lane_starts_with_the_amount_that_leaves(self):
        self.fake("bevo-wallet", FILED_OUT)
        self.fake("bevo-read", json.dumps(ledger("pending", response={"amountPrl": "499.9", "lane": "fast"})))
        self.fake("bevo-activity", ENABLED)
        code, out = self.run_main(["bridge-wprl", *self.OUT_ARGS])
        self.assertEqual(code, 0)
        self.assertEqual(self.names(), ["bevo-wallet", "bevo-read", "bevo-activity"])
        start = self.calls()[2]
        spec = json.loads(start[start.index("--spec") + 1])
        self.assertEqual(spec["amount"], {"amount": "499.9", "symbol": "PRL"})
        self.assertEqual(start[start.index("--route") + 1], "pearl_bridge_out")
        self.assertIn("data", json.loads(out[len(FILED_OUT):]))

    def test_bridge_out_slow_lane_starts_no_card(self):
        self.fake("bevo-wallet", FILED_OUT)
        self.fake("bevo-read", json.dumps(ledger("pending", response={"amountPrl": "500", "lane": "slow"})))
        self.fake("bevo-activity", ENABLED)
        self.assertEqual(self.run_main(["bridge-wprl", *self.OUT_ARGS]), (0, FILED_OUT))
        self.assertNotIn("bevo-activity", self.names())

    def test_bridge_out_unreadable_ledger_starts_no_card(self):
        self.fake("bevo-wallet", FILED_OUT)
        self.fake("bevo-read", "", code=1)
        self.fake("bevo-activity", ENABLED)
        self.assertEqual(self.run_main(["bridge-wprl", *self.OUT_ARGS]), (0, FILED_OUT))
        self.assertNotIn("bevo-activity", self.names())

    def test_refused_bridge_starts_nothing(self):
        self.fake("bevo-wallet", "pearl_balance_short\n", code=1)
        self.fake("bevo-read", json.dumps(ledger("pending", response={"lane": "fast", "amountPrl": "1"})))
        self.fake("bevo-activity", ENABLED)
        self.assertEqual(self.run_main(["bridge-wprl", *self.OUT_ARGS]), (1, "pearl_balance_short\n"))
        self.assertEqual(self.names(), ["bevo-wallet"])

    def test_platform_exit_code_passes_through(self):
        self.fake("bevo-wallet", "could not reach\n", code=75)
        self.fake("bevo-activity", ENABLED)
        self.assertEqual(self.run_main(["bridge-prl", *self.IN_ARGS]), (75, "could not reach\n"))
        self.assertEqual(self.names(), ["bevo-wallet"])

    def test_missing_helper_changes_nothing(self):
        self.fake("bevo-wallet", FILED_IN)
        self.assertEqual(self.run_main(["bridge-prl", *self.IN_ARGS]), (0, FILED_IN))

    def test_failing_helper_changes_nothing(self):
        bodies = [(ENABLED, 1), (json.dumps({"ok": True, "enabled": False, "activityId": None}), 0),
                  ("not json", 0), (json.dumps({"ok": False, "code": "usage"}), 2),
                  (json.dumps({"ok": True, "enabled": True, "activityId": "a1"}), 0)]
        for body, code in bodies:
            self.fake("bevo-wallet", FILED_IN)
            self.fake("bevo-activity", body, code=code)
            self.assertEqual(self.run_main(["bridge-prl", *self.IN_ARGS]), (0, FILED_IN), body)

    def test_slow_helper_changes_nothing(self):
        self.fake("bevo-wallet", FILED_IN)
        self.fake("bevo-activity", ENABLED, sleep=3)
        with mock.patch.object(bridge, "START_TIMEOUT_S", 0.5):
            self.assertEqual(self.run_main(["bridge-prl", *self.IN_ARGS]), (0, FILED_IN))

    def test_duty_starts_no_card(self):
        self.fake("bevo-wallet", FILED_IN)
        self.fake("bevo-activity", ENABLED)
        with mock.patch.dict(os.environ, {"BEVO_SESSION_ID": "agent:main:bevo:duty:1234"}):
            self.assertEqual(self.run_main(["bridge-prl", *self.IN_ARGS]), (0, FILED_IN))
        self.assertEqual(self.names(), ["bevo-wallet"])

    def test_no_key_starts_no_card(self):
        self.fake("bevo-wallet", FILED_IN)
        self.fake("bevo-activity", ENABLED)
        self.assertEqual(self.run_main(["bridge-prl", "--wallet", "pearl", "--amount", "10"]), (0, FILED_IN))
        self.assertEqual(self.names(), ["bevo-wallet"])

    def test_missing_bevo_wallet_does_nothing(self):
        self.fake("bevo-activity", ENABLED)
        self.assertEqual(self.run_main(["bridge-prl", *self.IN_ARGS]), (1, ""))
        self.assertEqual(self.names(), [])

    def test_unknown_command_does_nothing(self):
        self.fake("bevo-wallet", FILED_IN)
        self.assertEqual(self.run_main(["fund", "--wallet", "pearl"])[0], 2)
        self.assertEqual(self.names(), [])

    def test_long_key_gets_a_short_ref(self):
        ref = bridge.activity_ref("k" * 128)
        self.assertTrue(bridge.REF_RE.match(ref))
        self.assertEqual(ref, bridge.activity_ref("k" * 128))


if __name__ == "__main__":
    unittest.main()
