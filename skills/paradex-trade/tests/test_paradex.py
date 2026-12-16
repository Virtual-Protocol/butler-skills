"""`scripts/paradex.py`: setup, trades, cancels, deposits and withdrawals, offline. Every trade is two
runs of one command, the order signed by the trading key only after the owner's card verifies."""
import contextlib
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from world import (ACCOUNT, CALL, LS_EVM, OTHER_KEY, OWNER, PUT, TRADE_PUB, Harness, World, long_put, rows_of)
from world import server_hash as world_hash
import funding
import rail
import stark

OPEN = ["open", "--instrument", PUT, "--size", "0.3", "--min-premium", "12", "--max-collateral", "405",
        "--idempotency-key", "px:eth:1:open"]
BUY = ["buy", "--instrument", CALL, "--size", "0.2", "--max-cost", "11", "--idempotency-key", "px:eth:2:buy"]


class Setup(Harness):
    def test_an_onboarded_wallet_signs_two_cards_once_then_the_key_is_registered_and_kept(self):
        world = World()
        code, out, err = self.run_cli(world, "setup")
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "signature")
        messages = [world.flag(a, "--message") for a in world.filed_kind("sign-message")]
        self.assertEqual(len(messages), 2)
        self.assertIn("\nParadex Auth\n", messages[0])
        self.assertRegex(messages[1], r"\nParadex Subkey Registration: 0x[0-9a-f]+\n")
        for m in messages:
            self.assertTrue(m.startswith("app.paradex.trade wants you to sign in with your Ethereum account:\n%s\n"
                                         % OWNER))
            self.assertIn("\nURI: https://app.paradex.trade\n", m)
            self.assertIn("\nExpiration Time: ", m)
        self.assertEqual(world.subkeys, {})
        # Run again before they sign: the same cards, none filed anew.
        self.run_cli(world, "setup")
        self.assertEqual(len(world.filed), 2)
        world.sign_all()
        code, out, err = self.run_cli(world, "setup")
        self.assertEqual(code, 0, err)
        self.assertTrue(out["ready"])
        [(pub, body)] = world.subkeys.items()
        self.assertEqual(body["name"], "butler-skill")
        self.assertEqual(body["evm_signature"][:2], "0x")
        self.assertIn(pub.lower(), body["siwe_message"])
        stored = self.vault.items[OWNER.lower()]
        self.assertEqual((stored["publicKey"], stored["account"]), (pub, ACCOUNT))
        self.assertNotIn("pending", stored)
        self.assertEqual(stark.hex_felt(stark.public_key(int(stored["key"], 16))), pub)
        self.assertNotIn(stored["key"], json.dumps(out))

    def test_a_wallet_with_no_account_is_onboarded_first_with_its_own_public_key(self):
        world = World(exists=False)
        self.run_cli(world, "setup")
        self.assertEqual(len(world.filed_kind("sign-message")), 3)
        self.assertIn("\nParadex Onboarding\n", world.flag(world.filed[0], "--message"))
        self.assertNotIn("Expiration Time", world.flag(world.filed[0], "--message"))
        world.sign_all()
        code, out, err = self.run_cli(world, "setup")
        self.assertEqual(code, 0, err)
        [(_, body, _)] = world.calls("POST", "/v2/onboarding")
        public = bytes.fromhex(body["public_key"][4:])
        self.assertEqual(rail.checksummed("0x" + rail.keccak256(public)[-20:].hex()), OWNER)

    def test_a_card_signed_by_another_wallet_or_turned_down_registers_nothing(self):
        world = World()
        self.run_cli(world, "setup")
        for argv in world.filed_kind("sign-message"):
            world.sign(argv, key=OTHER_KEY)
        code, _, err = self.run_cli(world, "setup")
        self.assertEqual(code, 2)
        self.assertIn("not signed by your wallet", err)
        self.assertEqual(world.subkeys, {})
        self.assertNotIn("pending", self.vault.items[OWNER.lower()])

        world = World()
        self.run_cli(world, "setup")
        world.cards[world.flag(world.filed[0], "--idempotency-key")] = {"approvalStatus": "rejected"}
        code, _, err = self.run_cli(world, "setup")
        self.assertEqual(code, 2)
        self.assertEqual(world.subkeys, {})

    def test_a_key_paradex_no_longer_accepts_is_replaced_by_a_new_registration(self):
        world = World()
        self.keyed(world)
        world.subkeys.clear()
        code, out, err = self.run_cli(world, "setup")
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "signature")


class TwoRuns(Harness):
    def setUp(self):
        super().setUp()
        self.world = World()
        self.keyed(self.world)

    def test_the_first_run_files_the_approval_and_places_nothing(self):
        world = self.world
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "approval")
        card = world.card()
        typed = json.loads(world.flag(card, "--data"))
        self.assertEqual(typed["domain"], {"name": "paradex.trade", "version": "1", "chainId": 8453,
                                           "verifyingContract": "0x" + "0" * 32 + "70646578"})
        self.assertEqual(typed["primaryType"], "VenueAction")
        self.assertNotRegex(typed["message"]["summary"].lower(), "butler|bevo|virtuals")
        rows = rows_of(card)
        self.assertEqual(rows["Action"], "Sell 0.3 %s (opens a put)" % PUT)
        # 12 net on 0.3 at a 0 fee: 40.0 a contract, already inside the band (30-70 around a mark of 50).
        self.assertEqual(rows["Order"], "IOC limit sell 0.3 at 40.0 or more per contract")
        self.assertEqual(rows["You receive"], "At least $12.00 after fees")
        self.assertEqual(rows["Collateral"], "$405.00 USDC locked until it settles")
        self.assertEqual(rows["Platform fee"], "None (Virtuals)")
        self.assertEqual(world.placed, [])
        self.run_cli(world, *OPEN)
        self.assertEqual(len(world.filed), 1)

    def test_once_signed_it_places_exactly_the_approved_order_signed_by_the_trading_key(self):
        world = self.world
        self.run_cli(world, *OPEN)
        world.sign()
        code, out, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 0, err)
        [order] = world.placed
        self.assertEqual({k: order[k] for k in ("market", "side", "type", "size", "price", "instruction")},
                         {"market": PUT, "side": "SELL", "type": "LIMIT", "size": "0.3", "price": "40.0",
                          "instruction": "IOC"})
        self.assertNotIn("flags", order)
        # Retail: the order went out on the interactive token.
        [(_, _, headers)] = world.calls("POST", "/v1/orders")
        self.assertTrue(headers["authorization"].endswith("subkey-interactive"))
        self.assertEqual((out["filled_size"], out["net_usd"], out["collateral"]), (0.3, 12.0, "$405.00 USDC"))
        self.assertEqual((out["venue_fee_usd"], out["platform_fee_usd"]), (0.0, 0.0))
        code, again, _ = self.run_cli(world, *OPEN)
        self.assertTrue(again["already_done"])
        self.assertEqual(len(world.placed), 1)

    def test_an_accepted_order_records_where_it_was_placed_from(self):
        world = self.world
        self.run_cli(world, *OPEN)
        world.sign()
        with mock.patch.dict(os.environ, {"BEVO_SKILL_DATA_DIR": self.tmp.name,
                                          "BEVO_TURN_SESSION_KEY": "agent:main:bevo:chat-1", "BEVO_SESSION_ID": ""}):
            code, _, err = self.run_cli(world, *OPEN)
            self.assertEqual(code, 0, err)
            self.assertEqual(rail.placed_from_of(OWNER, PUT), {"sessionKey": "agent:main:bevo:chat-1"})
            self.assertIsNone(rail.placed_from_of(OWNER, CALL))

    def test_a_signature_by_another_key_or_over_other_terms_places_nothing(self):
        for sign in (dict(key=OTHER_KEY), dict(edit=lambda t: t["message"].update(summary="something else"))):
            world = World()
            self.keyed(world)
            self.run_cli(world, *OPEN)
            world.sign(**sign)
            code, _, err = self.run_cli(world, *OPEN)
            self.assertEqual(code, 2, sign)
            self.assertIn("not signed by your wallet", err)
            self.assertEqual(world.placed, [])
            rail.drop_approval("px:eth:1:open")

    def test_a_rejected_card_ends_the_key_and_is_never_filed_again(self):
        world = self.world
        self.run_cli(world, *OPEN)
        world.cards[world.flag(world.card(), "--idempotency-key")] = {"approvalStatus": "rejected"}
        code, _, _ = self.run_cli(world, *OPEN)
        self.assertEqual(code, 2)
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual((code, len(world.filed)), (2, 1))
        self.assertIn("never filed again", err)

    def test_more_collateral_than_is_free_is_refused_before_any_card(self):
        world = World(usdc="100")
        self.keyed(world)
        code, _, err = self.run_cli(world, *OPEN)
        self.assertEqual(code, 2)
        self.assertIn("only $100.00 is free", err)
        self.assertEqual(world.filed, [])

    def test_a_call_is_only_ever_bought(self):
        code, _, err = self.run_cli(self.world, "open", "--instrument", CALL, "--size", "0.1", "--min-premium", "1",
                                    "--max-collateral", "200", "--idempotency-key", "k")
        self.assertEqual(code, 2)
        self.assertIn("USDC only", err)

    def test_nobody_at_the_bound_fills_nothing_and_says_so(self):
        world = World(fill={"filled": "0", "price": "0", "reason": "REMAINING_IOC_CANCEL"})
        self.keyed(world)
        self.run_cli(world, *BUY)
        world.sign()
        code, _, err = self.run_cli(world, *BUY)
        self.assertEqual(code, 2)
        self.assertIn("nobody took it inside the approved bound (Paradex: REMAINING_IOC_CANCEL)", err)

    def test_a_fill_outside_the_bound_stops_with_exit_3(self):
        world = World(fill=lambda b: {"filled": b["size"], "price": "70"})
        self.keyed(world)
        self.run_cli(world, *BUY)
        world.sign()
        code, out, err = self.run_cli(world, *BUY)
        self.assertEqual(code, 3)
        self.assertIn("over the approved maximum", err)
        self.assertFalse(out["ok"])

    def test_an_order_with_no_answer_may_have_traded_and_is_never_sent_again(self):
        world = self.world
        world.order_error = (503, {"error": "SERVICE_UNAVAILABLE"})
        self.run_cli(world, *BUY)
        world.sign()
        code, _, err = self.run_cli(world, *BUY)
        self.assertEqual(code, 3)
        self.assertIn("may have received the order", err)
        code, _, err = self.run_cli(world, *BUY)
        self.assertEqual(code, 3)
        self.assertIn("never sent twice", err)

    def test_a_buy_costing_more_than_free_usdc_is_refused(self):
        world = World(usdc="5")
        self.keyed(world)
        code, _, err = self.run_cli(world, *BUY)
        self.assertEqual(code, 2)
        self.assertIn("buying costs up to $11.00 but only $5.00 of USDC is free", err)

    def test_a_bought_option_sells_back_reduce_only_and_never_more_than_is_held(self):
        world = World(positions=[long_put("0.2", "LONG", CALL, "50")])
        self.keyed(world)
        close = ["close", "--instrument", CALL, "--size", "0.2", "--min-proceeds", "8", "--idempotency-key", "k:close"]
        self.run_cli(world, *close)
        world.sign()
        code, out, err = self.run_cli(world, *close)
        self.assertEqual(code, 0, err)
        self.assertEqual(world.placed[0]["flags"], ["REDUCE_ONLY"])
        self.assertEqual(world.placed[0]["side"], "SELL")
        code, _, err = self.run_cli(world, "close", "--instrument", CALL, "--size", "0.3", "--min-proceeds", "8",
                                    "--idempotency-key", "k:close2")
        self.assertEqual(code, 2)
        self.assertIn("only 0.2", err)

    def test_a_resting_buy_stays_on_the_book_at_the_owners_price(self):
        world = World(fill={"filled": "0", "price": "0", "resting": True})
        self.keyed(world)
        argv = ["buy", "--instrument", CALL, "--size", "0.2", "--order", "gtc", "--max-price", "41",
                "--idempotency-key", "k:rest"]
        self.run_cli(world, *argv)
        self.assertEqual(rows_of(world.card())["Order"], "GTC limit buy 0.2 at 41.0 or less per contract")
        world.sign()
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        self.assertEqual(world.placed[0]["instruction"], "GTC")
        self.assertEqual(out["resting"]["remaining_size"], 0.2)

    def test_a_cancel_files_a_card_then_takes_the_order_off(self):
        world = World(orders=[{"id": "o-9", "market": CALL, "side": "BUY", "size": "0.2", "remaining_size": "0.2",
                               "price": "41", "status": "OPEN"}])
        self.keyed(world)
        argv = ["cancel", "--order-id", "o-9", "--idempotency-key", "k:cancel"]
        code, out, _ = self.run_cli(world, *argv)
        self.assertEqual(out["waiting_for"], "approval")
        world.sign()
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        self.assertEqual((world.deleted, out["cancelled"]), (["o-9"], "o-9"))


class Languages(Harness):
    """A card filed in the owner's app language: its title, every row (label and value) and its purpose."""

    def card_in(self, locale, *argv, world=None):
        world = world or World()
        world.locale = locale
        self.keyed(world)
        rail._LANG.clear()
        try:
            os.remove(os.path.join(rail.STATE_DIR, "owner.json"))
        except OSError:
            pass
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        card = world.card()
        return rows_of(card), world.flag(card, "--purpose"), json.loads(world.flag(card, "--data"))

    def test_an_open_card_in_english_korean_and_chinese(self):
        seen = {}
        for i, locale in enumerate(("en", "ko-KR", "zh")):
            argv = list(OPEN)
            argv[argv.index("--idempotency-key") + 1] = "px:lang:%d:open" % i
            seen[locale] = self.card_in(locale, *argv)
        rows, purpose, typed = seen["ko-KR"]
        self.assertEqual(rows["Action"], "%s 0.3 매도 (풋 신규)" % PUT)
        self.assertEqual(rows["받는 금액"], "수수료 후 최소 $12.00")
        self.assertEqual(rows["담보"], "$405.00 USDC, 정산 시까지 묶임")
        self.assertEqual(purpose, "이 Paradex 매도 승인")
        # The signed field names stay English; their values are what the card says.
        self.assertEqual(typed["message"]["youReceive"], "수수료 후 최소 $12.00")
        rows, purpose, _ = seen["zh"]
        self.assertEqual(rows["Action"], "卖出 0.3 %s（开仓看跌期权）" % PUT)
        self.assertEqual(set(rows) - {"Action"}, {"交易所", "订单", "您收到", "抵押", "平台费", "账户"})
        self.assertEqual(purpose, "批准此 Paradex 卖出")
        rows, purpose, _ = seen["en"]
        self.assertEqual(set(rows) - {"Action"}, {"Venue", "Order", "You receive", "Collateral", "Platform fee",
                                                  "Account"})
        self.assertEqual(purpose, "Approve this Paradex sale")

    def test_a_cancel_card_in_korean(self):
        world = World(orders=[{"id": "o-9", "market": CALL, "side": "BUY", "size": "0.2", "remaining_size": "0.2",
                               "price": "41", "status": "OPEN"}])
        rows, purpose, _ = self.card_in("ko", "cancel", "--order-id", "o-9", "--idempotency-key", "k:c", world=world)
        self.assertEqual(rows["Action"], "대기 주문 o-9 취소")
        self.assertEqual(rows["주문"], "%s 0.2 매수, 가격 41.0, 체결 0.0" % CALL)
        self.assertEqual(purpose, "Paradex 주문 취소 승인")

    def test_every_row_fits_the_card_with_the_longest_values(self):
        long = {"amount": "123.45", "name": "BTC-USD-31DEC26-100000_5-P", "id": "x" * 50, "kind": "Post-only",
                "price": "123456.7", "ro": "", "usd": "$123,456.78", "short": "0x07ab...cdef", "side": "Sell",
                "size": "123.45", "instrument": "BTC-USD-31DEC26-100000_5-P", "filled": "123.45"}
        for lang, words in rail.WORDS.items():
            for key in ("act_open", "act_buy", "act_sellback", "act_buyback", "act_cancel", "order_rfq", "recv_min",
                        "recv_price", "pay_max", "pay_price", "coll_usdc", "platform_fee", "account"):
                self.assertLessEqual(len(words[key].format(**long)), 80, (lang, key))
            for key in ("order_sell", "order_buy", "cancel_order"):
                values = dict(long, ro=words["reduce_only"], size="12.3", amount="12.3", filled="1.2", price="1234.5",
                              instrument="BTC-USD-31DEC26-100000-P")
                self.assertLessEqual(len(words[key].format(**values)), 80, (lang, key))


class Withdraw(Harness):
    def setUp(self):
        super().setUp()
        self.world = World(usdc="12.3456789")
        self.keyed(self.world)

    def test_all_takes_every_unit_to_usdcs_six_decimals_and_is_signed_by_the_wallet_over_the_hash_bytes(self):
        world = self.world
        argv = ["withdraw", "--all", "--idempotency-key", "k:withdraw"]
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "signature")
        [(_, swap, _)] = world.calls("POST", "/api/v2/swaps")
        self.assertEqual((swap["amount"], swap["destination_network"], swap["destination_address"]),
                         (12.345678, "BASE_MAINNET", OWNER))
        self.assertEqual(world.filed_kind("sign-message"), [])
        card = world.card("starknet")
        world.sign(card)
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        [tx] = world.invokes
        self.assertEqual(tx["sender_address"], ACCOUNT.replace("0x0", "0x"))
        self.assertEqual(int(tx["signature"][2], 16), int(OWNER, 16))
        self.assertEqual((tx["signature"][0], tx["signature"][1]), ("0x1", "0x3"))
        self.assertEqual(out["withdrawn_usdc"], "12.345678")

    def test_a_withdrawal_waits_for_the_last_trade_to_settle(self):
        argv = ["withdraw", "--all", "--idempotency-key", "k:settle"]
        refused = funding.StarknetError("Transaction execution error", 41)
        bounds = {"l1_gas": (0, 1), "l2_gas": (10, 1), "l1_data_gas": (1, 1)}
        with mock.patch.object(funding, "estimate_bounds", side_effect=[refused, refused, bounds]), \
                mock.patch.object(funding.time, "sleep") as slept:
            code, out, err = self.run_cli(self.world, *argv)
        self.assertEqual((code, out["waiting_for"], slept.call_count), (0, "signature", 2), err)

    def test_a_trade_that_never_settles_files_nothing_and_another_error_is_not_waited_on(self):
        for error, sleeps, words in ((funding.StarknetError("Transaction execution error", 41), 0, "still be settling"),
                                     (funding.StarknetError("Invalid params", -32602), 0, "Invalid params")):
            with mock.patch.object(funding, "estimate_bounds", side_effect=error), \
                    mock.patch.object(funding, "SETTLE_WAIT_SEC", 0), mock.patch.object(funding.time, "sleep") as slept:
                code, _, err = self.run_cli(self.world, "withdraw", "--all", "--idempotency-key", "k:never")
            self.assertEqual((code, slept.call_count), (1, sleeps), err)
            self.assertIn(words, err)
            self.assertEqual(self.world.filed_kind("starknet"), [])

    def test_the_card_carries_the_transactions_fields_and_the_servers_hash_is_the_skills_own(self):
        world = self.world
        self.run_cli(world, "withdraw", "--amount", "5", "--idempotency-key", "k:w2")
        card = world.card("starknet")
        tx = json.loads(world.flag(card, "--tx"))
        self.assertEqual(set(tx), {"sender", "calls", "nonce", "resourceBounds", "tip", "chainId"})
        self.assertEqual(tx["chainId"], "PRIVATE_SN_PARACLEAR_MAINNET")
        self.assertEqual([c["selector"] for c in tx["calls"]],
                         ["0x%x" % stark.selector(n) for n in ("withdraw", "transfer", "watch")])
        # Paraclear's 8 decimals, then USDC's 6 as a u256 (low, high).
        self.assertEqual(tx["calls"][0]["calldata"][1], "0x%x" % 500_000_000)
        self.assertEqual(tx["calls"][1]["calldata"][1:], ["0x%x" % 5_000_000, "0x0"])
        state = rail.load_approval("k:w2")
        self.assertEqual(world_hash(tx), state["payload"]["hash"])
        self.assertEqual(state["payload"]["calldata"], ["0x%x" % v for v in [len(tx["calls"])] + [
            x for c in tx["calls"] for x in [int(c["to"], 16), int(c["selector"], 16), len(c["calldata"])]
            + [int(v, 16) for v in c["calldata"]]]])

    def test_a_server_hash_that_is_not_the_skills_ends_the_withdrawal_and_nothing_is_sent(self):
        world = self.world
        world.starknet_answer = "wrong_hash"
        argv = ["withdraw", "--amount", "5", "--idempotency-key", "k:w2b"]
        code, _, err = self.run_cli(world, *argv)
        self.assertEqual(code, 2)
        self.assertIn("is not the one this skill computed", err)
        self.assertIn("Reject the card", err)
        world.sign(world.card("starknet"))
        code, _, err = self.run_cli(world, *argv)
        self.assertEqual(code, 2)
        self.assertEqual(world.invokes, [])

    def test_an_approved_signature_over_another_hash_is_refused_and_nothing_is_sent(self):
        world = self.world
        argv = ["withdraw", "--amount", "5", "--idempotency-key", "k:w2c"]
        self.run_cli(world, *argv)
        card = world.card("starknet")
        key = world.flag(card, "--idempotency-key")
        world.starknet_hashes[key] = "0x" + "22" * 32
        world.sign(card)
        code, _, err = self.run_cli(world, *argv)
        self.assertEqual(code, 2)
        self.assertIn("is not the one this skill computed", err)
        self.assertEqual(world.invokes, [])

    def test_more_than_is_free_or_both_flags_are_refused(self):
        code, _, err = self.run_cli(self.world, "withdraw", "--amount", "50", "--idempotency-key", "k:w3")
        self.assertEqual(code, 2)
        self.assertIn("under $50.00", err)
        code, _, _ = self.run_cli(self.world, "withdraw", "--amount", "5", "--all", "--idempotency-key", "k:w4")
        self.assertEqual(code, 2)
        code, _, err = self.run_cli(self.world, "withdraw", "--amount", "1.0000001", "--idempotency-key", "k:w5")
        self.assertEqual(code, 2)

    def test_layerswap_calls_of_any_other_shape_are_refused_before_a_card(self):
        world = self.world
        world.ls_calls = [{"contractAddress": "0x1", "entrypoint": "withdraw", "calldata": []}]
        code, _, err = self.run_cli(world, "withdraw", "--amount", "5", "--idempotency-key", "k:w6")
        self.assertEqual(code, 2)
        self.assertIn("will not sign", err)
        self.assertEqual(world.filed, [])


    def test_all_with_an_option_open_takes_the_free_usdc_to_six_decimals_not_the_cent(self):
        world = World(usdc="500.123456789", positions=[long_put(size="0.1", side="LONG", name=CALL, price="40")])
        self.keyed(world)
        code, out, err = self.run_cli(world, "withdraw", "--all", "--idempotency-key", "k:w7")
        self.assertEqual(code, 0, err)
        [(_, swap, _)] = world.calls("POST", "/api/v2/swaps")
        self.assertEqual(swap["amount"], 496.123457)
        self.assertEqual(out["amount_usdc"], "496.123457")

    def test_all_over_layerswaps_maximum_takes_the_maximum_and_says_what_is_left(self):
        world = World(usdc="1200.5")
        self.keyed(world)
        argv = ["withdraw", "--all", "--idempotency-key", "k:w8"]
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        [(_, swap, _)] = world.calls("POST", "/api/v2/swaps")
        self.assertEqual(swap["amount"], 951)
        self.assertEqual((out["left_usdc"], out["max_usdc"]), ("249.5", "951"))
        self.assertIn("249.5 USDC stays in your Paradex account", out["card_line"])
        world.sign(world.card("starknet"))
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        self.assertEqual((out["withdrawn_usdc"], out["left_usdc"]), ("951", "249.5"))
        # An amount over the maximum is still the owner's to split.
        code, _, err = self.run_cli(world, "withdraw", "--amount", "1000", "--idempotency-key", "k:w9")
        self.assertEqual(code, 2)
        self.assertIn("at most 951", err)

    def test_the_card_says_how_much_goes_where_by_which_route_and_its_fee(self):
        self.run_cli(self.world, "withdraw", "--amount", "5", "--idempotency-key", "k:w10")
        purpose = self.world.flag(self.world.card("starknet"), "--purpose")
        self.assertEqual(purpose, "Withdraw 5 USDC from Paradex to your wallet %s...%s on Base, via Layerswap "
                                  "(fee about $0.01)" % (OWNER[:6], OWNER[-4:]))

    def test_the_card_title_is_in_the_owners_language(self):
        for lang in ("ko", "zh"):
            with self.subTest(lang):
                world = World(usdc="999.123456")
                world.locale = lang
                rail._LANG.clear()
                with contextlib.suppress(OSError):
                    os.remove(os.path.join(rail.STATE_DIR, "owner.json"))
                self.keyed(world)
                code, _, err = self.run_cli(world, "withdraw", "--all", "--idempotency-key", "k:wr:" + lang)
                self.assertEqual(code, 0, err)
                purpose = world.flag(world.card("starknet"), "--purpose")
                self.assertIn("951", purpose)
                self.assertNotIn("Withdraw", purpose)
                self.assertLessEqual(len(purpose), 140)

    def test_an_older_runtime_or_server_refuses_cleanly_files_nothing_and_keeps_the_usdc(self):
        for answer in ("old_runtime", "old_server"):
            with self.subTest(answer):
                world = World(usdc="12.3456789")
                self.keyed(world)
                world.starknet_answer = answer
                argv = ["withdraw", "--all", "--idempotency-key", "k:w11:" + answer]
                code, out, err = self.run_cli(world, *argv)
                self.assertEqual(code, 2)
                self.assertIn("cannot withdraw from Paradex yet", err)
                self.assertIn("the USDC stays in your Paradex account", err)
                self.assertEqual(out["error"]["code"], "refused")
                self.assertEqual(world.filed_kind("starknet"), [])
                self.assertIsNone(rail.load_approval("k:w11:" + answer))
                world.starknet_answer = None
                code, out, err = self.run_cli(world, *argv)
                self.assertEqual((code, out["waiting_for"]), (0, "signature"), err)

    def test_a_server_refusing_the_fields_is_not_retried_and_files_nothing(self):
        world = self.world
        original = world.starknet_invoke

        def refuse(argv):
            body = {"status": "refused", "ok": False, "code": "VALIDATION_ERROR", "httpStatus": 400,
                    "error": "starknetInvoke.nonce: a felt is 0x hex or a decimal string"}
            world.reading_refused.append(argv)
            return subprocess.CompletedProcess(argv, 1, stdout=json.dumps(body), stderr="")
        world.starknet_invoke = refuse
        code, _, err = self.run_cli(world, "withdraw", "--amount", "5", "--idempotency-key", "k:w13")
        world.starknet_invoke = original
        self.assertEqual(code, 2)
        self.assertIn("the server refused the transaction", err)
        self.assertEqual(len(world.reading_refused), 1)
        self.assertIsNone(rail.load_approval("k:w13"))


class Deposit(Harness):
    TRADE = ["acp", "trade", "--token-in", "usdc", "--chain-in", "8453", "--amount-in", "20", "--token-out", "usdc",
             "--chain-out", "42161", "--recipient", LS_EVM]

    def test_one_trade_card_pays_layerswaps_address_from_cash_on_any_chain(self):
        for base in (50, 3):
            for tagged in (True, False):
                world, key = World(base_usdc=base), "k:dep:%s:%s" % (base, tagged)
                self.keyed(world)
                argv = ["deposit", "--amount", "20", "--idempotency-key", key]
                with mock.patch.dict(os.environ, {"BUTLER_TRADE_PURPOSE": "1" if tagged else ""}):
                    code, out, err = self.run_cli(world, *argv)
                self.assertEqual(code, 0, err)
                [(_, swap, _)] = world.calls("POST", "/api/v2/swaps")
                self.assertEqual((swap["source_network"], swap["destination_address"], swap["amount"],
                                  swap["use_deposit_address"]), ("ARBITRUM_MAINNET", ACCOUNT, 20.0, True))
                [trade] = world.trades
                self.assertEqual(trade, self.TRADE + (["--purpose", "deposit", "--venue", "Paradex"] if tagged else [])
                                 + ["--slippage", "0.5", "--idempotency-key", key + ":send", "--json"])
                self.assertEqual(world.filed, [])
                for word in ("Base", "Arbitrum"):
                    self.assertNotIn(word, out["card_line"])
                world.cards[key + ":send"] = {"state": "manual", "approvalStatus": "confirmed"}
                world.swaps["sw-1"]["status"] = "completed"
                with mock.patch.object(rail, "read_request", wraps=rail.read_request) as read:
                    code, out, err = self.run_cli(world, *argv)
                self.assertEqual((code, out["deposit_status"]), (0, "completed"), err)
                self.assertIn(mock.call(key + ":send", "trade"), read.call_args_list)
                self.assertEqual(len(world.trades), 1)

    def test_the_card_names_the_venue_as_the_skill_is_listed(self):
        with open(os.path.join(os.path.dirname(rail.__file__), os.pardir, "SKILL.md"), encoding="utf-8") as fh:
            meta = next(line for line in fh if line.startswith("metadata: "))
        self.assertEqual(rail.VENUE_NAME, json.loads(meta[len("metadata: "):])["butler"]["portfolio"]["name"])

    def test_a_duty_wallet_with_the_usdc_sends_it_itself(self):
        world = World(base_usdc=50)
        self.keyed(world)
        argv = ["deposit", "--amount", "20", "--idempotency-key", "k:own", "--wallet", OWNER, "--auto-execute"]
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual((code, world.trades), (0, []), err)
        [(_, swap, _)] = world.calls("POST", "/api/v2/swaps")
        self.assertEqual(swap["source_network"], "BASE_MAINNET")
        send = world.card("send")
        self.assertEqual((world.flag(send, "--purpose"), world.flag(send, "--chain-id")), ("Deposit to Paradex", "8453"))
        self.assertEqual(world.flag(send, "--data"),
                         "0xa9059cbb" + LS_EVM[2:].lower().rjust(64, "0") + ("%x" % 20_000_000).rjust(64, "0"))

    def test_not_enough_cash_anywhere_files_nothing_and_keeps_the_key(self):
        world = World(base_usdc=3, cash=15)
        self.keyed(world)
        argv = ["deposit", "--amount", "20", "--idempotency-key", "k:short"]
        code, _, err = self.run_cli(world, *argv)
        self.assertEqual(code, 2)
        self.assertIn("your cash on every chain together does not cover a $20 deposit", err)
        self.assertEqual(world.filed + world.trades, [])
        world.cash = 50
        code, _, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)

    def test_a_duty_wallet_brings_its_own_cash_together_then_sends(self):
        world = World(base_usdc=3)
        self.keyed(world)
        world.wallets = [{"walletId": "w-1", "label": "duty", "address": OWNER, "chainType": "ethereum",
                          "boundDutyId": "d-1", "status": "active"}]
        argv = ["deposit", "--amount", "20", "--idempotency-key", "k:duty", "--wallet", OWNER, "--auto-execute"]
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual((code, out.get("waiting_for")), (0, "bridge"), err)
        [trade] = world.trades
        self.assertEqual((world.flag(trade, "--wallet"), world.flag(trade, "--amount-in"), world.flag(trade, "--chain-in"),
                          world.flag(trade, "--chain-out")), ("w-1", "20", "8453", "8453"))
        self.assertNotIn("--recipient", trade)
        self.assertEqual(world.filed, [])
        world.balances[8453] = 20.4
        code, out, err = self.run_cli(world, *argv)
        self.assertEqual(code, 0, err)
        [send] = world.filed
        self.assertEqual(send[:2], ["bevo-wallet", "send-transaction"])
        self.assertEqual(int(world.flag(send, "--data")[74:138], 16), 20_000_000)
        self.assertEqual(len(world.trades), 1)

    def test_no_account_with_a_key_files_nothing(self):
        world = World()
        code, _, err = self.run_cli(world, "deposit", "--amount", "20", "--idempotency-key", "k:d3")
        self.assertEqual(code, 2)
        self.assertIn("run `setup` first", err)
        self.assertEqual(world.filed + world.trades, [])

    def test_a_transfer_of_another_amount_or_token_is_never_filed(self):
        usdc = funding.USDC[8453]
        good = {"type": "manual_transfer", "to_address": "0x" + "11" * 20, "amount_in_base_units": "20000000",
                "token": {"contract": usdc.lower()}, "network": {"chain_id": "8453"}, "call_data": None}
        self.assertEqual(funding.check_deposit_call(good, usdc, 20_000_000, 8453),
                         "0xa9059cbb" + ("11" * 20).rjust(64, "0") + ("%x" % 20_000_000).rjust(64, "0"))
        for bad in ({"type": "transfer"}, {"to_address": "0x" + "0" * 40}, {"to_address": "0x1234"},
                    {"token": {"contract": "0x" + "22" * 20}}, {"network": {"chain_id": "42161"}},
                    {"amount_in_base_units": "20000001"}):
            with self.assertRaises(rail.Refused, msg=bad):
                funding.check_deposit_call({**good, **bad}, usdc, 20_000_000, 8453)

    def test_a_second_deposit_waits_for_the_first(self):
        world = World(base_usdc=50)
        self.keyed(world)
        code, _, err = self.run_cli(world, "deposit", "--amount", "20", "--idempotency-key", "k:first")
        self.assertEqual(code, 0, err)
        code, _, err = self.run_cli(world, "deposit", "--amount", "20", "--idempotency-key", "k:second")
        self.assertEqual(code, 2)
        self.assertIn("k:first) is still under way", err)
        self.assertEqual(len(world.trades), 1)

    def test_only_a_live_deposit_holds_up_the_next(self):
        for stage in ("bridge", "send", "swap"):
            for read, swap, blocks in (
                    ({"state": "not_found"}, "", False), ({"state": "failed"}, "", False),
                    ({"approvalStatus": "rejected"}, "", False), ({"approvalStatus": "pending"}, "", True),
                    ({"approvalStatus": "confirmed"}, "user_transfer_pending", True),
                    ({"approvalStatus": "confirmed"}, "completed", stage != "swap"),
                    (rail.Unreadable("down"), "", True)):
                payload = {"wallet": OWNER, "stage": stage, **({"swap_id": "sw-1"} if stage == "swap" else {})}
                rail.save_approval({"key": "k:first", "status": "filed", "payload": payload,
                                    "expires_sec": int(time.time()) + 600})
                with mock.patch.object(rail, "read_request", side_effect=[read]), \
                        mock.patch.object(funding, "swap_status", return_value={"status": swap}):
                    self.assertEqual(funding.open_deposit(OWNER, "k:second"), "k:first" if blocks else None,
                                     (stage, read, swap))


class Rfq(unittest.TestCase):
    def test_quotes_answer_our_side_best_first_and_only_inside_the_bound(self):
        import rfq
        q = lambda oid, side, price, state="OPENED", qty="1": {"type": "QUOTE", "rfq_id": "r", "quote": {
            "role": "MAKER", "order_id": oid, "side": side, "price": price, "state": state, "quantity": qty}}
        events = [q("a", "SELL", "9.3"), q("b", "SELL", "9.1"), q("c", "BUY", "8"), q("b", "SELL", "9.1", "CLOSED"),
                  q("d", "SELL", "9.2", qty="0.05")]
        best = rfq.open_maker_quotes(events, "r", "BUY")
        self.assertEqual([x["order_id"] for x in best], ["d", "a"])
        self.assertEqual(rfq.quote_in_bound(best[1], "BUY", 9.5, 0.1, None), ("9.3", None))
        self.assertIsNone(rfq.quote_in_bound(best[0], "BUY", 9.5, 0.1, None)[0])
        self.assertIn("over the", rfq.quote_in_bound(best[1], "BUY", 9.0, 0.1, None)[1])
        self.assertIn("price band", rfq.quote_in_bound(best[1], "BUY", 9.5, 0.1, (1, 9.2))[1])

    def test_an_rfq_trades_fills_are_found_by_side_price_and_time(self):
        import rfq
        fills = [{"fill_type": "BLOCK_TRADE", "side": "BUY", "price": "9.3", "size": "0.1", "created_at": 1000, "fee": "0"},
                 {"fill_type": "FILL", "side": "BUY", "price": "9.3", "size": "0.1", "created_at": 1000}]
        self.assertEqual(len(rfq.rfq_fills(fills, 9.3, 0.1, 1000, "BUY")), 1)
        self.assertIsNone(rfq.rfq_fills(fills, 9.3, 0.2, 1000, "BUY"))


class Pricing(unittest.TestCase):
    def test_the_bad_case_names_a_real_loss_on_either_side_of_the_strike(self):
        import quote
        under = quote.bad_case("ETH", 2458, 2200, 0.13, 2.12)
        self.assertEqual(under["line"], "If ETH falls 25% to $1,843.50, you still pay $2,200.00 each for 0.13 ETH, "
                                        "and you are down about $44.23, even after the premium.")
        above = quote.bad_case("ETH", 1409.54, 1000, 0.1, 0.73)
        self.assertEqual(above["loss_usd"], -0.73)
        self.assertIn("still above the $1,000.00 strike and you keep the premium. At $900.00 you would be down about "
                      "$9.27", above["line"])
        covered = quote.bad_case("ETH", 1409.54, 1058, 0.1, 2.8)
        self.assertIn("the premium still covers what you owe. At $952.20 you would be down", covered["line"])
        for case in (under, above, covered):
            self.assertNotIn("$-", case["line"])

    """As Butler's server's tests priced a Paradex order inside the approved bound, whichever fee applies."""

    def test_floor_and_ceiling_keep_the_bound(self):
        import paradex
        for size, under, rate, cap, bound in ((0.1, 2500, 0.0001, 0.125, 5), (2, 2500, 0.0001, 0.125, 0.4),
                                              (0.01, 90000, 0.0003, 0.125, 30), (1, 50, 0, float("inf"), 3)):
            floor = paradex.sell_floor(bound, size, under, rate, cap)
            self.assertGreaterEqual(floor * size - paradex.fee_usd(rate, cap, under, floor, size), bound - 1e-9)
            ceiling = paradex.buy_ceiling(bound, size, under, rate, cap)
            if ceiling > 0:
                self.assertLessEqual(ceiling * size + paradex.fee_usd(rate, cap, under, ceiling, size), bound + 1e-9)

    def test_cash_settles_open_premiums_and_never_passes_free_collateral(self):
        import account
        call = {"size": 0.1, "entryPricePerUnitUsd": 57.46653854}
        self.assertEqual(account.paradex_cash(7.863252, [call], 0, 2.09230004),
                         {"usdc": 2.116598, "free": 2.09, "exact": 2.0923})
        self.assertEqual(account.paradex_cash(2.116598, [], 0, None)["free"], 2.11)
        self.assertEqual(account.paradex_cash(1200, [{"size": -0.5, "entryPricePerUnitUsd": 20}], 1150, None),
                         {"usdc": 1210, "free": 60, "exact": 60})


if __name__ == "__main__":
    unittest.main()
