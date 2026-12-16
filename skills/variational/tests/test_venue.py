import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import venue as v

ADDRESS = "0x" + "ab" * 20
WALLET = "wal_1"
PINNED = {"BEVO_SIGNER_WALLET_ID": WALLET, "BEVO_SIGNER_ADDRESS": ADDRESS}


def position(market="ETH", margin=10.0, pnl=1.5):
    return {"market": market, "side": "long", "marginUsd": margin, "pnlUsd": pnl}


def order(order_id="o1", market="ETH", kind="limit", margin=4.0):
    return {"orderId": order_id, "market": market, "type": kind, "marginUsd": margin}


def row(positions=(), orders=(), equity=50.0, value=50.0, duty_id=None, updated="2026-12-01T10:00:00Z"):
    return {
        "siteHost": v.SITE_HOST,
        "account": ADDRESS.lower(),
        "usdValue": value,
        "dutyId": duty_id,
        "updatedAt": updated,
        "detail": {
            "kind": "perp",
            "equityUsd": equity,
            "positions": list(positions),
            "orders": list(orders),
        },
    }


def facts(withdrawable="12.5 USDC", fee="0.1 USDC per deposit or withdrawal", account=None):
    data = {"Withdrawable": withdrawable, "Transfer fee": fee}
    if account:
        data["Account"] = account
    return {"idempotencyKey": "read-key", "status": "done", "ok": True, "facts": data}


class Fake:
    def __init__(self, platforms=None, duties=None, statuses=None, account=None, steps=None):
        self.platforms = [] if platforms is None else platforms
        self.duties = [] if duties is None else duties
        self.statuses = statuses or {}
        self.account = account if account is not None else facts()
        self.steps = steps or {}
        self.calls = []

    def __call__(self, argv, env, timeout):
        self.calls.append(list(argv))
        if argv[:3] == ["bevo-read", "get", "/platform-balances"]:
            return True, json.dumps({"platforms": self.platforms})
        if argv[:3] == ["bevo-read", "get", "/duties"]:
            return True, json.dumps({"duties": self.duties})
        if argv[:3] == ["acp", "site", "status"]:
            status = self.statuses.get(argv[3])
            if status is None:
                return False, ""
            return True, json.dumps({"idempotencyKey": argv[3], "status": status})
        if argv[:4] == ["acp", "site", "variational", "account"]:
            return True, json.dumps(self.account)
        if argv[:3] == ["acp", "site", "variational"]:
            result = self.steps.get(argv[3], "done")
            return True, json.dumps({"status": result, "summary": "ok"})
        return False, ""

    def money_steps(self):
        return [c[3] for c in self.calls if c[:3] == ["acp", "site", "variational"] and c[3] != "account"]


class Base(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.TemporaryDirectory()
        self.addCleanup(self.home.cleanup)
        self.clock = [1_800_000_000.0]

    def venue(self, fake, env=None):
        return v.Venue(run=fake, env=env or {}, now=lambda: self.clock[0], home=self.home.name)

    def check_shape(self, out):
        self.assertEqual(out["venue"], "variational")
        self.assertEqual(json.loads(json.dumps(out)), out)

    def check_precheck_shape(self, out):
        self.check_shape(out)
        for key in ("readable", "freeUsd", "inTransitUsd", "positions", "orders"):
            self.assertIn(key, out)
        for p in out["positions"]:
            self.assertEqual(sorted(p), ["closable", "key", "title", "valueUsd"])
            self.assertTrue(p["valueUsd"] is None or p["valueUsd"] >= 0)
        for o in out["orders"]:
            self.assertEqual(sorted(o), ["key", "reservedUsd", "title"])

    def check_withdraw_shape(self, out, mode):
        self.check_shape(out)
        self.assertEqual(out["mode"], mode)
        for item in out["moved"]:
            self.assertIn("txHash", item)
        for item in out["pending"]:
            self.assertIn("approvalId", item)
        for item in out["kept"]:
            self.assertIn(item["reason"], ("position_kept", "not_closable", "close_failed", "below_minimum", "refused", "unreadable"))


class PrecheckTests(Base):
    def test_no_row_is_empty(self):
        out = v.precheck(self.venue(Fake()), WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertTrue(out["readable"])
        self.assertEqual((out["freeUsd"], out["inTransitUsd"], out["positions"], out["orders"]), (0, 0, [], []))

    def test_solana_is_empty_without_reads(self):
        fake = Fake()
        out = v.precheck(self.venue(fake), WALLET, "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin")
        self.check_precheck_shape(out)
        self.assertTrue(out["readable"])
        self.assertEqual(fake.calls, [])

    def test_positions_and_orders_are_mapped(self):
        fake = Fake(platforms=[row([position()], [order()], equity=60.0, value=60.0)])
        out = v.precheck(self.venue(fake), WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertEqual(out["positions"], [{"key": "pos:ETH", "title": "ETH long", "valueUsd": 11.5, "closable": True}])
        self.assertEqual(out["orders"], [{"key": "order:o1", "title": "ETH limit order", "reservedUsd": 4.0}])
        self.assertEqual(out["freeUsd"], 48.5)

    def test_small_cash_is_held(self):
        fake = Fake(platforms=[row(equity=0.5, value=0.5)])
        out = v.precheck(self.venue(fake), WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertEqual(out["freeUsd"], 0)
        self.assertEqual(out["held"][0]["valueUsd"], 0.5)

    def test_cash_in_the_minimum_band_is_held_with_default_fee(self):
        fake = Fake(platforms=[row(equity=1.2, value=1.2)])
        out = v.precheck(self.venue(fake), WALLET, ADDRESS)
        self.assertEqual(out["freeUsd"], 0)
        self.assertEqual(out["held"][0]["valueUsd"], 1.2)

    def test_cash_band_follows_the_saved_fee(self):
        venue = self.venue(Fake(platforms=[row(equity=1.2, value=1.2)]))
        venue.save_fee(WALLET, 0.1)
        out = v.precheck(venue, WALLET, ADDRESS)
        self.assertEqual(out["freeUsd"], 1.2)
        self.assertEqual(out["held"], [])
        venue.save_fee(WALLET, 1.0)
        out = v.precheck(venue, WALLET, ADDRESS)
        self.assertEqual(out["freeUsd"], 0)
        self.assertEqual(len(out["held"]), 1)

    def test_withdraw_unknown_clears_when_row_is_empty_and_newer(self):
        fake = Fake(platforms=[row(equity=0, value=0, updated="2026-12-01T10:00:00Z")], statuses={"k1": "unknown"})
        venue = self.venue(fake)
        filed = int(v.parse_time("2026-12-01T09:00:00Z"))
        self.clock[0] = filed + 60
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": filed})
        out = v.precheck(venue, WALLET, ADDRESS)
        self.assertTrue(out["readable"])

    def test_old_withdraw_unknown_is_ignored(self):
        venue = self.venue(Fake(statuses={"k1": "unknown"}))
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0]) - v.STATE_TTL_S - 5})
        out = v.precheck(venue, WALLET, ADDRESS)
        self.assertTrue(out["readable"])

    def test_tearing_down_with_stale_row_is_to_be_checked(self):
        duties = [{"id": "d1", "disabledReason": "tearing_down", "enabledChangedAt": "2026-12-01T11:00:00Z"}]
        fake = Fake(platforms=[row(duty_id="d1", updated="2026-12-01T10:00:00Z", value=0, equity=0)], duties=duties)
        out = v.precheck(self.venue(fake), WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertEqual(out["positions"][0]["title"], "Variational account (to be checked)")
        self.assertTrue(out["positions"][0]["closable"])

    def test_tearing_down_with_fresh_row_is_not_flagged(self):
        duties = [{"id": "d1", "disabledReason": "tearing_down", "enabledChangedAt": "2026-12-01T09:00:00Z"}]
        fake = Fake(platforms=[row(duty_id="d1", updated="2026-12-01T10:00:00Z", value=0, equity=0)], duties=duties)
        out = v.precheck(self.venue(fake), WALLET, ADDRESS)
        self.assertEqual(out["positions"], [])

    def test_withdraw_running_counts_as_in_transit(self):
        venue = self.venue(Fake(statuses={"k1": "running"}))
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0])})
        out = v.precheck(venue, WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertTrue(out["readable"])
        self.assertEqual(out["inTransitUsd"], 7.25)

    def test_old_withdraw_still_running_reports_in_transit(self):
        venue = self.venue(Fake(statuses={"k1": "running"}))
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0]) - v.STATE_TTL_S - 5})
        out = v.precheck(venue, WALLET, ADDRESS)
        self.assertTrue(out["readable"])
        self.assertEqual(out["inTransitUsd"], 7.25)

    def test_expired_settled_step_is_cleared_once_and_keeps_fee(self):
        fake = Fake(statuses={"k1": "done"})
        venue = self.venue(fake)
        venue.save_fee(WALLET, 0.1)
        venue.save_state(WALLET, {"step": "close", "key": "k1", "filedAt": int(self.clock[0]) - v.STATE_TTL_S - 5})
        v.precheck(venue, WALLET, ADDRESS)
        self.assertEqual(len([c for c in fake.calls if c[:3] == ["acp", "site", "status"]]), 1)
        self.assertIsNone(venue.load_state(WALLET))
        self.assertEqual(venue.load_fee(WALLET), 0.1)
        fake.calls.clear()
        v.precheck(venue, WALLET, ADDRESS)
        self.assertEqual([c for c in fake.calls if c[:3] == ["acp", "site", "status"]], [])
        self.assertEqual(venue.load_fee(WALLET), 0.1)

    def test_expired_withdraw_with_failed_status_read_stays_unreadable(self):
        venue = self.venue(Fake())
        venue.save_state(
            WALLET, {"step": "withdraw", "key": "k9", "amountUsd": 7.25, "filedAt": int(self.clock[0]) - v.STATE_TTL_S - 5}
        )
        out = v.precheck(venue, WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertFalse(out["readable"])
        self.assertEqual(venue.load_state(WALLET)["key"], "k9")

    def test_withdraw_unknown_is_unreadable(self):
        venue = self.venue(Fake(statuses={"k1": "unknown"}))
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0])})
        out = v.precheck(venue, WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertFalse(out["readable"])
        self.assertEqual(out["reason"], "withdrawal unconfirmed")

    def test_other_step_in_flight_is_an_order_row(self):
        venue = self.venue(Fake(statuses={"k2": "queued"}))
        venue.save_state(WALLET, {"step": "close", "key": "k2", "market": "ETH", "filedAt": int(self.clock[0])})
        out = v.precheck(venue, WALLET, ADDRESS)
        self.assertEqual(out["orders"][0]["title"], "Variational close in progress")

    def test_read_failure_is_unreadable(self):
        class Down(Fake):
            def __call__(self, argv, env, timeout):
                return False, ""

        out = v.precheck(self.venue(Down()), WALLET, ADDRESS)
        self.check_precheck_shape(out)
        self.assertFalse(out["readable"])


class WithdrawTests(Base):
    def test_pin_mismatch_is_refused(self):
        fake = Fake(platforms=[row([position()])])
        out = v.withdraw(self.venue(fake, env={"BEVO_SIGNER_WALLET_ID": "other", "BEVO_SIGNER_ADDRESS": ADDRESS}), WALLET, ADDRESS, "all")
        self.check_withdraw_shape(out, "all")
        self.assertEqual(out["kept"][0]["reason"], "refused")
        self.assertEqual(fake.calls, [])

    def test_missing_pin_is_refused(self):
        fake = Fake()
        out = v.withdraw(self.venue(fake, env={}), WALLET, ADDRESS, "cash")
        self.assertEqual(out["kept"][0]["reason"], "refused")
        self.assertEqual(fake.calls, [])

    def test_all_cancels_then_closes_then_withdraws(self):
        fake = Fake(platforms=[row([position()], [order()])])
        venue = self.venue(fake, env=PINNED)
        first = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.check_withdraw_shape(first, "all")
        self.assertEqual(fake.money_steps(), ["cancel"])
        self.assertEqual(first["moved"][0]["key"], "orders:ETH")

        fake.platforms = [row([position()], [])]
        second = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.check_withdraw_shape(second, "all")
        self.assertEqual(fake.money_steps(), ["cancel", "close"])
        self.assertEqual(second["moved"][0]["key"], "pos:ETH")

        fake.platforms = [row([], [])]
        third = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.check_withdraw_shape(third, "all")
        self.assertEqual(fake.money_steps(), ["cancel", "close", "withdraw"])
        call = [c for c in fake.calls if c[3:4] == ["withdraw"]][0]
        self.assertEqual(call[call.index("--amount") + 1], "12.50")
        self.assertEqual(call[call.index("--fee") + 1], "0.1")
        self.assertEqual(third["moved"][0]["valueUsd"], 12.5)

    def test_withdraw_still_running_is_pending_and_recorded(self):
        fake = Fake(platforms=[row([], [])], steps={"withdraw": "running"})
        venue = self.venue(fake, env=PINNED)
        out = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.check_withdraw_shape(out, "all")
        self.assertEqual(out["pending"][0]["valueUsd"], 12.5)
        state = venue.load_state(WALLET)
        self.assertEqual((state["step"], state["amountUsd"]), ("withdraw", 12.5))
        self.assertTrue(state["key"].startswith("var-td:%s:withdraw:" % WALLET))

    def test_in_flight_step_returns_pending_without_filing(self):
        fake = Fake(platforms=[row([], [])], statuses={"k1": "running"})
        venue = self.venue(fake, env=PINNED)
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 5.0, "filedAt": int(self.clock[0])})
        out = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.assertEqual(len(out["pending"]), 1)
        self.assertEqual(fake.money_steps(), [])

    def test_below_minimum_is_kept(self):
        fake = Fake(platforms=[row([], [])], account=facts(withdrawable="0.8 USDC"))
        out = v.withdraw(self.venue(fake, env=PINNED), WALLET, ADDRESS, "all")
        self.check_withdraw_shape(out, "all")
        self.assertEqual(out["kept"][0]["reason"], "below_minimum")
        self.assertEqual(fake.money_steps(), [])

    def test_fee_pushes_the_minimum_up(self):
        fake = Fake(platforms=[row([], [])], account=facts(withdrawable="1.2 USDC", fee="1.0 USDC per deposit or withdrawal"))
        out = v.withdraw(self.venue(fake, env=PINNED), WALLET, ADDRESS, "all")
        self.assertEqual(out["kept"][0]["reason"], "below_minimum")

    def withdraw_amount(self, withdrawable):
        fake = Fake(platforms=[row([], [])], account=facts(withdrawable=withdrawable))
        out = v.withdraw(self.venue(fake, env=PINNED), WALLET, ADDRESS, "all")
        call = [c for c in fake.calls if c[3:4] == ["withdraw"]][0]
        return call[call.index("--amount") + 1], out

    def test_amount_rounds_down_to_cents(self):
        self.assertEqual(self.withdraw_amount("12.505921 USDC")[0], "12.50")
        self.assertEqual(self.withdraw_amount("18.736")[0], "18.73")
        self.assertEqual(self.withdraw_amount("20.00")[0], "20.00")
        self.assertEqual(self.withdraw_amount("12.50 USDC")[0], "12.50")
        self.assertEqual(self.withdraw_amount("12.509999")[1]["moved"][0]["valueUsd"], 12.5)

    def test_unknown_withdraw_with_empty_account_clears(self):
        fake = Fake(
            platforms=[row([], [], equity=0, value=0)],
            account=facts(withdrawable="0.00 USDC"),
            statuses={"k1": "unknown"},
        )
        venue = self.venue(fake, env=PINNED)
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0])})
        out = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.check_withdraw_shape(out, "all")
        self.assertEqual((out["moved"], out["pending"], out["kept"]), ([], [], []))
        self.assertIsNone(venue.load_state(WALLET))
        self.assertEqual(venue.load_fee(WALLET), 0.1)

    def test_unknown_withdraw_with_cash_stays_unreadable(self):
        fake = Fake(platforms=[row([], [])], statuses={"k1": "unknown"})
        venue = self.venue(fake, env=PINNED)
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0])})
        out = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.assertEqual(out["kept"][0]["reason"], "unreadable")
        self.assertEqual(fake.money_steps(), [])
        self.assertIsNotNone(venue.load_state(WALLET))

    def test_old_unknown_state_is_ignored_in_withdraw(self):
        fake = Fake(platforms=[row([], [])], statuses={"k1": "unknown"})
        venue = self.venue(fake, env=PINNED)
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0]) - v.STATE_TTL_S - 5})
        out = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.assertEqual(fake.money_steps(), ["withdraw"])
        self.assertEqual(out["moved"][0]["valueUsd"], 12.5)

    def test_old_in_flight_state_is_ignored_in_withdraw(self):
        fake = Fake(platforms=[row([], [])], statuses={"k1": "running"})
        venue = self.venue(fake, env=PINNED)
        venue.save_state(WALLET, {"step": "withdraw", "key": "k1", "amountUsd": 7.25, "filedAt": int(self.clock[0]) - v.STATE_TTL_S - 5})
        v.withdraw(venue, WALLET, ADDRESS, "all")
        self.assertEqual(fake.money_steps(), ["withdraw"])

    def test_withdraw_keeps_the_fee_through_later_steps(self):
        fake = Fake(platforms=[row([], [])], account=facts(fee="0.8 USDC per deposit or withdrawal"))
        venue = self.venue(fake, env=PINNED)
        v.withdraw(venue, WALLET, ADDRESS, "all")
        self.assertEqual(venue.load_fee(WALLET), 0.8)
        self.assertIsNotNone(venue.load_state(WALLET))

    def test_cash_never_closes(self):
        fake = Fake(platforms=[row([position()], [order(kind="tp")])])
        out = v.withdraw(self.venue(fake, env=PINNED), WALLET, ADDRESS, "cash")
        self.check_withdraw_shape(out, "cash")
        self.assertEqual(fake.money_steps(), ["withdraw"])
        self.assertEqual([k["reason"] for k in out["kept"]], ["position_kept", "position_kept"])

    def test_no_account_does_nothing(self):
        fake = Fake(account=facts(account="none yet"))
        out = v.withdraw(self.venue(fake, env=PINNED), WALLET, ADDRESS, "all")
        self.check_withdraw_shape(out, "all")
        self.assertEqual((out["moved"], out["pending"], out["kept"]), ([], [], []))
        self.assertEqual(fake.money_steps(), [])

    def test_closed_market_is_kept_not_closable(self):
        class Closed(Fake):
            def __call__(self, argv, env, timeout):
                if argv[3:4] == ["close"]:
                    return True, json.dumps({"status": "not_done", "summary": "the market is closed"})
                return super().__call__(argv, env, timeout)

        fake = Closed(platforms=[row([position("AAPL")], [])])
        out = v.withdraw(self.venue(fake, env=PINNED), WALLET, ADDRESS, "all")
        self.check_withdraw_shape(out, "all")
        self.assertEqual(out["kept"][0]["reason"], "not_closable")

    def test_unfinished_read_is_pending(self):
        fake = Fake(account={"idempotencyKey": "rk", "status": "running"})
        venue = self.venue(fake, env=PINNED)
        out = v.withdraw(venue, WALLET, ADDRESS, "all")
        self.check_withdraw_shape(out, "all")
        self.assertEqual(len(out["pending"]), 1)
        self.assertEqual(venue.load_state(WALLET)["step"], "read")


class ArgsTests(Base):
    def test_both_wallet_flags_work(self):
        for flag in ("--walletid", "--wallet"):
            args = v.parse_args(["precheck", flag, WALLET, "--address", ADDRESS, "--json"])
            self.assertEqual(args.walletid, WALLET)

    def test_withdraw_needs_a_mode(self):
        with self.assertRaises(SystemExit) as caught:
            v.parse_args(["withdraw", "--walletid", WALLET, "--address", ADDRESS])
        self.assertEqual(caught.exception.code, 2)

    def test_main_prints_one_json_object(self):
        import io
        from contextlib import redirect_stdout

        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = v.main(["precheck", "--walletid", WALLET, "--address", ADDRESS, "--json"], venue=self.venue(Fake()))
        self.assertEqual(code, 0)
        self.assertEqual(len(buffer.getvalue().strip().splitlines()), 1)
        self.check_precheck_shape(json.loads(buffer.getvalue()))


if __name__ == "__main__":
    unittest.main()
