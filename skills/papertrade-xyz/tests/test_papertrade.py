"""`scripts/papertrade.py` against a fake Papertrade and a fake Butler: no network."""
import contextlib
import io
import json
import math
import os
import shlex
import sys
import time
import unittest
from unittest import mock

import fakes
from fakes import OWNER, OWNER_KEY, pt, s
import deposit as dep  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stderr(io.StringIO()):
        code = pt.cli(list(argv), write=lambda line: out.write(line))
    return code, json.loads(out.getvalue())


def approve(prepared, key=OWNER_KEY):
    with open(prepared["typedDataFile"]) as f:
        return fakes.sign_typed(json.load(f), key)


class Base(unittest.TestCase):
    def setUp(self):
        self.env = fakes.Env()
        self.net, self.butler = self.env.net, self.env.butler

    def tearDown(self):
        self.env.close()


class Signing(unittest.TestCase):
    def test_known_vectors(self):
        self.assertEqual(s.keccak(b"").hex(), "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470")
        self.assertEqual(s.address_of("00" * 31 + "01"), "0x7e5f4552091a69125d5dfcb7b8c2659029395bdf")
        self.assertEqual(s.checksum("0x7e5f4552091a69125d5dfcb7b8c2659029395bdf"),
                         "0x7E5F4552091A69125d5DfCb7b8C2659029395Bdf")

    def test_papertrade_domain_matches_the_chain(self):
        # The session-key manager's DOMAIN_SEPARATOR() read live on 2026-12-04.
        sep = s.domain_separator(pt._domain(pt.DOMAIN_NAME, pt.PINNED["exchange"])).hex()
        self.assertEqual(len(sep), 64)
        self.assertEqual(sep, s.domain_separator({"name": "String", "version": "1", "chainId": 999,
                                                  "verifyingContract": pt.PINNED["exchange"]}).hex())

    def test_sign_and_recover(self):
        digest = s.keccak(b"papertrade")
        sig = s.sign_vrs(digest, OWNER_KEY)
        self.assertEqual(s.recover(digest, sig["r"] + sig["s"][2:] + "%02x" % int(sig["v"])), OWNER)
        self.assertLessEqual(int(sig["s"], 16), s._N // 2)


class Envelope(Base):
    def test_ok_first_and_refusal_on_stdout(self):
        code, out = run("markets")
        self.assertEqual(code, 0)
        self.assertIs(out["ok"], True)
        self.assertEqual([m["symbol"] for m in out["markets"]], ["BTC", "ETH"])
        self.assertEqual(out["markets"][0]["markPrice"], 100000.0)
        code, out = run("quote", "--market", "DOGE", "--side", "long", "--margin", "20", "--leverage", "100")
        self.assertEqual(code, 1)
        self.assertIs(out["ok"], False)
        self.assertIn("not a Papertrade market", out["error"]["message"])


class Account(Base):
    def test_reads_and_session_key_state(self):
        code, out = run("account")
        self.assertEqual(code, 0)
        self.assertEqual(out["owner"], OWNER)
        self.assertEqual(out["availableUsd"], 100.0)
        self.assertEqual(out["sessionKey"]["action"], "setup")
        fakes.register(self.env)
        pt._SESSIONS.clear()
        self.assertEqual(run("account")[1]["sessionKey"]["action"], "ready")

    def test_unfunded_account_asks_for_a_deposit_first(self):
        self.env.close()
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=0, funded=False))
        self.assertEqual(run("account")[1]["sessionKey"]["action"], "fund-first")
        code, out = run("setup", "--key", "t:setup")
        self.assertEqual(code, 1)
        self.assertIn("first deposit", out["error"]["message"])

    def test_a_key_the_vault_lifted_keeps_working_with_no_new_card(self):
        key = s.new_key()
        address = s.address_of(key)
        self.env.vault[OWNER] = {"address": address, "createdAt": 1}
        self.env.keys[OWNER] = {address: key}
        self.net.expiry[(OWNER, address)] = int(time.time()) + 5 * 86400
        self.assertEqual(run("status")[1]["action"], "ready")
        self.assertEqual(run("status")[1]["key"], address)
        self.assertTrue(run("setup", "--key", "t:setup")[1]["alreadySetUp"])
        _, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                          "--key", "t:open")
        code, out = run("confirm", "--key", "t:open", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertEqual(len(self.net.positions), 1)
        self.assertFalse([c for c in self.env.vault_calls if c[0] in ("keygen", "dropkey")])
        self.assertEqual(self.env.vault[OWNER]["address"], address)

    def test_a_session_whose_key_is_gone_makes_one_new_key_and_drops_leftovers(self):
        left = s.new_key()
        self.env.vault[OWNER] = {"address": "0x" + "22" * 20, "createdAt": 1}
        self.env.keys[OWNER] = {s.address_of(left): left}
        self.assertEqual(run("status")[1]["action"], "setup")
        code, prepared = run("setup", "--key", "t:setup")
        self.assertEqual(code, 0, prepared)
        made = self.env.vault[OWNER]["address"]
        self.assertEqual(list(self.env.keys[OWNER]), [made])
        self.assertEqual([c[0] for c in self.env.vault_calls].count("keygen"), 1)
        self.assertNotIn("key", self.env.vault[OWNER])


class Setup(Base):
    def test_registers_a_new_key_then_reuses_it(self):
        code, prepared = run("setup", "--key", "t:setup")
        self.assertEqual(code, 0)
        self.assertTrue(prepared["needsApproval"])
        self.assertIn("bevo-wallet sign-typed-data", prepared["card"])
        self.assertEqual(prepared["chainId"], 999)
        made = self.env.vault[OWNER]["address"]
        code, out = run("confirm", "--key", "t:setup", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertTrue(out["registered"])
        self.assertEqual(self.net.posted[-1]["action"], "registerSessionKey")
        self.assertEqual(self.net.posted[-1]["signed"]["key"], made)
        code, again = run("setup", "--key", "t:setup2")
        self.assertTrue(again["alreadySetUp"])
        self.assertEqual(self.env.vault[OWNER]["address"], made)

    def test_a_signature_from_another_wallet_sends_nothing(self):
        _, prepared = run("setup", "--key", "t:setup")
        code, out = run("confirm", "--key", "t:setup", "--signature", approve(prepared, "e1" * 32))
        self.assertEqual(code, 1)
        self.assertIn("not this wallet", out["error"]["message"])
        self.assertEqual(self.net.posted, [])


class OpenClose(Base):
    def setUp(self):
        super().setUp()
        fakes.register(self.env)

    def test_quote_says_the_bad_case(self):
        code, q = run("quote", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100")
        self.assertEqual(code, 0)
        self.assertEqual(q["positionUsd"], 2000)
        self.assertEqual(q["badCase"], "a 1% move against you and the whole $20.00 is gone")
        self.assertEqual(q["wipedOutNearPrice"], 99000.0)

    def test_quote_refuses_under_minimums_and_over_balance(self):
        self.assertIn("at least $500", run("quote", "--market", "BTC", "--side", "long", "--margin", "10",
                                            "--leverage", "10")[1]["error"]["message"])
        self.assertIn("only $100.0", run("quote", "--market", "BTC", "--side", "long", "--margin", "150",
                                          "--leverage", "10")[1]["error"]["message"])

    def test_open_is_a_card_then_lands(self):
        code, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                             "--key", "t:open")
        self.assertEqual(code, 0, prepared)
        self.assertEqual(prepared["chainId"], 8453)
        with open(prepared["typedDataFile"]) as f:
            typed = json.load(f)
        self.assertEqual(typed["domain"]["name"], "papertrade.xyz")
        self.assertTrue(typed["domain"]["verifyingContract"].lower().startswith("0x" + "0" * 32))
        self.assertEqual(typed["message"]["summary"], "Open BTC long · $20.00 margin at 100x")
        self.assertEqual(self.net.posted, [])
        code, out = run("confirm", "--key", "t:open", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertTrue(out["landed"])
        self.assertEqual(out["position"]["market"], "BTC")
        self.assertEqual(self.net.posted[-1]["action"], "openPosition")
        self.assertEqual(self.net.posted[-1]["signed"]["size"], str(20 * fakes.WAD))
        self.assertEqual(self.env.syncs, [OWNER])

    def test_a_trade_offers_to_stake_once_the_minimum_is_held(self):
        self.net.paper["balance"] = 1500 * fakes.WAD
        _, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                          "--key", "t:open1")
        out = run("confirm", "--key", "t:open1", "--signature", approve(prepared))[1]
        self.assertEqual(out["stakeable"]["paper"], 1500.0)
        self.assertIn("Want me to stake it?", out["stakeable"]["ask"])
        pid = next(iter(self.net.positions))
        _, prepared = run("close", "--ids", str(pid), "--key", "t:close1")
        out = run("confirm", "--key", "t:close1", "--signature", approve(prepared))[1]
        self.assertNotIn("stakeable", out)  # asked already today
        self.net.paper["balance"] = 2600 * fakes.WAD
        _, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                          "--key", "t:open2")
        out = run("confirm", "--key", "t:open2", "--signature", approve(prepared))[1]
        self.assertEqual(out["stakeable"]["paper"], 2600.0)  # another minimum's worth since

    def test_no_offer_under_the_minimum(self):
        self.net.paper["balance"] = 900 * fakes.WAD
        _, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                          "--key", "t:open1")
        out = run("confirm", "--key", "t:open1", "--signature", approve(prepared))[1]
        self.assertNotIn("stakeable", out)

    def test_confirm_again_never_signs_a_second_open(self):
        _, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                          "--key", "t:open")
        real = self.net.intents
        calls = []

        def drop(body):
            calls.append(body)
            raise pt.Refused("cannot reach exchange.papertrade.xyz (timed out); nothing is known")
        self.net.intents = drop
        code, out = run("confirm", "--key", "t:open", "--signature", approve(prepared))
        self.assertEqual(code, 1)
        self.assertIn("run the same `confirm` again", out["error"]["message"])
        self.net.intents = real
        code, out = run("confirm", "--key", "t:open", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.net.posted[-1]["signed"]["nonce"], calls[0]["signed"]["nonce"])
        self.assertEqual(len(self.net.positions), 1)
        code, again = run("confirm", "--key", "t:open", "--signature", approve(prepared))
        self.assertTrue(again["replayed"])
        self.assertEqual(len(self.net.positions), 1)

    def test_a_used_key_is_refused(self):
        run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100", "--key", "t:open")
        code, out = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                        "--key", "t:open")
        self.assertEqual(code, 1)
        self.assertIn("already used", out["error"]["message"])

    def test_open_pair_sends_both_legs_together_on_one_card(self):
        self.net.balance = 100 * fakes.WAD
        code, prepared = run("open-pair", "--market", "BTC", "--margin", "10", "--leverage", "50", "--first", "short",
                             "--key", "t:pair")
        self.assertEqual(code, 0, prepared)
        with open(prepared["typedDataFile"]) as f:
            self.assertEqual(json.load(f)["message"]["summary"], "Open BTC long + short · $10.00 each at 50x")
        self.assertEqual(self.net.posted, [])
        code, out = run("confirm", "--key", "t:pair", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertTrue(out["landed"])
        self.assertEqual([b["signed"]["isLong"] for b in self.net.posted], [False, True])
        self.assertEqual(sorted(p[5] for p in self.net.positions.values()), [False, True])
        self.assertEqual(len(out["legs"]), 2)

    def test_open_pair_second_leg_refused_keeps_the_first(self):
        self.net.balance = 100 * fakes.WAD
        _, prepared = run("open-pair", "--market", "BTC", "--margin", "10", "--leverage", "50", "--key", "t:pair")
        real = self.net.intents

        def second_full(body):
            if body["signed"]["isLong"] is False:
                return 409, json.dumps({"code": "admission_rejected", "reason": "openInterest"})
            return real(body)
        self.net.intents = second_full
        code, out = run("confirm", "--key", "t:pair", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertEqual(out["refused"]["side"], "short")
        self.assertIn("openInterest", out["refused"]["why"])
        self.assertEqual(len(self.net.positions), 1)

    def test_open_pair_needs_both_margins(self):
        self.net.balance = 15 * fakes.WAD
        code, out = run("open-pair", "--market", "BTC", "--margin", "10", "--leverage", "50", "--key", "t:pair")
        self.assertEqual(code, 1)
        self.assertIn("two legs need $20", out["error"]["message"])

    def test_close_by_market(self):
        _, prepared = run("open", "--market", "BTC", "--side", "short", "--margin", "20", "--leverage", "100",
                          "--key", "t:open")
        run("confirm", "--key", "t:open", "--signature", approve(prepared))
        pid = next(iter(self.net.positions))
        code, prepared = run("close", "--market", "BTC", "--key", "t:close")
        self.assertEqual(code, 0, prepared)
        with open(prepared["typedDataFile"]) as f:
            self.assertEqual(json.load(f)["message"]["summary"], f"Close BTC short #{pid}")
        code, out = run("confirm", "--key", "t:close", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertTrue(out["landed"])
        self.assertEqual(self.net.positions, {})

    def test_close_of_a_position_not_held_is_refused(self):
        code, out = run("close", "--ids", "999", "--key", "t:close")
        self.assertEqual(code, 1)
        self.assertIn("#999", out["error"]["message"])

    def test_card_in_korean(self):
        self.butler.locale = "ko-KR"
        _, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                          "--key", "t:open")
        with open(prepared["typedDataFile"]) as f:
            self.assertEqual(json.load(f)["message"]["summary"], "BTC 롱 진입 · 증거금 $20.00 · 100배")
        code, out = run("confirm", "--key", "t:open", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)

    def test_a_card_whose_fields_were_changed_does_nothing(self):
        _, prepared = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                          "--key", "t:open")
        path = pt._pending_file("t:open")
        with open(path) as f:
            pending = json.load(f)
        pending["details"] = pending["details"].replace('"margin":20.0', '"margin":90.0')
        with open(path, "w") as f:
            json.dump(pending, f)
        code, out = run("confirm", "--key", "t:open", "--signature", approve(prepared))
        self.assertEqual(code, 1)
        self.assertEqual(self.net.positions, {})

    def test_without_a_key_open_asks_for_setup(self):
        self.env.vault.clear()
        pt._SESSIONS.clear()
        code, out = run("open", "--market", "BTC", "--side", "long", "--margin", "20", "--leverage", "100",
                        "--key", "t:open")
        self.assertEqual(code, 1)
        self.assertIn("`setup`", out["error"]["message"])


class Withdraw(Base):
    def test_exactly_one_of_amount_and_all(self):
        self.assertIn("exactly one", run("withdraw", "--key", "t:w")[1]["error"]["message"])
        self.assertIn("exactly one", run("withdraw", "--amount", "10", "--all", "--key", "t:w")[1]["error"]["message"])

    def test_all_is_the_last_unit_less_the_activation_fee(self):
        self.env.close()
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=0, core=False))
        self.env.net.balance = 23_456_789_123_456_789_012  # 23.456789123... USDC at 18 decimals
        code, prepared = run("withdraw", "--all", "--key", "t:w")
        self.assertEqual(code, 0, prepared)
        self.assertEqual(prepared["amountUsd"], 22.456789)
        self.assertEqual(prepared["activationFeeUsd"], 1)
        code, out = run("confirm", "--key", "t:w", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.env.net.posted[-1]["withdrawal"], {"route": "hypercore"})
        self.assertEqual(self.env.net.posted[-1]["signed"]["amount"], "22456789")

    def test_under_the_minimum_says_the_note(self):
        self.env.close()
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=9.5))
        code, out = run("withdraw", "--all", "--key", "t:w")
        self.assertEqual(code, 1)
        self.assertIn("Nothing can be withdrawn yet", out["error"]["message"])


    def test_a_waiting_withdrawal_card_refuses_a_second_until_another(self):
        code, first = run("withdraw", "--amount", "20", "--key", "t:w1")
        self.assertEqual(code, 0, first)
        code, out = run("withdraw", "--amount", "15", "--key", "t:w2")
        self.assertEqual(code, 1)
        self.assertIn("t:w1", out["error"]["message"])
        self.assertIn("--another", out["error"]["message"])
        code, again = run("withdraw", "--amount", "15", "--key", "t:w2", "--another")
        self.assertEqual(code, 0, again)
        self.assertEqual(again["amountUsd"], 15.0)

    def test_a_withdrawal_not_yet_settled_refuses_a_second_until_another(self):
        _, prepared = run("withdraw", "--amount", "20", "--key", "t:w1")
        code, out = run("confirm", "--key", "t:w1", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        code, out = run("withdraw", "--amount", "10", "--key", "t:w2")
        self.assertEqual(code, 1)
        self.assertIn("withdrawal of 20 USDC", out["error"]["message"])
        self.net.flows[0]["withdrawalStatus"] = "settled"
        self.assertEqual(run("withdraw", "--amount", "10", "--key", "t:w3")[0], 0)

    def test_another_sends_past_an_unsettled_one(self):
        _, prepared = run("withdraw", "--amount", "20", "--key", "t:w1")
        run("confirm", "--key", "t:w1", "--signature", approve(prepared))
        code, out = run("withdraw", "--amount", "10", "--key", "t:w2", "--another")
        self.assertEqual(code, 0, out)


class Deposit(Base):
    def test_plan_and_card(self):
        code, plan = run("deposit-plan", "--amount", "3")
        self.assertEqual(code, 1)
        self.assertIn("uncredited", plan["error"]["message"])
        code, out = run("deposit", "--amount", "20", "--key", "t:dep")
        self.assertEqual(code, 0, out)
        self.assertEqual(out["card"].split()[:2], ["python3", pt.DEPOSIT_SCRIPT])
        self.assertIn(f"--recipient {fakes.PROXY}", out["card"])
        self.assertIn("--amount 20 ", out["card"])
        self.assertEqual(out["check"], "bevo-read request t:dep --route trade")
        self.assertEqual([c for c in self.butler.calls if c[:1] == ["acp"]], [])

    def _frontmatter_name(self):
        skill_md = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "SKILL.md")
        with open(skill_md, encoding="utf-8") as f:
            line = next(l for l in f if l.startswith("metadata:"))
        return json.loads(line[len("metadata:"):])["butler"]["portfolio"]["name"]

    def _deposit_argv(self, flag):
        env = {k: v for k, v in os.environ.items() if k != "BUTLER_TRADE_PURPOSE"}
        if flag is not None:
            env["BUTLER_TRADE_PURPOSE"] = flag
        plan = {"amountUsd": 20.0, "depositAddress": fakes.PROXY}
        old = os.environ.copy()
        os.environ.clear()
        os.environ.update(env)
        try:
            return pt._deposit_trade(plan, "t:dep")
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_purpose_flags_only_when_the_flag_is_one(self):
        argv = self._deposit_argv("1")
        self.assertEqual(argv[-4:], ["--purpose", "deposit", "--venue", self._frontmatter_name()])
        self.assertEqual(argv[-1], "Papertrade")

    def test_command_unchanged_without_the_flag(self):
        base = self._deposit_argv(None)
        self.assertEqual(self._deposit_argv("0"), base)
        self.assertNotIn("--purpose", base)
        self.assertNotIn("--venue", base)

    def test_card_carries_flags_only_for_deposits(self):
        old = os.environ.get("BUTLER_TRADE_PURPOSE")
        os.environ["BUTLER_TRADE_PURPOSE"] = "1"
        try:
            code, out = run("deposit", "--amount", "20", "--key", "t:dep2")
            self.assertEqual(code, 0, out)
            self.assertNotIn("acp trade", out["card"])
            code, w = run("withdraw", "--all", "--key", "t:w2")
            self.assertNotIn("acp trade", w["card"])
        finally:
            if old is None:
                os.environ.pop("BUTLER_TRADE_PURPOSE", None)
            else:
                os.environ["BUTLER_TRADE_PURPOSE"] = old
        self.assertEqual([c for c in self.butler.calls if "--purpose" in c and c[:2] == ["acp", "trade"]], [])


class Staking(Base):
    def test_notes_refuse_before_any_card(self):
        code, out = run("stake", "--all", "--key", "t:s")
        self.assertEqual(code, 1)
        self.assertIn("no PAPER to stake", out["error"]["message"])

    def test_stake_all(self):
        self.net.paper["balance"] = 5000 * fakes.WAD
        code, prepared = run("stake", "--all", "--key", "t:s")
        self.assertEqual(code, 0, prepared)
        code, out = run("confirm", "--key", "t:s", "--signature", approve(prepared))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.net.posted[-1]["action"], "paperStake")


class FarmQuote(Base):
    ARGS = ("farm-quote", "--market", "BTC", "--margin", "10", "--leverage", "50", "--move", "0.5", "--budget", "5")

    def test_paper_is_papertrades_rule_on_todays_supply(self):
        code, q = run(*self.ARGS)
        self.assertEqual(code, 0, q)
        basis = 0.005 * 500 * pt.FARM_MINT_SHARE
        expected = 9_608_039_445 * math.expm1(pt.FARM_MINT_C * basis)
        self.assertEqual(q["paperPerCycle"], round(expected))
        self.assertAlmostEqual(q["paperPerUsdLost"], 10.58, places=2)
        self.assertNotIn("unknown", q["summary"])
        self.assertIn("up to 5x", q["paperNote"])

    def test_farm_runs_on_the_main_wallet_when_it_signs_by_itself(self):
        q = run(*self.ARGS)[1]
        self.assertEqual(q["farmWallet"], "main")

    def test_otherwise_its_own_wallet_with_the_paper_warning(self):
        self.butler.auto = False
        q = run(*self.ARGS)[1]
        self.assertEqual(q["farmWallet"], "own")
        self.assertIn("stays in that wallet for good", q["farmWalletWhy"])


class Duty(Base):
    def setUp(self):
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=0, funded=False), in_duty=True,
                             butler=fakes.FakeButler(owner_key="c3" * 32, scope="duty"))
        self.net, self.butler = self.env.net, self.env.butler
        self.wallet = s.address_of("c3" * 32)

    def test_ready_deposits_once_then_registers_its_own_key(self):
        self.butler.base_usdc = 0
        code, got = run("ready", "--need", "20", "--key", "d:setup:0")
        self.assertEqual(got["status"], "waiting_funds")
        self.butler.base_usdc = 30
        code, got = run("ready", "--need", "20", "--key", "d:setup:0")
        self.assertEqual(got["status"], "depositing", got)
        trades = [c for c in self.butler.calls if c[:2] == ["acp", "trade"]]
        self.assertEqual(len(trades), 1)
        self.assertIn("--recipient", trades[0])
        self.assertIn(self.wallet[2:10], trades[0][trades[0].index("--idempotency-key") + 1])
        code, got = run("ready", "--need", "20", "--key", "d:setup:0")
        self.assertEqual(got["status"], "crediting")
        self.assertEqual(len([c for c in self.butler.calls if c[:2] == ["acp", "trade"]]), 1)
        self.net.balance = 28 * fakes.WAD
        self.net.flows.append({"kind": "Deposit", "amountRaw": str(28 * fakes.WAD),
                               "timestampMs": int(time.time() * 1000), "txHash": "0xdep1"})
        code, got = run("ready", "--need", "20", "--key", "d:setup:0")
        self.assertEqual(got["status"], "ready", got)
        self.assertEqual(got["walletScope"], "duty")
        self.assertTrue(any(b["action"] == "registerSessionKey" for b in self.net.posted))
        self.assertIn(self.wallet, self.env.syncs)

    def test_open_in_a_duty_signs_by_itself(self):
        self.net.balance = 50 * fakes.WAD
        self.net.flows.append({"kind": "Deposit", "amountRaw": str(50 * fakes.WAD), "timestampMs": 1, "txHash": "0x1"})
        fakes.register(self.env, self.wallet)
        code, out = run("open", "--market", "ETH", "--side", "short", "--margin", "10", "--leverage", "60",
                        "--key", "d:open:0")
        self.assertEqual(code, 0, out)
        self.assertTrue(out["done"])
        self.assertTrue(out["landed"])

    def test_owner_flag_must_be_the_duty_wallet(self):
        code, out = run("account", "--owner", OWNER)
        self.assertEqual(code, 1)
        self.assertIn("its own wallet", out["error"]["message"])


class Flows(Base):
    def test_a_credited_deposit_syncs_once(self):
        run("account")
        self.assertEqual(self.env.syncs, [])
        run("deposit", "--amount", "20", "--key", "t:dep")
        run("account")
        self.assertEqual(self.env.syncs, [])
        self.net.flows.insert(0, {"kind": "Deposit", "amountRaw": str(19 * fakes.WAD),
                                  "timestampMs": int(time.time() * 1000), "txHash": "0xdep2"})
        run("account")
        run("account")
        self.assertEqual(self.env.syncs, [OWNER])


class Config(Base):
    def test_pinned_contracts_checked_on_chain(self):
        cfg = pt.config(refresh=True)
        self.assertEqual(cfg["exchange"], pt.PINNED["exchange"])
        self.assertEqual(cfg["paperStaking"], pt.PINNED["paperStaking"])
        self.assertIsNone(cfg["paperProblem"])

    def test_a_1x_config_cache_is_never_read(self):
        # 1.x wrote config.json with PAPER staking missing, and a 1.x duty may still rewrite it.
        import time as _t
        with open(os.path.join(pt.HOME, "config.json"), "w") as f:
            json.dump({"exchange": pt.PINNED["exchange"], "sessionKeyManager": fakes.MANAGER, "chainId": 999,
                       "paperStaking": None, "paperProblem": "could not find PAPER staking's address",
                       "verifiedAt": int(_t.time())}, f)
        self.assertEqual(pt.config()["paperStaking"], pt.PINNED["paperStaking"])
        self.assertEqual(os.path.basename(self.env.saved["CONFIG_FILE"]), "config-v2.json")

    def test_scrape_reads_past_the_nested_block(self):
        js = ("x={contracts:{exchange:`0x6cd5661646289fb6e65ea5c032310fded797d0a2`,exchangeNext:{implementation:"
              "`0x0a44049dbbb6b4762a6ba37aa0f7548c0b4a3723`,aliases:[{implementation:`0x476bf18161bc5d5ef6b64fa58d2563883eb3fc50`}]},"
              "paper:`0xe40f17915daa230324030003a197cdaef2261c0e`,paperStaking:`0xaad6c7b0cc3014fc80ffedae0ed7ce5967b0f016`}}")
        real = pt._http

        def web(url, body=None, headers=None, timeout=None):
            if url.endswith("/trade"):
                return 200, '<script src="/assets/deployment-abc.js"></script>'
            if url.endswith("/assets/deployment-abc.js"):
                return 200, js
            return real(url, body, headers, timeout)
        pt._http = web
        found = pt._scrape()
        self.assertEqual(found["paperStaking"], pt.PINNED["paperStaking"])
        self.assertEqual(found["paperToken"], pt.PINNED["paperToken"])


WATCH_NEXT = "Call follow_up with pid 4242 and do what it says."
ENABLED = "starting\n" + json.dumps({"ok": True, "enabled": True, "activityId": "act-1", "ref": "r", "state": "active",
                                     "stages": [], "watch": {"pid": 4242, "log": "/tmp/l", "next": WATCH_NEXT}}) + "\n"
FILED = json.dumps({"status": "manual_signing_required", "approvalId": 77}) + "\n"


class LiveActivity(Base):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.env.tmp.name, "bin")
        os.makedirs(self.bin)
        self.activity_argv = os.path.join(self.env.tmp.name, "activity-argv.json")
        self.acp_argv = os.path.join(self.env.tmp.name, "acp-argv.json")
        env = mock.patch.dict(os.environ, {"PATH": f"{self.bin}:{os.environ.get('PATH', '')}"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("BEVO_ACTIVITY_CARD", "BEVO_ACTIVITY_LAST", "BUTLER_TRADE_PURPOSE"):
            os.environ.pop(name, None)
        start_s = pt.ACTIVITY_START_S
        self.addCleanup(setattr, pt, "ACTIVITY_START_S", start_s)
        self.since = int(time.time()) - 60
        self.acp()

    def fake_bin(self, name, record, body, code, sleep=0):
        path = os.path.join(self.bin, name)
        with open(path, "w") as f:
            f.write(f"#!{sys.executable}\nimport json, sys, time\n"
                    f"open({record!r}, 'w').write(json.dumps(sys.argv[1:]))\n"
                    f"time.sleep({sleep})\nsys.stdout.write({body!r})\nsys.exit({code})\n")
        os.chmod(path, 0o755)

    def acp(self, body=FILED, code=0):
        self.fake_bin("acp", self.acp_argv, body, code)

    def helper(self, body=ENABLED, code=0, sleep=0):
        self.fake_bin("bevo-activity", self.activity_argv, body, code, sleep)

    def recorded(self, path):
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return json.load(f)

    def card_args(self, key="t:dep", amount="20"):
        code, out = run("deposit", "--amount", amount, "--key", key)
        self.assertEqual(code, 0, out)
        argv = shlex.split(out["card"])
        self.assertEqual(argv[:2], ["python3", pt.DEPOSIT_SCRIPT])
        return argv[2:]

    def send(self, args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = dep.main(args)
        return code, out.getvalue()

    def check(self, card, last=False, before="0", amount="20"):
        env = {"BEVO_ACTIVITY_CARD": card if isinstance(card, str) else json.dumps(card)}
        if last:
            env["BEVO_ACTIVITY_LAST"] = "1"
        self.net.calls.clear()
        self.butler.calls.clear()
        self.env.vault_calls.clear()
        with mock.patch.dict(os.environ, env):
            code, out = run("deposit-check", "--owner", OWNER, "--amount", amount, "--since", str(self.since),
                            "--to", fakes.PROXY, "--before", before)
        return code, {k: v for k, v in out.items() if k != "ok"}

    def reads(self):
        return [(url[len(pt.API):].split("?")[0] if url.startswith(pt.API) else body["type"])
                for url, body in self.net.calls]

    def stage(self, index, state):
        return {"stage": {"index": index, "state": state}}

    def deposit_row(self, usd, at):
        return {"kind": "Deposit", "amountRaw": str(int(usd * fakes.WAD)), "timestampMs": int(at * 1000),
                "txHash": "0xdep%d" % int(usd * 100)}

    def rate_limited(self, hit):
        real = pt._http

        def http(url, body=None, headers=None, timeout=None):
            if hit(url, body):
                self.net.calls.append((url, body))
                return 429, "rate limited"
            return real(url, body, headers, timeout)
        pt._http = http

    def test_s1_a_filed_deposit_starts_one_card_after_acps_own_output(self):
        self.helper()
        code, text = self.send(self.card_args())
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertEqual(lines[0], FILED.strip())
        self.assertEqual(json.loads(lines[-1]), {"liveActivity": {"activityId": "act-1"},
                                                 "next": pt.DEPOSIT_WATCHING + " " + WATCH_NEXT})
        trade = self.recorded(self.acp_argv)
        self.assertEqual(trade[:1], ["trade"])
        self.assertEqual(trade[trade.index("--chain-out") + 1], "1337")
        self.assertEqual(trade[trade.index("--recipient") + 1], fakes.PROXY)
        self.assertEqual(trade[trade.index("--idempotency-key") + 1], "t:dep")
        self.assertEqual(trade[trade.index("--amount-in") + 1], "20")
        argv = self.recorded(self.activity_argv)
        cut = argv.index("--")
        head, check = argv[:cut], argv[cut + 1:]
        self.assertEqual(head[0], "start")
        self.assertIn("--watch", head)
        for flag, value in (("--ref", "pt:t:dep"), ("--approval-key", "t:dep"), ("--route", "trade"),
                            ("--card-stage", "0"), ("--every", "20"), ("--deadline-min", "120"),
                            ("--sync-venue", "papertrade-xyz"), ("--sync-wallet", pt.s.checksum(OWNER))):
            self.assertEqual(head[head.index(flag) + 1], value, flag)
        spec = json.loads(head[head.index("--spec") + 1])
        self.assertEqual(spec["title"], {"key": "deposit", "venue": "Papertrade"})
        self.assertEqual(spec["stages"], [{"key": "bridge", "chain": "Hyperliquid"},
                                          {"key": "deposit", "venue": "Papertrade"}])
        self.assertEqual(spec["amount"], {"amount": "20", "symbol": "USDC"})
        self.assertEqual(spec["expectMinutes"], 10)
        self.assertEqual(check[:3], [sys.executable, os.path.abspath(pt.__file__), "deposit-check"])
        self.assertEqual(check[check.index("--owner") + 1], OWNER)
        self.assertEqual(check[check.index("--to") + 1], fakes.PROXY)
        self.assertEqual(check[check.index("--before") + 1], "0")
        self.assertLessEqual(abs(int(check[check.index("--since") + 1]) - time.time()), 5)
        printed = []
        with mock.patch.dict(os.environ, {"BEVO_ACTIVITY_CARD": json.dumps({"approvalStatus": "confirmed"})}), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(pt.cli(check[2:], write=printed.append), 0)
        self.assertEqual(json.loads(printed[-1])["updates"], [self.stage(0, "done"), self.stage(1, "waiting")])

    def test_s2_nothing_starts_before_the_money_is_sent(self):
        self.helper()
        args = self.card_args()
        self.assertIsNone(self.recorded(self.activity_argv))
        self.assertIsNone(self.recorded(self.acp_argv))
        self.acp(body="refused\n", code=1)
        code, text = self.send(args)
        self.assertEqual((code, text), (1, "refused\n"))
        self.assertIsNone(self.recorded(self.activity_argv))
        os.remove(self.acp_argv)
        bad = list(args)
        bad[bad.index("--recipient") + 1] = "0x" + "12" * 20
        code, text = self.send(bad)
        self.assertEqual((code, text), (1, ""))
        self.assertIsNone(self.recorded(self.acp_argv))
        self.assertIsNone(self.recorded(self.activity_argv))

    def test_s3_a_missing_or_failing_helper_changes_nothing(self):
        args = self.card_args()
        self.assertEqual(self.send(args), (0, FILED))
        off = json.dumps({"ok": True, "enabled": False, "activityId": None}) + "\n"
        duty = json.dumps({"ok": True, "enabled": False, "activityId": None, "duty": True, "next": "poll"}) + "\n"
        no_watch = json.dumps({"ok": True, "enabled": True, "activityId": "act-1"}) + "\n"
        for body, code, sleep in ((ENABLED, 1, 0), ("not json", 0, 0), (off, 0, 0), (duty, 0, 0),
                                  (no_watch, 0, 0), (ENABLED, 0, 2)):
            with self.subTest(body=body, code=code, sleep=sleep):
                pt.ACTIVITY_START_S = 0.5 if sleep else 5
                self.helper(body, code, sleep)
                self.assertEqual(self.send(args), (0, FILED))
                self.assertIsNotNone(self.recorded(self.activity_argv))

    def test_s4_a_duty_never_starts_a_card(self):
        self.helper()
        pt.IN_DUTY = True
        args = self.card_args()
        self.assertEqual(self.send(args), (0, FILED))
        self.assertIsNotNone(self.recorded(self.acp_argv))
        self.assertIsNone(self.recorded(self.activity_argv))

    def test_c1_a_card_not_moving_reads_nothing(self):
        for card in ({}, "not json", "[1]", {"state": "manual", "approvalStatus": "pending"}, {"state": "manual"}):
            with self.subTest(card=card):
                self.assertEqual(self.check(card), (0, {"updates": [], "final": False}))
                self.assertEqual(self.net.calls, [])

    def test_c2_a_card_that_ended_reads_nothing_and_finishes(self):
        for status in ("rejected", "expired", "superseded"):
            with self.subTest(status=status):
                self.assertEqual(self.check({"state": "manual", "approvalStatus": status}),
                                 (0, {"updates": [], "final": True}))
                self.assertEqual(self.net.calls, [])

    def test_c3_a_signed_card_with_no_credit_sends_nothing_and_skips_hyperliquid(self):
        self.assertEqual(self.check({"state": "manual", "approvalStatus": "signed"}),
                         (0, {"updates": [], "final": False}))
        self.assertEqual(self.reads(), [f"/query/accounts/{OWNER}/cashflows"])

    def test_c4_a_bridged_card_waits_on_papertrade_whether_or_not_the_usdc_arrived(self):
        for pending in (0.0, 19.2):
            for card in ({"state": "manual", "approvalStatus": "confirmed"}, {"state": "executed"}):
                with self.subTest(pending=pending, card=card):
                    self.net.pending_deposit = pending
                    self.assertEqual(self.check(card), (0, {"updates": [self.stage(0, "done"),
                                                                        self.stage(1, "waiting")],
                                                            "final": False}))
                    self.assertEqual(self.reads(), [f"/query/accounts/{OWNER}/cashflows",
                                                    "spotClearinghouseState", "clearinghouseState"])

    def test_c5_a_credit_after_filing_finishes_with_what_arrived(self):
        now = time.time()
        self.net.flows[:0] = [self.deposit_row(19.25, now), self.deposit_row(18.5, now - 20),
                              self.deposit_row(0.5, now - 10), self.deposit_row(40, self.since - 3600)]
        for card in ({"approvalStatus": "confirmed"}, {"approvalStatus": "signed"}, {"approvalStatus": "failed"},
                     {"state": "executed"}):
            with self.subTest(card=card):
                self.assertEqual(self.check(card), (0, {"updates": [self.stage(0, "done"),
                                                                    {**self.stage(1, "done"),
                                                                     "received": {"amount": "18.5", "symbol": "USDC"}}],
                                                        "final": True}))
                self.assertEqual(self.reads(), [f"/query/accounts/{OWNER}/cashflows"])

    def test_c6_old_or_small_credits_are_not_this_deposit(self):
        self.net.flows[:0] = [self.deposit_row(40, self.since - 3600), self.deposit_row(3, time.time())]
        self.assertEqual(self.check({"approvalStatus": "confirmed"})[1]["updates"],
                         [self.stage(0, "done"), self.stage(1, "waiting")])

    def test_c7_a_failed_card_with_no_credit_fails_the_bridge_in_transit(self):
        self.assertEqual(self.check({"state": "manual", "approvalStatus": "failed"}),
                         (0, {"updates": [{**self.stage(0, "failed"),
                                           "failure": {"moneyAt": "inTransit", "moneyAtLabel": "Bridge to Hyperliquid",
                                                       "amount": {"amount": "20", "symbol": "USDC"},
                                                       "reasonCode": "bridgeFailed"}}],
                              "final": True}))
        self.assertEqual(self.reads(), [f"/query/accounts/{OWNER}/cashflows"])

    def test_c8_usdc_arrived_under_the_sweep_minimum_is_parked(self):
        self.net.pending_deposit = 8.5
        code, got = self.check({"approvalStatus": "confirmed"})
        self.assertEqual(code, 0)
        self.assertTrue(got["final"])
        self.assertEqual(got["updates"][0], self.stage(0, "done"))
        failed = got["updates"][1]
        self.assertEqual(failed["stage"], {"index": 1, "state": "failed"})
        self.assertEqual({k: v for k, v in failed["failure"].items() if k != "reason"},
                         {"moneyAt": "parked", "moneyAtLabel": "Papertrade deposit address",
                          "amount": {"amount": "8.5", "symbol": "USDC"}, "reasonCode": "belowMinimum"})
        self.assertIn("10 USDC", failed["failure"]["reason"])
        self.net.pending_deposit = 3
        self.assertEqual(self.check({"approvalStatus": "confirmed"}, before="3")[1]["updates"],
                         [self.stage(0, "done"), self.stage(1, "waiting")])

    def test_c9_an_unreadable_tick_exits_1_and_never_says_failed(self):
        for name, hit in (("papertrade", lambda url, body: "/cashflows" in url),
                          ("hyperliquid", lambda url, body: url == pt.HL_INFO and body["type"] == "clearinghouseState")):
            with self.subTest(name=name):
                self.rate_limited(hit)
                self.addCleanup(setattr, pt, "_http", self.net.http)
                code, got = self.check({"approvalStatus": "confirmed"})
                self.assertEqual(code, 1)
                self.assertNotIn("updates", got)
                self.assertNotIn("failed", json.dumps(got))
                self.assertEqual(self.check({"approvalStatus": "confirmed"}, last=True),
                                 (0, {"updates": [self.stage(0, "done"), self.stage(1, "waiting")], "final": False}))
                if name == "papertrade":
                    self.assertEqual(self.check({"approvalStatus": "signed"}, last=True),
                                     (0, {"updates": [], "final": False}))
                pt._http = self.net.http

    def test_c10_the_check_writes_signs_and_files_nothing(self):
        def files():
            out = {}
            for root, _, names in os.walk(self.env.tmp.name):
                for name in names:
                    path = os.path.join(root, name)
                    with open(path, "rb") as f:
                        out[path] = f.read()
            return out
        self.net.flows.insert(0, self.deposit_row(19, time.time()))
        before = files()
        for card in ({"approvalStatus": "confirmed"}, {"approvalStatus": "failed"}, {"approvalStatus": "signed"}):
            self.check(card)
            self.assertEqual(self.butler.calls, [])
            self.assertEqual(self.env.vault_calls, [])
        self.net.flows.pop(0)
        self.net.pending_deposit = 8
        self.check({"approvalStatus": "confirmed"})
        self.assertEqual(files(), before)
        self.assertEqual(self.env.syncs, [])
        self.assertEqual(self.net.posted, [])


if __name__ == "__main__":
    unittest.main()
