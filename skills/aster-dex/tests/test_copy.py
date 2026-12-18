"""Copy trading: a leader's doorbell and ready, `copytrade.py`'s four commands, and a copy's exit."""
import contextlib
import hashlib
import io
import json
import os
import pathlib
import re
import sys
import unittest
from decimal import Decimal as D

HERE = pathlib.Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import aster_sign as s  # noqa: E402
import copytrade  # noqa: E402
import portfolio  # noqa: E402
import test_aster as rig  # noqa: E402
import venue  # noqa: E402

OWNER, OWNER_KEY = rig.OWNER, rig.OWNER_KEY
ENV = ("BEVO_SESSION_ID", "BEVO_SERVICE_ID", "BEVO_COPY_SKILLS", "BEVO_VERIFY", "BEVO_VERIFY_WALLET",
       "BEVO_VERIFY_CREDENTIAL", "BEVO_VERIFY_PENDING", "BEVO_VERIFY_SIGNATURE", "BEVO_DUTY_VERSION",
       "BEVO_SIGNER_ADDRESS")
HISTORY = "/fapi/v3/aster/deposit-withdraw-history"


class Fake(rig.FakeAster):
    """Aster with its order list, its deposit list, and a withdrawal that takes the money out."""

    def __init__(self, mod, clock):
        super().__init__(mod, clock)
        self.history = []

    def __call__(self, method, url, body=None, timeout=20):
        if method == "DELETE" and url.endswith("/fapi/v3/agent"):
            q = dict(rig.urllib.parse.parse_qsl(body))
            self.calls.append(rig.Call(method, "/fapi/v3/agent", q, list(q), body))
            message = {"AgentAddress": q["agentAddress"], "AsterChain": q["asterChain"], "User": q["user"], "Nonce": q["nonce"]}
            digest = s.typed_digest(s.aster_domain(56), "DelAgent", copytrade.DEL_AGENT_FIELDS, message)
            assert s.recover(digest, q["signature"]).lower() == q["user"].lower()
            self.agents[q["user"].lower()].pop(q["agentAddress"].lower())
            return {"code": 200}
        return super().__call__(method, url, body, timeout)

    def _answer(self, method, path, q, body):
        start, end = int(q.get("startTime") or 0), int(q.get("endTime") or 1 << 62)
        if path == HISTORY:
            return list(self.history)
        if path == "/fapi/v3/allOrders":
            return [dict(o) for o in self.orders if start <= o["updateTime"] <= end]
        if path == "/fapi/v3/userTrades":
            return [t for t in super()._answer(method, path, q, body) if t["time"] <= end]
        if path == "/aster-chain/v3/perp/user-withdraw":
            self.cash("0")
        got = super()._answer(method, path, q, body)
        if path == "/fapi/v3/registerAndApproveAgent":
            self.agents[q["user"].lower()][q["agentAddress"].lower()].update(
                {k: q[k] == "true" for k in ("canSpotTrade", "canPerpTrade", "canWithdraw")})
        return got

    def cash(self, usd):
        for name in ("totalWalletBalance", "totalMarginBalance", "availableBalance", "maxWithdrawAmount"):
            self.account[name] = usd


class CopyTest(rig.AsterTest):
    def setUp(self):
        super().setUp()
        saved = {k: os.environ.pop(k, None) for k in ENV}
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in saved.items()])
        fake = Fake(self.a, self.clock)
        fake.agents = self.fake.agents
        self.fake = self.a._http = fake
        for mod in (copytrade, venue, portfolio):
            for name, value in (("aster", self.a), ("ApiError", self.a.ApiError), ("Refused", self.a.Refused),
                                ("time", self.clock), ("D", self.a.D)):
                if hasattr(mod, name):
                    self.addCleanup(setattr, mod, name, getattr(mod, name))
                    setattr(mod, name, value)
        self.butler.auto = True

    def duty(self, copy=True, service="svc-1"):
        os.environ["BEVO_SESSION_ID"] = f"agent:main:bevo:duty:{service}"
        os.environ["BEVO_SERVICE_ID"] = service
        if copy:
            os.environ["BEVO_COPY_SKILLS"] = json.dumps([{"name": "aster-dex"}])
        self.a.IN_DUTY = True

    def rang(self):
        rung = []
        self.a.bevo_copy = lambda kind: rung.append(kind) or {"sent": True}
        return rung

    def run_cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = copytrade.cli(list(argv))
        return code, json.loads(out.getvalue())

    def action(self, verb="open", side="long", market="BTCUSDT", lev=10, fraction=0.5, lead=100000.0, **over):
        size = {"basis": "cash", "cashFraction": fraction} if verb == "open" else \
            {"basis": "position", "positionFraction": fraction}
        return json.dumps({"v": 3, "verb": verb, "side": side, "venue": "aster-dex", "market": "perps",
                           "instrument": {"positionKey": market, "name": market, "leverage": lev}, "size": size,
                           "leaderFill": {"price": lead, "priceUsd": lead}, "book": {"cashUsd": 0},
                           "expiresAt": rig.iso(self.clock.time() + 120), **over})

    def copy(self, key="k1", **kw):
        code, out = self.run_cli("copy", "--action", self.action(**kw), "--idempotency-key", key)
        self.assertEqual(code, 0, out)
        return out

    def orders(self):
        return [p for p in self.posts("/fapi/v3/order")]


class LeaderTest(CopyTest):
    def open(self, key="k1"):
        return self.a.main(["open", "--market", "BTC", "--side", "long", "--margin", "100", "--leverage", "10",
                            "--key", key])

    def test_a_leader_s_confirmed_fill_carries_its_key_and_rings_the_doorbell(self):
        rung = self.rang()
        self.duty(copy=False)
        out = self.open()
        self.assertEqual(out["copy"], {"schema": 1, "idempotencyKey": f"aster-dex:{OWNER}:BTCUSDT:{out['order']['orderId']}"})
        self.assertEqual(rung, ["doorbell"])
        self.assertNotIn("copy", self.open())  # replayed: it was said once
        self.assertEqual(rung, ["doorbell"])

    def test_a_copy_the_verifier_and_an_unfilled_order_say_nothing(self):
        rung = self.rang()
        self.duty()
        self.assertNotIn("copy", self.open())
        os.environ.pop("BEVO_COPY_SKILLS")
        os.environ["BEVO_VERIFY"] = "1"
        self.assertNotIn("copy", self.open("k2"))
        os.environ.pop("BEVO_VERIFY")
        self.fake.fill_nothing = True
        self.assertNotIn("copy", self.open("k3"))
        self.assertEqual(rung, [])

    def test_ready_is_said_once_per_duty_version_and_only_with_the_minimum_free(self):
        rung = self.rang()
        self.duty(copy=False)
        os.environ["BEVO_DUTY_VERSION"] = "3"
        self.fake.cash("9.99")
        self.a.ready(OWNER, "5", None, "r1")
        self.assertEqual(rung, [])
        self.fake.cash("10")
        self.a.ready(OWNER, "5", None, "r1")
        self.a.ready(OWNER, "5", None, "r1")
        self.assertEqual(rung, ["ready"])
        os.environ["BEVO_DUTY_VERSION"] = "4"
        self.a.ready(OWNER, "5", None, "r1")
        self.assertEqual(rung, ["ready", "ready"])

    def test_an_image_without_bevo_copy_is_silent(self):
        self.duty(copy=False)
        os.environ["PATH"], saved = self.home, os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", saved)
        self.assertIn("copy", self.open())


class SetupTest(CopyTest):
    APPROVED = False

    def setUp(self):
        super().setUp()
        self.duty()
        self.fake.cash("0")
        self.fund("40")

    def fund(self, base):
        self.butler.wallets = [{"address": OWNER, "walletId": "w9", "status": "active",
                                "balances": [{"symbol": "USDC", "chainId": 8453, "amount": base}]}]

    def setup_once(self, *argv, key="s1"):
        code, out = self.run_cli("copy-setup", "--idempotency-key", key, *argv)
        self.assertEqual(code, 0, out)
        return out

    def test_it_approves_the_key_bridges_deposits_once_and_is_ready_when_credited(self):
        self.assertEqual(self.setup_once()["stage"], "bridging")
        agent = next(iter(self.fake.agents[OWNER].values()))
        self.assertEqual((agent["canSpotTrade"], agent["canPerpTrade"], agent["canWithdraw"]), (False, True, False))
        trade = self.butler.trades[0]
        self.assertEqual((rig.opt(trade, "--amount-in"), rig.opt(trade, "--token-out"), rig.opt(trade, "--chain-out")),
                         ("40", "usdt", "56"))
        self.assertNotIn("--wallet", trade)  # the platform refuses a copy that names one
        self.fund("0")
        self.bsc = D("39.876")
        # The swap landed: the same run sends the USDT and waits for Aster's credit.
        self.assertEqual(self.setup_once()["stage"], "crediting")
        self.fake.cash("39.87")
        self.assertEqual(self.setup_once(), {"ok": True, "ready": True})
        self.fake.cash("0")
        self.assertEqual(self.setup_once(), {"ok": True, "ready": True})
        self.assertEqual((len(self.butler.trades), len(self.butler.sends)), (1, 1))

    def test_one_run_sets_up_whole_when_the_swap_and_the_credit_land_within_it(self):
        start = self.clock.time()
        real_ready = self.a.ready

        def landing(owner, need, deposit, key):
            if self.butler.trades and self.clock.time() - start >= 40:
                self.fund("0")
                self.bsc = D("39.876")
            if self.butler.sends and self.clock.time() - start >= 90:
                self.fake.cash("39.87")
            return real_ready(owner, need, deposit, key)
        self.a.ready = landing
        self.assertEqual(self.setup_once(), {"ok": True, "ready": True})
        self.assertEqual((len(self.butler.trades), len(self.butler.sends)), (1, 1))
        self.assertLess(self.clock.time() - start, copytrade.SETUP_RUN_S)

    def test_a_run_starts_no_step_past_its_time_and_the_next_run_resumes(self):
        calls = []
        real_ready = self.a.ready

        def counted(owner, need, deposit, key):
            calls.append(self.clock.time())
            return real_ready(owner, need, deposit, key)
        self.a.ready = counted
        start = self.clock.time()
        self.assertEqual(self.setup_once()["stage"], "bridging")
        self.assertLessEqual(calls[-1] - start, copytrade.SETUP_RUN_S)
        self.assertGreater(len(calls), 2)
        self.fund("0")
        self.bsc = D("39.876")
        self.assertEqual(self.setup_once()["stage"], "crediting")
        self.assertEqual((len(self.butler.trades), len(self.butler.sends)), (1, 1))

    def test_an_answer_that_is_no_step_under_way_ends_the_run_at_once(self):
        self.butler.trade_answer = lambda argv: {"status": "refused", "error": "no route"}
        start = self.clock.time()
        self.assertNotIn("fatal", self.setup_once())
        self.assertLess(self.clock.time() - start, copytrade.SETUP_POLL_S)

    def test_a_budget_is_the_most_that_leaves_the_wallet_and_is_kept(self):
        self.setup_once("--usd", "15")
        self.assertEqual(rig.opt(self.butler.trades[0], "--amount-in"), "15")
        self.bsc = D("14.95")
        self.setup_once("--usd", "40")
        amount = int(rig.opt(self.butler.sends[0], "--data")[-64:], 16)
        self.assertEqual(amount, 14_950_000_000_000_000_000)

    def sent_usdt(self):
        return [int(rig.opt(t, "--data")[-64:], 16) / 10 ** 18 for t in self.butler.sends]

    def test_usdt_already_in_the_wallet_is_topped_up_before_the_one_deposit(self):
        self.bsc = D("6")
        self.assertEqual(self.setup_once("--usd", "40")["stage"], "bridging")
        self.assertEqual((rig.opt(self.butler.trades[0], "--amount-in"), self.butler.sends), ("34", []))
        # What it held before the move is not the move landing.
        self.assertEqual((self.setup_once()["stage"], self.butler.sends), ("bridging", []))
        self.bsc = D("39.9")
        self.assertEqual(self.setup_once()["stage"], "crediting")
        self.assertEqual((self.sent_usdt(), len(self.butler.trades)), ([39.9], 1))

    def test_a_top_up_too_small_to_swap_is_left_and_the_usdt_goes_in(self):
        self.fund("2")
        self.bsc = D("12")
        self.assertEqual(self.setup_once()["stage"], "crediting")
        self.assertEqual((self.sent_usdt(), self.butler.trades), ([12.0], []))

    def test_below_the_minimum_is_fatal_at_once_for_a_budget_and_later_for_a_wallet(self):
        self.assertEqual(self.setup_once("--usd", "9.99"), {"ok": True, "ready": False, "fatal": "below_minimum"})
        self.fund("9")
        self.assertEqual(self.setup_once(key="s2")["reason"], "setting_up")
        self.clock.skip(1801)
        self.assertEqual(self.setup_once(key="s2"), {"ok": True, "ready": False, "fatal": "below_minimum"})

    def test_a_declined_deposit_is_fatal_after_three_tries(self):
        self.butler.trade_answer = lambda argv: {"status": "refused", "error": "no route"}
        got = [self.setup_once() for _ in range(3)]
        self.assertEqual([g.get("fatal") for g in got], [None, None, "deposit_failed"])

    def test_money_coming_home_from_an_exit_is_left_alone(self):
        (pathlib.Path(self.home) / f"copy-exited-{OWNER}.json").write_text(json.dumps({"at": self.clock.time()}))
        self.assertEqual(self.setup_once()["reason"], "setting_up")
        self.assertEqual(self.butler.trades, [])

    def test_it_runs_only_in_a_duty_with_its_own_wallet(self):
        self.butler.scope = "main"
        self.assertEqual(self.run_cli("copy-setup", "--idempotency-key", "s1")[0], 2)
        os.environ.pop("BEVO_SERVICE_ID")
        self.assertEqual(self.run_cli("copy-setup", "--idempotency-key", "s1")[0], 2)


class OrderTest(CopyTest):
    def setUp(self):
        super().setUp()
        self.duty()
        self.fake.books["BTCUSDT"] = {"asks": [["100010.0", "50"]], "bids": [["99990.0", "50"]]}
        self.fake.marks["BTCUSDT"] = "100000"

    def test_an_open_spends_its_share_at_the_leader_s_leverage_isolated_and_labelled(self):
        out = self.copy()
        sent = self.orders()[0]
        label = "cp-" + hashlib.sha256(b"k1").hexdigest()[:20]
        self.assertEqual((sent["newClientOrderId"], sent["side"], sent["timeInForce"], sent["price"]),
                         (label, "BUY", "IOC", "101000"))
        self.assertNotIn("reduceOnly", sent)
        self.assertEqual((self.fake.leverage["BTCUSDT"], self.fake.margin_type["BTCUSDT"]), (10, "isolated"))
        qty, cost = out["fill"]["quantity"], out["fill"]["amountUsd"]
        self.assertLessEqual(cost / 10 + cost * 0.0004, 500)
        self.assertGreater(cost / 10 + cost * 0.0004, 480)
        self.assertEqual((out["status"], qty), ("executed", float(sent["quantity"])))

    def test_the_share_is_of_the_whole_cash_and_never_more_than_aster_holds(self):
        self.copy(fraction=0.5, book={"cashUsd": 3000})
        qty = D(self.orders()[0]["quantity"])
        # 1% above the mark costs its opening loss too: all of $1000 at 10x, with that room left.
        self.assertTrue(D("0.085") < qty < D("0.1"), qty)

    def test_one_key_never_trades_twice_even_when_the_answer_was_lost(self):
        self.assertEqual(self.copy(), self.copy())
        real = self.a.signed

        def lost(owner, method, path, *a, **k):
            got = real(owner, method, path, *a, **k)
            if method == "POST" and path == "/fapi/v3/order":
                raise self.a.Refused("cannot reach Aster (timed out); nothing is known")
            return got
        self.a.signed = lost
        code, out = self.run_cli("copy", "--action", self.action(), "--idempotency-key", "k2")
        self.assertEqual((code, out["error"]["code"]), (1, "unreadable"))
        self.a.signed = real
        self.assertEqual(self.copy("k2")["status"], "executed")
        self.assertEqual(len(self.orders()), 2)

    def test_an_order_that_may_still_land_is_not_sent_again_at_once(self):
        real = self.a.signed

        def never(owner, method, path, *a, **k):
            if method == "POST" and path == "/fapi/v3/order":
                raise self.a.Refused("cannot reach Aster (timed out); nothing is known")
            return real(owner, method, path, *a, **k)
        self.a.signed = never
        run = lambda: self.run_cli("copy", "--action", self.action(), "--idempotency-key", "k1")  # noqa: E731
        self.assertEqual(run()[0], 1)
        self.a.signed = real
        self.assertEqual((run()[0], len(self.orders())), (1, 0))
        self.clock.skip(71)
        self.assertEqual((run()[1]["status"], len(self.orders())), ("executed", 1))

    def test_a_close_is_reduce_only_by_fraction_and_wider_on_a_retry(self):
        self.fake.hold("BTCUSDT", "0.01", "99000")
        out = self.copy(verb="close", fraction=0.5)
        sent = self.orders()[0]
        self.assertEqual((sent["side"], sent["quantity"], sent["reduceOnly"], sent["price"]),
                         ("SELL", "0.005", "true", "99000"))
        self.assertEqual(out["fill"]["quantity"], 0.005)
        self.copy("k2", verb="close", fraction=1, retry=5)
        sent = self.orders()[1]
        self.assertEqual((sent["quantity"], sent["price"]), ("0.005", "95000"))  # inside Aster's own price bound

    def test_the_leader_s_leverage_is_lowered_to_the_market_s_cap_and_kept_on_an_add(self):
        self.copy(lev=125)
        self.assertEqual(self.fake.leverage["BTCUSDT"], 50)
        self.copy("k2", lev=5, fraction=0.1)
        self.assertEqual(self.fake.leverage["BTCUSDT"], 50)

    def test_every_skip_is_worded_in_every_language_within_the_platform_s_limit(self):
        values = {"coin": "1000SHIB", "least": "0.001", "need": "123456.78", "have": "12345.67", "band": "1"}
        for words, said in copytrade.SKIP_WORDS.items():
            self.assertEqual(set(said), set(self.a.SUMMARY), words)
            for lang in said:
                self.a._LANG[:] = [lang]
                text = copytrade.skipped(words, words=words, **values)["message"]
                self.assertLessEqual(len(text), 300, words)
                self.assertNotRegex(text, r"[{}]|https?:|Ondo")

    def test_a_skip_is_worded_in_the_owner_s_app_language(self):
        for locale, lang in (("ko", "ko"), ("zh-CN", "zh"), ("fr", "en"), (None, "en")):
            self.a._LANG.clear()
            self.butler.locale = locale
            got = self.copy(f"lang-{locale}", expiresAt=rig.iso(self.clock.time() - 1))
            self.assertEqual(got["message"], copytrade.SKIP_WORDS["expired"][lang])

    def test_a_skip_for_want_of_money_says_how_much_would_follow_the_open(self):
        cases = [  # free at Aster, elsewhere, the share, the reason
            ("10", 0, 0.01, "below_minimum"), ("4", 6, 0.01, "below_minimum"), ("0.1", 400, 0.5, "venue_cash_short"),
            ("5", 0, 1, "below_minimum")]
        for i, (free, book, fraction, reason) in enumerate(cases):
            self.fake.cash(free)
            kw = dict(fraction=fraction, book={"cashUsd": book})
            got = self.copy(f"need-{i}", **kw)
            needs, has = re.fullmatch(r"needs \$([\d.]+), has \$([\d.]+)", got["detail"]).groups()
            everywhere = book if reason == "below_minimum" else 0
            self.assertEqual((got["reason"], float(has)), (reason, float(free) + everywhere))
            self.assertTrue("$" + needs in got["message"] and "$" + has in got["message"], got)
            # That much is enough, and a little less is not.
            for j, (more, status) in enumerate(((float(needs), "executed"), (0.95 * float(needs), "skipped"))):
                self.fake.cash(str(round(more - everywhere, 4)))
                again = self.copy(f"need-{i}-{j}", **kw)
                self.assertEqual(again["status"], status, (i, more, again))

    def test_what_it_will_not_place_is_a_skip_with_its_reason(self):
        self.fake.hold("ETHUSDT", "-1", "3000")
        cases = [
            (dict(expiresAt=rig.iso(self.clock.time() - 1)), "expired"),
            (dict(market="NOPEUSDT"), "unsupported"), (dict(lev=0), "unsupported"),
            (dict(fraction=0), "fraction_unknown"), (dict(fraction=1.5), "fraction_unknown"),
            (dict(lead=0), "price_unknown"), (dict(market="OLDUSDT", lead=1), "price_unknown"),
            (dict(lead=90000.0), "price_off_mark"), (dict(side="short", lead=110000.0), "price_off_mark"),
            (dict(fraction=0.001), "below_minimum"), (dict(verb="close"), "nothing_held"),
            (dict(market="ETHUSDT", lead=3000.0), "opposite_held"),
            (dict(verb="close", market="ETHUSDT", side="long"), "nothing_held")]
        for i, (kw, reason) in enumerate(cases):
            out = self.copy(f"s{i}", **kw)
            self.assertEqual((out["status"], out["reason"], "message" in out),
                             ("skipped", reason, reason != "nothing_held"), kw)
        self.fake.cash("1")
        self.assertEqual(self.copy("cash", fraction=0.5, book={"cashUsd": 5000})["reason"], "venue_cash_short")
        self.fake.cash("1000")
        self.fake.fill_nothing = True
        self.assertEqual(self.copy("none")["reason"], "not_filled")
        self.vault.items[OWNER]["approved"] = False
        self.a._CREDS.clear()
        self.assertEqual(self.copy("cold")["reason"], "not_ready")
        self.assertEqual(len(self.orders()), 1)

    def test_a_clear_refusal_is_a_skip(self):
        self.fake.fail("POST", "/fapi/v3/order", -2019, "Margin is insufficient.")
        self.assertEqual(self.copy()["reason"], "venue_cash_short")
        self.fake.fail("POST", "/fapi/v3/order", -4164, "Order's notional must be no smaller than 5")
        self.assertEqual(self.copy("k2")["reason"], "not_filled")


class WatchTest(CopyTest):
    def setUp(self):
        super().setUp()
        self.duty(copy=False)
        self.clock.now = 1_797_000_000.0
        self.approved()
        self.fake.books["BTCUSDT"] = {"asks": [["100000.0", "50"]], "bids": [["99900.0", "50"]]}

    def watch(self, cursor=None):
        code, out = self.run_cli("copy-watch", *(["--cursor", cursor] if cursor else []))
        self.assertEqual(code, 0, out)
        return out

    def trade(self, side, qty, cid, price=None):
        self.clock.skip(1)
        return self.a.signed(OWNER, "POST", "/fapi/v3/order", [
            ("symbol", "BTCUSDT"), ("side", side), ("type", "LIMIT"), ("timeInForce", "IOC"), ("quantity", qty),
            ("price", price or ("200000" if side == "BUY" else "1")), ("newClientOrderId", cid)])

    def start(self):
        self.fake.leverage["BTCUSDT"], self.fake.margin_type["BTCUSDT"] = 10, "isolated"
        cursor = self.watch()["cursor"]
        self.clock.skip(20)
        return cursor

    def test_a_first_read_replays_nothing_and_the_next_gives_each_fill_once(self):
        cursor = self.start()
        o = self.trade("BUY", "0.01", "cp-abc")
        got = self.watch(cursor)
        fill = got["fills"][0]
        self.assertEqual((fill["idempotencyKey"], fill["verb"], fill["side"], fill["clientRef"], fill["route"]),
                         (f"aster-dex:{OWNER}:BTCUSDT:{o['orderId']}", "open", "long", "cp-abc", "ioc"))
        self.assertEqual(fill["instrument"], {"positionKey": "BTCUSDT", "name": "BTCUSDT", "leverage": 10})
        self.assertAlmostEqual(fill["spendUsd"], 100 + 0.4)
        self.assertAlmostEqual(fill["venueCashBeforeUsd"], 1000 + 100.4)
        self.assertEqual(got["positions"][0]["quantity"], 0.01)
        self.assertEqual(self.watch(got["cursor"])["fills"], [])
        self.assertEqual(self.watch(cursor)["fills"], got["fills"])

    def test_a_partial_close_a_full_close_and_a_flip(self):
        cursor = self.start()
        for side, qty, cid in (("BUY", "0.02", "a"), ("SELL", "0.005", "b"), ("SELL", "0.025", "c")):
            self.trade(side, qty, cid)
        fills = self.watch(cursor)["fills"]
        self.assertEqual([(f["verb"], f["side"], f.get("positionFraction")) for f in fills],
                         [("open", "long", None), ("close", "long", 0.25), ("close", "long", 1.0), ("open", "short", None)])
        self.assertTrue(fills[3]["idempotencyKey"].endswith(":flip"))
        # $100 a coin lost on 0.005, and the fee on $499.50.
        self.assertAlmostEqual(fills[1]["fill"]["realisedUsd"], -0.5 - 0.1998)

    def test_an_idle_cursor_moves_up_and_a_resting_order_s_late_fill_is_still_read(self):
        self.fake.rest("BTCUSDT", "BUY", "LIMIT", price="90000", qty="0.01", cid="rest-1")
        cursor = self.start()
        for _ in range(3):
            self.clock.skip(5 * 86400)
            cursor = self.watch(cursor)["cursor"]
        order = self.fake.orders[0]
        self.clock.skip(5)
        self.fake._fill(order, D("0.01"), D("900"))
        order["status"] = "FILLED"
        self.fake.trades[-1]["maker"] = True
        fill = self.watch(cursor)["fills"][0]
        self.assertEqual((fill["route"], fill["clientRef"]), ("gtc", "rest-1"))
        self.assertTrue(fill["idempotencyKey"].endswith(f":{order['orderId']}:1"))

    def test_a_liquidation_is_forced(self):
        cursor = self.start()
        self.trade("BUY", "0.01", "a")
        self.trade("SELL", "0.01", "autoclose-177")
        self.assertEqual([f.get("forced") for f in self.watch(cursor)["fills"]], [None, True])

    def test_positions_that_do_not_match_the_fills_wait_then_are_taken_as_they_are(self):
        cursor = self.start()
        self.trade("BUY", "0.01", "a")
        self.fake.pos["BTCUSDT"]["amt"] = D("0.03")
        code, out = self.run_cli("copy-watch", "--cursor", cursor)
        self.assertEqual((code, out["error"]["code"]), (1, "unreadable"))
        self.clock.skip(601)
        self.assertEqual([f["verb"] for f in self.watch(cursor)["fills"]], ["open"])

    def test_more_fills_than_one_answer_holds_come_over_several_reads(self):
        cursor, self.fake.books["BTCUSDT"]["asks"] = self.start(), [["100000.0", "5000"]]
        for i in range(70):
            self.trade("BUY", "0.001", f"c{i}")
        first = self.watch(cursor)
        second = self.watch(first["cursor"])
        refs = [f["clientRef"] for f in first["fills"] + second["fills"]]
        self.assertEqual((len(first["fills"]), refs), (60, [f"c{i}" for i in range(70)]))

    def test_a_full_page_is_read_again_in_halves(self):
        rows = [{"time": t} for t in range(0, 5000)]

        def fetch(path, params):
            q = dict(params)
            return [r for r in rows if q["startTime"] <= r["time"] <= q["endTime"]][-q["limit"]:]
        self.assertEqual(copytrade.rows_between(fetch, "/x", [], 0, 4999), rows)

    def test_flows_account_and_orders_add_up(self):
        self.fake.history = [{"type": "DEPOSIT", "asset": "USDT", "amount": "40", "state": "SUCCESS"},
                             {"type": "DEPOSIT", "asset": "USDT", "amount": "7", "state": "PENDING"},
                             {"type": "WITHDRAW", "asset": "USDT", "amount": "12", "state": "SUCCESS"},
                             {"type": "WITHDRAW", "asset": "USDT", "amount": "5", "state": "FAILED"},
                             {"type": "DEPOSIT", "asset": "BNB", "amount": "1", "state": "SUCCESS"}]
        self.fake.hold("BTCUSDT", "0.01", "99950")
        self.fake.rest("BTCUSDT", "BUY", "LIMIT", price="90000", qty="0.01")
        self.fake.rest("BTCUSDT", "SELL", "STOP_MARKET", stop="90000", close=True)
        got = self.watch()
        self.assertEqual(got["flows"], {"depositedUsd": 40.0, "withdrawnUsd": 12.0, "transferredOutUsd": 0.0})
        self.assertEqual(got["account"]["inTransitUsd"], 7.0)
        self.assertEqual(got["account"]["freeUsd"], 999.5)
        self.assertEqual([o["reservedUsd"] for o in got["account"]["orders"]], [90.0, 0.0])
        self.assertEqual([p["key"] for p in got["account"]["positions"]], ["BTCUSDT"])

    def test_no_key_or_no_deposit_is_not_used(self):
        self.fake.deposited = False
        self.assertTrue(self.watch()["notUsed"])
        self.vault.items.clear()
        self.a._CREDS.clear()
        self.assertTrue(self.watch()["notUsed"])

    def test_a_rate_limit_says_so(self):
        self.fake.fail("GET", "/fapi/v3/account", -1003, "Too many requests")
        code, out = self.run_cli("copy-watch")
        self.assertEqual((code, out["retry"], out["error"]["code"]), (1, True, "rate_limited"))
        self.assertEqual(self.run_cli("copy-watch", "--cursor", "junk")[0], 2)


class VerifierTest(CopyTest):
    APPROVED = False

    def setUp(self):
        super().setUp()
        os.environ["BEVO_VERIFY"], os.environ["BEVO_VERIFY_WALLET"] = "1", s.checksum(OWNER)

        def none(*a, **k):
            raise AssertionError("the verifier has no Butler CLI and no vault")
        self.a._butler = self.a._vault = none

    def grant(self, key=OWNER_KEY, credential=None):
        os.environ["BEVO_VERIFY_CREDENTIAL"] = json.dumps(credential)
        code, out = self.run_cli("copy-grant")
        asked = []
        while out.get("needsSignature"):
            ask = out["needsSignature"]
            asked.append(ask["payload"]["primaryType"])
            os.environ["BEVO_VERIFY_PENDING"] = out["pending"]
            os.environ["BEVO_VERIFY_SIGNATURE"] = s.sign_digest(rig.digest_of(ask["payload"]), key)
            code, out = self.run_cli("copy-grant")
            os.environ.pop("BEVO_VERIFY_PENDING")
        return code, out, asked

    def test_the_key_it_makes_can_read_and_nothing_else(self):
        code, out, asked = self.grant()
        self.assertEqual((code, asked), (0, ["Message"]))
        agent = self.fake.agents[OWNER][out["credential"]["address"].lower()]
        self.assertEqual([agent[k] for k in ("canSpotTrade", "canPerpTrade", "canWithdraw")], [False] * 3)
        os.environ["BEVO_VERIFY_CREDENTIAL"] = json.dumps(out["credential"])
        before = sorted(os.listdir(self.home))
        code, got = self.run_cli("copy-watch")
        self.assertEqual((code, got["equityUsd"]), (0, 1000.0))
        self.assertEqual(sorted(os.listdir(self.home)), before)

    def test_a_renewal_removes_the_key_it_replaces(self):
        _, first, _ = self.grant()
        code, second, asked = self.grant(credential=first["credential"])
        self.assertEqual((code, asked), (0, ["Message", "DelAgent"]))
        self.assertEqual(list(self.fake.agents[OWNER]), [second["credential"]["address"].lower()])

    def test_another_wallet_s_signature_makes_nothing(self):
        code, out, _ = self.grant(key="0x" + "11" * 32)
        self.assertEqual((code, self.fake.agents.get(OWNER)), (2, None))

    def test_no_key_and_a_removed_key_ask_for_a_grant(self):
        self.assertEqual(self.run_cli("copy-watch")[1]["error"]["code"], "no_credential")
        _, out, _ = self.grant()
        self.fake.agents.clear()
        os.environ["BEVO_VERIFY_CREDENTIAL"] = json.dumps(out["credential"])
        self.assertEqual(self.run_cli("copy-watch")[1]["error"]["code"], "no_credential")

    def test_it_runs_nothing_that_trades(self):
        self.assertEqual(self.run_cli("copy", "--action", "{}", "--idempotency-key", "k")[0], 2)
        self.assertEqual(self.run_cli("copy-setup", "--idempotency-key", "k")[0], 2)
        os.environ.pop("BEVO_VERIFY")
        self.assertEqual(self.run_cli("copy-grant")[0], 2)


class ExitTest(CopyTest):
    KEY = "copyexit:41"

    def setUp(self):
        super().setUp()
        self.duty()
        os.environ["BEVO_SIGNER_ADDRESS"] = OWNER
        self.fake.fee = 0.1

    def exit(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = venue.main(["withdraw", *(argv or ("--walletid", "w", "--address", OWNER, "--all", "--idempotency-key",
                                                      self.KEY, "--json"))])
        return code, json.loads(out.getvalue() or "null")

    def test_it_closes_withdraws_once_and_is_empty_from_then_on(self):
        self.fake.hold("BTCUSDT", "0.01", "99000")
        code, got = self.exit()
        self.assertEqual((code, got["empty"], got["withdrawalSent"], got["kept"], got["pending"]), (0, True, 999.9, [], []))
        label = "cp-" + hashlib.sha256(self.KEY.encode()).hexdigest()[:20]
        self.assertEqual(self.orders()[0]["newClientOrderId"], label + "-1")
        code, again = self.exit()
        self.assertEqual((again["empty"], again["withdrawalSent"], len(self.fake.withdrawals)), (True, 999.9, 1))
        self.assertTrue((pathlib.Path(self.home) / f"copy-exited-{OWNER}.json").exists())

    def test_money_stays_until_every_position_is_closed_and_each_close_is_its_own_order(self):
        self.fake.hold("BTCUSDT", "0.01", "99000")
        self.fake.fill_nothing = True
        _, got = self.exit()
        self.assertEqual((got["empty"], [p["key"] for p in got["pending"]], self.fake.withdrawals), (False, ["cash"], []))
        self.fake.fill_nothing = False
        _, got = self.exit()
        self.assertTrue(got["empty"])
        self.assertEqual([o["newClientOrderId"][-2:] for o in self.orders()], ["-1", "-2"])

    def test_a_withdrawal_whose_answer_was_lost_is_counted_once_the_money_has_left(self):
        real = self.a._hands_free

        def lost(*a):
            real(*a)
            raise self.a.Refused("cannot reach Aster (timed out); nothing is known")
        self.a._hands_free = lost
        _, got = self.exit()
        self.assertEqual((got["empty"], got["withdrawalSent"]), (False, 0))
        self.a._hands_free = real
        _, got = self.exit()
        self.assertEqual((got["empty"], got["withdrawalSent"], len(self.fake.withdrawals)), (True, 999.9, 1))

    def test_one_that_never_left_is_sent_again(self):
        real, self.a._hands_free = self.a._hands_free, lambda *a: {"done": False}
        self.assertEqual(self.exit()[1]["withdrawalSent"], 0)
        self.a._hands_free = real
        self.clock.skip(60)
        self.assertEqual(self.exit()[1]["withdrawalSent"], 999.9)

    def test_a_deposit_still_on_its_way_keeps_it_open(self):
        self.fake.deposited = False
        (pathlib.Path(self.home) / "ready.json").write_text(json.dumps(
            {f"{OWNER}:s1": {"sent": {"key": "x", "amount": 39.87, "at": self.clock.time() - 20, "before": 0}}}))
        _, got = self.exit()
        self.assertEqual((got["empty"], got["pending"][0]["key"]), (False, "arriving"))
        self.fake.deposited = True
        self.fake.history = [{"type": "DEPOSIT", "asset": "USDT", "amount": "39.87", "state": "SUCCESS"}]
        self.assertTrue(self.exit()[1]["empty"])

    def test_dust_and_a_wallet_never_set_up_are_empty(self):
        self.fake.cash("0.05")
        self.assertTrue(self.exit()[1]["empty"])
        self.vault.items.clear()
        self.a._CREDS.clear()
        self.assertEqual(self.exit()[1]["withdrawalSent"], 0)

    def test_without_a_key_the_teardown_answers_as_before(self):
        _, got = self.exit("--address", OWNER, "--all", "--json")
        self.assertEqual(set(got), {"venue", "mode", "moved", "pending", "kept"})


if __name__ == "__main__":
    unittest.main()
