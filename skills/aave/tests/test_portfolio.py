"""`scripts/portfolio.py`: what Base and AaveKit say as `portfolio/v1`, no network."""
import contextlib
import io
import json
import pathlib
import subprocess
import sys
import unittest
from decimal import Decimal as D
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "scripts"))
import aavekit  # noqa: E402
import portfolio  # noqa: E402

WALLET = "0x" + "11" * 20
FULL = {"usdc": D("540.159971"), "apy_pct": 3.3, "put_in": D("538.61"), "earned": D("1.55")}


def main(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        self_code = portfolio.main(list(argv))
    assert self_code == 0
    return json.loads(out.getvalue())


class ToPortfolio(unittest.TestCase):
    def test_one_lent_position_with_what_was_put_in_and_earned(self):
        out = portfolio.to_portfolio(WALLET, FULL, as_of="2026-12-14T00:00:00Z")
        self.assertEqual({k: out[k] for k in ("wallet", "asOf", "currency", "valueUsd", "availableUsd", "orders")},
                         {"wallet": WALLET, "asOf": "2026-12-14T00:00:00Z", "currency": "USD", "valueUsd": 540.16,
                          "availableUsd": None, "orders": []})
        self.assertNotIn("chain", out)
        (p,) = out["positions"]
        self.assertEqual((p["market"], p["side"], p["unit"], p["size"], p["valueUsd"], p["pnlUsd"]),
                         ("USDC", "lent", "USDC", 540.159971, 540.16, 1.55))
        self.assertEqual(p["details"], [{"label": "Put in", "value": "$538.61"}, {"label": "Earned", "value": "$1.55"},
                                        {"label": "APY (variable)", "value": "3.3%"},
                                        {"label": "About a week", "value": "$0.34"}])
        self.assertEqual([(l["key"], l["kind"], l["value"]) for l in p["lines"]],
                         [("put_in", "usd", 538.61), ("earned", "usd", 1.55), ("apy", "pct", 3.3), ("week", "usd", 0.34),
                          ("chain_id", "number", 8453), ("token", "text", "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913")])
        self.assertEqual([l["show"] for l in p["lines"][-2:]], ["none", "none"])
        self.assertEqual(portfolio.USDC_TOKEN.lower(), portfolio.USDC)

    def test_no_split_shows_only_the_balance_and_rate(self):
        out = portfolio.to_portfolio(WALLET, {**FULL, "put_in": None, "earned": None})
        (p,) = out["positions"]
        self.assertIsNone(p["pnlUsd"])
        self.assertEqual([l["key"] for l in p["lines"]], ["apy", "week", "chain_id", "token"])
        self.assertEqual([d["label"] for d in p["details"]], ["APY (variable)", "About a week"])

    def test_lines_fit_the_display_contract(self):
        (p,) = portfolio.to_portfolio(WALLET, FULL)["positions"]
        self.assertLessEqual(len(p["lines"]), 8)
        self.assertLessEqual(len(p["details"]), 8)
        for line in p["lines"]:
            self.assertRegex(line["key"], r"^[a-z][a-z0-9_]*$")
            self.assertIn(line["show"], ("card", "sheet", "none"))
            self.assertEqual(set(line["l10n"]), {"ko", "zh"})
            for label in (line["label"], *line["l10n"].values()):
                self.assertTrue(1 <= len(label) <= 40, label)

    def test_every_label_in_every_language(self):
        for key, labels in portfolio.LABELS.items():
            self.assertEqual(len(labels), 3, key)
            self.assertTrue(all(labels), key)

    def test_position_values_add_up_to_the_account(self):
        out = portfolio.to_portfolio(WALLET, FULL)
        self.assertAlmostEqual(sum(p["valueUsd"] for p in out["positions"]), out["valueUsd"], places=2)


class Position(unittest.TestCase):
    LONG_AGO = "2026-01-01T00:00:00Z"

    def read(self, lent, history, kit=None):
        """`lent` is what Base answers; `kit` is AaveKit's balance, read only when Base cannot be."""
        pick = lambda x: {"side_effect": x} if isinstance(x, Exception) else {"return_value": x}
        kit = kit or mock.Mock(side_effect=AssertionError("read AaveKit's balance"))
        with mock.patch.object(portfolio, "chain_lent", **pick(lent)), mock.patch.object(aavekit, "lent", kit), \
                mock.patch.object(aavekit, "history", **pick(history)):
            return portfolio.position(WALLET)

    def test_balance_and_rate_from_the_chain_split_from_aavekit(self):
        self.assertEqual(self.read((D("20.504999"), 3.3), [(D(20), self.LONG_AGO)]),
                         {"usdc": D("20.504999"), "apy_pct": 3.3, "put_in": D("20.00"), "earned": D("0.50")})

    def test_a_supply_aavekit_has_not_seen_yet_still_shows_its_balance(self):
        got = self.read((D(25), 3.3), [(D(5), self.LONG_AGO)])
        self.assertEqual((got["usdc"], got["put_in"], got["earned"]), (D(25), None, None))

    def test_the_chain_down_falls_back_to_aavekit(self):
        got = self.read(portfolio.ChainDown("x"), [(D(20), self.LONG_AGO)], kit=mock.Mock(return_value=(D("20.5"), 3.1)))
        self.assertEqual(got, {"usdc": D("20.5"), "apy_pct": 3.1, "put_in": D("20.00"), "earned": D("0.50")})

    def test_a_closed_position_does_not_count_towards_this_one(self):
        got = self.read((D(5), 3.3), [(D(100), self.LONG_AGO), (D("-100.23"), "2026-06-01T00:00:00Z"),
                                      (D(5), "2026-12-01T00:00:00Z")])
        self.assertEqual((got["put_in"], got["earned"]), (D("5.00"), D("0.00")))

    def test_everything_taken_out_reports_zero_so_the_row_does_not_keep_the_old_balance(self):
        for usdc in (D(0), D("0.009")):
            got = self.read((usdc, None), [(D(5), self.LONG_AGO), (D("-5.01"), self.LONG_AGO)])
            out = portfolio.to_portfolio(WALLET, got)
            self.assertEqual((out["valueUsd"], out["positions"], out["orders"]), (0.0, [], []))

    def test_a_wallet_that_never_lent_is_not_used(self):
        self.assertIsNone(self.read((D(0), None), []))

    def test_a_history_that_does_not_add_up_shows_no_split(self):
        got = self.read((D(20), 3.3), [(D(25), self.LONG_AGO)])
        self.assertEqual((got["usdc"], got["put_in"], got["earned"]), (D(20), None, None))

    def test_no_rate_leaves_out_its_lines(self):
        got = self.read((D(20), None), [(D(19), self.LONG_AGO)])
        (p,) = portfolio.to_portfolio(WALLET, got)["positions"]
        self.assertEqual([l["key"] for l in p["lines"]], ["put_in", "earned", "chain_id", "token"])

    def test_history_down_shows_the_balance_unsplit(self):
        down = aavekit.Unavailable("down")
        self.assertEqual(self.read((D("20.5"), 3.3), down), {"usdc": D("20.5"), "apy_pct": 3.3, "put_in": None, "earned": None})
        with self.assertRaises(aavekit.Unavailable):
            self.read((D(0), None), down)
        with self.assertRaises(aavekit.Unavailable):
            self.read(portfolio.ChainDown("x"), [], kit=mock.Mock(side_effect=down))


def rpc_answer(pool=portfolio.POOL, atoken=portfolio.AUSDC, balance=20_500_000, rate=int(0.0325 * 1e27)):
    word = lambda n: "%064x" % n
    reserve = "0x" + "".join(word(x) for x in [0, 0, rate, 0, 0, 0, 0, 0, int(atoken, 16)]) + word(0) * 6
    return [{"jsonrpc": "2.0", "id": 0, "result": "0x" + word(int(pool, 16))},
            {"jsonrpc": "2.0", "id": 2, "result": "0x" + word(balance)},
            {"jsonrpc": "2.0", "id": 1, "result": reserve}]


class ChainLent(unittest.TestCase):
    def read(self, *answers):
        sent = []

        def urlopen(req, timeout=None):
            sent.append((req.full_url, json.loads(req.data)))
            answer = answers[len(sent) - 1]
            if isinstance(answer, Exception):
                raise answer
            res = mock.MagicMock()
            res.__enter__.return_value.read.return_value = json.dumps(answer).encode()
            return res
        with mock.patch("urllib.request.urlopen", urlopen):
            got = portfolio.chain_lent(WALLET)
        return got, sent

    def test_balance_and_apy_in_one_request(self):
        (usdc, apy), sent = self.read(rpc_answer())
        self.assertEqual((usdc, apy), (D("20.5"), 3.3))
        (url, calls), = sent
        self.assertEqual(url, portfolio.RPCS[0])
        self.assertEqual(calls[2]["params"][0], {"to": portfolio.AUSDC, "data": "0x70a08231" + WALLET[2:].rjust(64, "0")})

    def test_the_second_rpc_when_the_first_fails(self):
        (usdc, _), sent = self.read(OSError("down"), rpc_answer(balance=0))
        self.assertEqual((usdc, [u for u, _ in sent]), (D(0), portfolio.RPCS))

    def test_no_rpc_or_other_contracts_are_chain_down(self):
        for answers in [(OSError("a"), OSError("b")),
                        ([{"id": 0, "error": {"message": "x"}}], [{"id": 0, "result": "0x"}]),
                        (rpc_answer(pool="0x" + "22" * 20),),
                        (rpc_answer(atoken="0x" + "33" * 20),)]:
            with self.assertRaises(portfolio.ChainDown, msg=answers):
                self.read(*answers)


class Main(unittest.TestCase):
    def test_done(self):
        with mock.patch.object(portfolio, "position", return_value=FULL) as position:
            out = main("--walletid", "w1", "--address", WALLET.upper().replace("0X", "0x"))
        self.assertEqual((out["ok"], out["status"], out["data"]["wallet"]), (True, "done", WALLET))
        self.assertEqual(position.call_args[0][0], WALLET)

    def test_never_lent_is_not_used(self):
        with mock.patch.object(portfolio, "position", return_value=None):
            self.assertEqual(main("--address", WALLET), {"ok": True, "status": "not_used"})

    def test_aavekit_down_or_limiting(self):
        for err, code in [(aavekit.Unavailable("down"), "VENUE_DOWN"),
                          (aavekit.Unavailable("slow down", rate_limited=True), "RATE_LIMITED"),
                          (KeyError("balance"), "UNEXPECTED")]:
            with mock.patch.object(portfolio, "position", side_effect=err):
                out = main("--address", WALLET)
            self.assertEqual((out["ok"], out["error"]["code"]), (False, code))

    def test_bad_arguments(self):
        for argv in [(), ("--address", "0x12"), ("--address", WALLET, "--chain", "1")]:
            self.assertEqual(main(*argv)["error"]["code"], "BAD_ARGS", argv)

    def test_writes_nothing_beside_the_scripts(self):
        before = sorted(p.name for p in (ROOT / "scripts").iterdir())
        stub = ("import sys, runpy; sys.argv=['portfolio.py','--address','%s'];"
                "import urllib.request as u; u.urlopen=lambda *a, **k: (_ for _ in ()).throw(OSError('offline'));"
                "runpy.run_path('scripts/portfolio.py', run_name='__main__')") % WALLET
        done = subprocess.run([sys.executable, "-c", stub], cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(json.loads(done.stdout)["error"]["code"], "VENUE_DOWN")
        self.assertEqual(sorted(p.name for p in (ROOT / "scripts").iterdir()), before)


if __name__ == "__main__":
    unittest.main()
