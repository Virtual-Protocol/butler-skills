"""`scripts/aavekit.py`: AaveKit's answers stubbed, no network."""
import pathlib
import sys
import unittest
import urllib.error
from decimal import Decimal as D
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import aavekit  # noqa: E402

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
OTHER = "0x" + "77" * 20
USER = "0x" + "11" * 20


def tx(kind, hash, token=USDC):
    return {"__typename": "User%sTransaction" % kind, "txHash": hash, "reserve": {"underlyingToken": {"address": token}}}


def kit(supplies=(), history=()):
    """An AaveKit stub: `supplies` for userSupplies, `history` for userTransactionHistory."""
    sent = []

    def post(body):
        sent.append(body)
        if "userSupplies" in body["query"]:
            return {"data": {"userSupplies": list(supplies)}}
        return {"data": {"userTransactionHistory": {"items": list(history)}}}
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


class Hashes(unittest.TestCase):
    def test_usdc_supplies_and_withdrawals_newest_first(self):
        post = kit(history=[tx("Withdraw", "0xb"), tx("Supply", "0xc", token=OTHER), {"__typename": "UserBorrowTransaction"},
                            tx("Supply", "0xa")])
        self.assertEqual(aavekit.hashes(USER, post), ["0xb", "0xa"])
        r = post.sent[0]["variables"]["r"]
        self.assertEqual((r["user"], r["filter"], r["orderBy"]), (USER, ["SUPPLY", "WITHDRAW"], {"date": "DESC"}))

    def test_no_history(self):
        self.assertEqual(aavekit.hashes(USER, kit()), [])


if __name__ == "__main__":
    unittest.main()
