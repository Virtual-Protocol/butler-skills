"""`scripts/aavekit.py`: AaveKit's answers stubbed, no network."""
import pathlib
import sys
import unittest
import urllib.error
from datetime import datetime, timezone
from decimal import Decimal as D
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import aavekit  # noqa: E402

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
OTHER = "0x" + "77" * 20
USER = "0x" + "11" * 20


DAY = 24 * 3600
NOW = 1_800_000_000


def tx(kind, value, token=USDC, stamp="2026-01-01T00:00:00Z"):
    return {"__typename": "User%sTransaction" % kind, "amount": {"amount": {"value": str(value)}},
            "reserve": {"underlyingToken": {"address": token}}, "timestamp": stamp}


def ago(days):
    return datetime.fromtimestamp(NOW - days * DAY, timezone.utc).isoformat().replace("+00:00", "Z")


def kit(supplies=(), history=(), pages=None):
    """An AaveKit stub: `supplies` for userSupplies, `history` (or several `pages`) for userTransactionHistory."""
    sent = []
    pages = pages or [list(history)]

    def post(body):
        sent.append(body)
        if "userSupplies" in body["query"]:
            return {"data": {"userSupplies": list(supplies)}}
        i = int(body["variables"]["r"].get("cursor") or 0)
        more = {"next": str(i + 1)} if i + 1 < len(pages) else {"next": None}
        return {"data": {"userTransactionHistory": {"items": pages[i], "pageInfo": more}}}
    post.sent = sent
    return post


def supply_row(value, apy="0.0330039", token=USDC):
    return {"currency": {"address": token}, "balance": {"amount": {"value": str(value)}}, "apy": {"value": apy}}


class Lent(unittest.TestCase):
    def test_reads_the_usdc_row(self):
        post = kit([supply_row(5, token=OTHER), supply_row("540.159864")])
        self.assertEqual(aavekit.lent(USER, post), (D("540.159864"), 3.3))
        r = post.sent[0]["variables"]["r"]
        self.assertEqual((r["user"], r["markets"]), (USER, [{"address": aavekit.POOL, "chainId": 8453}]))

    def test_nothing_lent(self):
        self.assertEqual(aavekit.lent(USER, kit([supply_row(5, token=OTHER)])), (D(0), None))

    def test_errors_and_bad_answers_are_unavailable(self):
        for answer in [{"errors": [{"message": "x"}]}, {"data": None}, "nope",
                       {"data": {"userSupplies": [supply_row("NaN")]}}, {"data": {"userSupplies": [supply_row("lots")]}}]:
            with self.assertRaises(aavekit.Unavailable, msg=answer):
                aavekit.lent(USER, lambda body, a=answer: a)

    def test_a_429_is_rate_limited(self):
        def post(body):
            raise urllib.error.HTTPError(aavekit.API, 429, "Too Many Requests", {}, None)
        with self.assertRaises(aavekit.Unavailable) as e:
            aavekit.lent(USER, post)
        self.assertTrue(e.exception.rate_limited)

    def test_the_default_post_goes_to_aavekit(self):
        res = mock.MagicMock()
        res.__enter__.return_value.read.return_value = b'{"data": {"userSupplies": []}}'
        with mock.patch("urllib.request.urlopen", return_value=res) as urlopen:
            aavekit.lent(USER)
        self.assertEqual(urlopen.call_args[0][0].full_url, "https://api.v3.aave.com/graphql")


class History(unittest.TestCase):
    def test_usdc_supplies_and_withdrawals_oldest_first_over_every_page(self):
        post = kit(pages=[[tx("Supply", 10), tx("Supply", 3, token=OTHER), {"__typename": "UserBorrowTransaction"}],
                          [tx("Withdraw", "4.5", stamp="2026-02-01T00:00:00Z")]])
        self.assertEqual(aavekit.history(USER, post),
                         [(D(10), "2026-01-01T00:00:00Z"), (D("-4.5"), "2026-02-01T00:00:00Z")])
        r = post.sent[0]["variables"]["r"]
        self.assertEqual((r["user"], r["filter"], r["orderBy"]), (USER, ["SUPPLY", "WITHDRAW"], {"date": "ASC"}))
        self.assertEqual(post.sent[1]["variables"]["r"]["cursor"], "1")

    def test_no_history(self):
        self.assertEqual(aavekit.history(USER, kit()), [])

    def test_too_long_a_history_is_unavailable(self):
        with self.assertRaises(aavekit.Unavailable):
            aavekit.history(USER, kit(pages=[[tx("Supply", 1)]] * (aavekit.PAGES + 1)))


class Split(unittest.TestCase):
    def split(self, balance, events):
        return aavekit.split(D(balance), [(D(str(a)), s) for a, s in events], now=NOW)

    def test_interest_is_the_balance_less_what_went_in(self):
        self.assertEqual(self.split("20.5", [(20, ago(60))]), {"put_in": D("20.00"), "earned": D("0.50")})

    def test_a_closed_position_does_not_count_towards_this_one(self):
        # Lent 100, took out 100.23 with its interest, then lent 5 again.
        got = self.split("5", [(100, ago(200)), ("-100.23", ago(100)), (5, ago(0.01))])
        self.assertEqual(got, {"put_in": D("5.00"), "earned": D("0.00")})

    def test_a_partial_withdrawal_comes_out_of_what_went_in(self):
        self.assertEqual(self.split("60.4", [(100, ago(90)), (-40, ago(30))]), {"put_in": D("60.00"), "earned": D("0.40")})

    def test_more_out_than_in_leaves_only_interest(self):
        self.assertEqual(self.split("0.3", [(100, ago(365)), ("-102", ago(1))]), {"put_in": D("0.00"), "earned": D("0.30")})

    def test_put_in_and_earned_add_up_to_the_balance_shown(self):
        got = self.split("10.004999", [(10, ago(30))])
        self.assertEqual(got["put_in"] + got["earned"], aavekit.cents(D("10.004999")))

    def test_what_the_history_cannot_explain_is_refused(self):
        for balance, events in [("15", [(20, ago(60))]),        # aUSDC sent away, or a withdrawal not in the history yet
                                ("25", [(20, ago(60))]),        # aUSDC received, or a supply not in the history yet
                                ("1", [])]:
            self.assertIsNone(self.split(balance, events), (balance, events))


if __name__ == "__main__":
    unittest.main()
