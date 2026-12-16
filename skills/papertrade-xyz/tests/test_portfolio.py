"""`scripts/portfolio.py`: Papertrade's chain reads as `portfolio/v1`, with no network."""
import contextlib
import io
import json
import time
import unittest

import fakes
from fakes import OWNER, pt

import portfolio  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = portfolio.main(list(argv))
    return code, json.loads(out.getvalue())


class Portfolio(unittest.TestCase):
    def setUp(self):
        self.env = fakes.Env()
        self.net = self.env.net

    def tearDown(self):
        self.env.close()

    def test_equity_is_cash_margin_and_pnl_never_notional(self):
        self.net.balance = 80 * fakes.WAD
        # A $2,000 BTC long with $20 at 100x, entered at 99,500: +$10.05 at the 100,000 mid.
        self.net.positions[7] = (0, 995000, 20 * fakes.WAD, 100, int(time.time()), True)
        self.net.pending_deposit = 4.0
        code, out = run("--walletid", "w1", "--address", OWNER)
        self.assertEqual(code, 0)
        self.assertEqual(out["status"], "done")
        data = out["data"]
        self.assertEqual(data["currency"], "USD")
        self.assertAlmostEqual(data["valueUsd"], 80 + 20 + 10.05, places=2)
        self.assertEqual(data["chain"], "HyperEVM")
        self.assertEqual(data["availableUsd"], 80.0)
        self.assertIsNone(data["orders"])
        row = data["positions"][0]
        self.assertEqual(row["id"], "7")
        self.assertEqual(row["side"], "long")
        self.assertEqual(row["unit"], "BTC")
        self.assertEqual(row["valueUsd"], 2000.0)
        self.assertEqual(row["pnlUsd"], 10.05)
        self.assertIn({"label": "Leverage", "value": "100x"}, row["details"])
        self.assertRegex(row["openedAt"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertIn({"label": "Opened", "value": row["openedAt"]}, row["details"])
        self.assertRegex(data["asOf"], r"Z$")

    def test_value_is_the_close_out_cash_plus_its_positions(self):
        self.env.close()
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=30, core=False))
        self.net = self.env.net
        self.net.positions[7] = (0, 995000, 20 * fakes.WAD, 100, int(time.time()), True)
        self.net.positions[8] = (1, 30300, 10 * fakes.WAD, 50, int(time.time()), False)
        self.net.pending_deposit = 25.0
        out = run("--address", OWNER)[1]
        view = out["closeOut"]
        self.assertEqual(view["freeUsd"], 30.0)
        self.assertAlmostEqual(out["data"]["valueUsd"], view["freeUsd"] + sum(p["valueUsd"] for p in view["positions"]),
                               places=2)
        self.assertEqual(view["inTransitUsd"], 25.0)

    def test_a_wiped_position_counts_no_less_than_zero(self):
        self.net.balance = 0
        # Entered at 102,000 at 100x: the 100,000 mid is -1.96%, past the whole margin.
        self.net.positions[8] = (0, 1020000, 10 * fakes.WAD, 100, int(time.time()), True)
        data = run("--address", OWNER)[1]["data"]
        self.assertEqual(data["valueUsd"], 0)

    def test_never_used_wallet_is_not_used(self):
        self.env.close()
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=0, funded=False))
        self.assertEqual(run("--address", OWNER)[1], {"ok": True, "status": "not_used"})

    def test_emptied_wallet_reads_zero_not_unused(self):
        self.net.balance = 0
        out = run("--address", OWNER)[1]
        self.assertEqual(out["status"], "done")
        self.assertEqual(out["data"]["valueUsd"], 0)

    def test_balances_only(self):
        out = run("balances", "--address", OWNER)[1]
        self.assertEqual(out["data"], {"valueUsd": 100.0, "availableUsd": 100.0})

    def test_venue_down_is_an_error_envelope(self):
        def down(url, body=None, headers=None, timeout=None):
            raise pt.Refused("cannot reach rpc.hyperliquid.xyz (timed out); nothing is known")
        pt._http = down
        code, out = run("--address", OWNER)
        self.assertEqual(code, 0)
        self.assertIs(out["ok"], False)
        self.assertEqual(out["error"]["code"], "VENUE_DOWN")

    def test_close_out_is_top_level_with_the_contract_shape(self):
        self.net.balance = 80 * fakes.WAD
        self.net.positions[7] = (0, 995000, 20 * fakes.WAD, 100, int(time.time()), True)
        self.net.pending_deposit = 12.0
        out = run("--address", OWNER)[1]
        self.assertNotIn("closeOut", out["data"])
        view = out["closeOut"]
        self.assertEqual(sorted(view), ["depositTo", "freeUsd", "held", "holdUntil", "inTransitUsd", "moves", "orders",
                                        "positions", "steps"])
        self.assertEqual(view["freeUsd"], 80.0)
        self.assertEqual(view["inTransitUsd"], 12.0)
        self.assertEqual(view["depositTo"], [{"chainId": 1337, "address": fakes.PROXY}])
        self.assertEqual([(m["dir"], m["usd"]) for m in view["moves"]], [("in", 12.0)])
        self.assertAlmostEqual(out["data"]["valueUsd"], 80 + 20 + 10.05, places=2)
        self.assertEqual(view["orders"], [])
        self.assertIsNone(view["holdUntil"])
        row = view["positions"][0]
        self.assertEqual(sorted(row), ["closable", "closePrice", "entryPrice", "expiresAt", "fairPrice", "fairSource",
                                       "key", "size", "title", "valueUsd"])
        self.assertEqual(row["fairPrice"], 100000.0)
        self.assertEqual(row["fairSource"], "mid")
        self.assertEqual(row["closePrice"], 100000.0)
        self.assertEqual(row["entryPrice"], 99500.0)
        self.assertAlmostEqual(row["size"], 2000 / 99500, places=6)
        self.assertIsNone(row["expiresAt"])
        self.assertTrue(row["closable"])

    def test_a_short_closes_at_the_ask(self):
        self.net.positions[3] = (0, 1000000, 20 * fakes.WAD, 10, int(time.time()), False)
        row = run("--address", OWNER)[1]["closeOut"]["positions"][0]
        self.assertEqual(row["closePrice"], 100000.0)
        self.assertAlmostEqual(row["size"], -200 / 100000, places=6)

    def test_precheck_prints_the_same_numbers(self):
        import venue
        self.net.balance = 80 * fakes.WAD
        self.net.positions[7] = (0, 995000, 20 * fakes.WAD, 100, int(time.time()), True)
        self.net.pending_deposit = 14.0
        view = run("--address", OWNER)[1]["closeOut"]
        check = venue.precheck(OWNER)
        for field in ("freeUsd", "inTransitUsd", "orders", "steps", "moves", "depositTo"):
            self.assertEqual(check[field], view[field], field)
        self.assertEqual(check["positions"], [{k: p[k] for k in ("key", "title", "valueUsd", "closable")}
                                              for p in view["positions"]])

    def test_known_account_on_an_error_only_when_the_skill_knows_one(self):
        def down(url, body=None, headers=None, timeout=None):
            raise pt.Refused("cannot reach rpc.hyperliquid.xyz (timed out); nothing is known")
        pt._http = down
        self.assertNotIn("knownAccount", run("--address", OWNER)[1])
        pt._issued(OWNER, fakes.PROXY)
        self.assertNotIn("knownAccount", run("--address", OWNER)[1])
        pt._expect(OWNER, "deposit")
        out = run("--address", OWNER)[1]
        self.assertIs(out["knownAccount"], True)
        self.assertIs(out["ok"], False)

    def test_never_used_wallet_is_two_requests_and_has_no_close_out(self):
        self.env.close()
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=0, funded=False))
        out = run("--address", OWNER)[1]
        self.assertEqual(out, {"ok": True, "status": "not_used"})
        self.assertEqual(len(self.env.net.calls), 2)

    def test_an_issued_address_is_never_not_used(self):
        self.env.close()
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=0, funded=False))
        pt._issued(OWNER, fakes.PROXY)
        self.assertEqual(run("--address", OWNER)[1]["status"], "done")

    def test_an_address_that_cannot_be_recorded_is_not_handed_out(self):
        import os
        os.makedirs(pt.DEPOSITS_FILE)
        with self.assertRaises(pt.Refused):
            pt._issued(OWNER, fakes.PROXY)

    def test_bad_address(self):
        out = run("--address", "nope")[1]
        self.assertEqual(out["error"]["code"], "BAD_ARGS")

    def test_reads_neither_vault_nor_butler(self):
        def refuse(*a, **k):
            raise AssertionError("the portfolio script touched the vault or a Butler command")
        pt._vault = refuse
        pt._butler = refuse
        self.assertEqual(run("--address", OWNER)[1]["status"], "done")


if __name__ == "__main__":
    unittest.main()
