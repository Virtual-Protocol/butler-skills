"""What Butler relies on: Stark signatures Paradex accepts, the `ok` envelope bevo.py reads, the
Platforms refresh, the portfolio script's contract, the teardown, the vault script, and that no
other wallet's money is touched from a chat."""
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

import world as w
from world import ACCOUNT, CALL, OWNER, PUT, Harness, World
import account
import market
import paradex
import paradex
import portfolio
import rail
import stark
import venue

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
OTHER_WALLET = "0x70997970C51812dc3A010C7d01b50e0d17dc79C8"


class StarkVectors(unittest.TestCase):
    """Pinned against @scure/starknet 2.4 and the vectors Butler's server's own Paradex code was pinned to."""

    KEY = 42

    def test_hashes(self):
        self.assertEqual(hex(stark.pedersen(1, 2)), "0x5bb9440e27889a364bcb678b1f679ecd1347acdedcbf36e83494f857cc58026")
        self.assertEqual(hex(stark.hash_on_elements([1, 2, 3])),
                         "0xf9d95fbf356fbeda26538c92f7040abe51bf142350f73c9ee5ba7c660bae71")
        self.assertEqual(hex(stark.poseidon_hash(1, 2)), "0x5d44a3decb2b2e0cc71071f7b802f45dd792d064f0fc7316c46514f70f9891a")
        self.assertEqual(hex(stark.poseidon_many([])), "0x2272be0f580fd156823304800919530eaa97430e972d7213ee13f4fbf7a5dbc")
        self.assertEqual(hex(stark.poseidon_many([1, 2, 3, 4, 5])),
                         "0x159f4ab3b9bdc95a6a4a9ffb36456ad33290ea1fa809e0445bc449b0ad62da4")
        self.assertEqual(hex(stark.selector("transfer")), "0x83afd3f4caedc6eebf44246fe54e38c95e3179a5ec9ea81740eca5b482d12e")

    def test_paradex_typed_data_as_starknet_js_hashes_it(self):
        self.assertEqual(stark.auth_hash(w.CHAIN, 1792491945, 1792578345, ACCOUNT),
                         0x54fd50f8bacd78582c96a50b9a4dcac761eedebff39853e32ad308c856bb2c9)
        self.assertEqual(stark.order_hash(w.CHAIN, 1792491945810, "ETH-USD-30OCT26-2300-P", "SELL", "0.0168", "1192.15",
                                          ACCOUNT), 0x173a37cc3b905eb3b1b39e4e459be8bdb2241e8573bdbfcba8329ec96a6f1b9)
        self.assertEqual(stark.scale8("1192.15"), 119215000000)
        with self.assertRaises(ValueError):
            stark.scale8("0.000000001")

    def test_signatures_match_scure_starknet_and_verify(self):
        self.assertEqual(hex(stark.public_key(self.KEY)), "0x4219d1d981f872e3eabff54aca21110546964ec2699d4229ca0ecba76c70bb")
        vectors = {
            0x54fd50f8bacd78582c96a50b9a4dcac761eedebff39853e32ad308c856bb2c9: (
                2674138338600333042358573700663749932251348136966840787577524452893956101207,
                3505699990502808283860618739776444873013070704054416960287217562038572970214),
            0x173a37cc3b905eb3b1b39e4e459be8bdb2241e8573bdbfcba8329ec96a6f1b9: (
                595029057457528220811762529883267923463663606406553289409353613589200700955,
                3396486530716060198763125261597146785969508514565780992462850336087931767537),
            0x1: (
                1324748572178261777779400568905799340622634901255818385857455250111809493177,
                2621538560506674997463297081577689534418854079781077903364710654271066813832),
        }
        pub = stark.public_key(self.KEY)
        for digest, rs in vectors.items():
            self.assertEqual(stark.sign(digest, self.KEY), rs)
            self.assertTrue(stark.verify(digest, *rs, pub))
            self.assertFalse(stark.verify(digest + 1, *rs, pub))

    def test_a_withdrawals_invoke_hash_matches_starknet_js(self):
        calls = [{"contractAddress": w.PARACLEAR, "entrypoint": "withdraw", "calldata": [w.L2_USDC, "100000000"]},
                 {"contractAddress": w.L2_USDC, "entrypoint": "transfer",
                  "calldata": [w.LS_DEPOSIT, {"low": "1000000", "high": "0"}]},
                 {"contractAddress": "0x06d937aed05d3b6bda64b93a1a20f5d363c95870da5510599c2022038037edc8",
                  "entrypoint": "watch", "calldata": ["20724887"]}]
        data = stark.execute_calldata(calls)
        self.assertEqual(["0x%x" % v for v in data[6:12]], [
            "0x7348407ebad690fec0cc8597e87dc16ef7b269a655ff72587dafff83d462be2",
            "0x83afd3f4caedc6eebf44246fe54e38c95e3179a5ec9ea81740eca5b482d12e", "0x3",
            "0x54f9b75ee180fa479952f1e1f9fafec28ac3c3302d304c77d2ac93cb93734b7", "0xf4240", "0x0"])
        bounds = {"l1_gas": (0, 2_000_000_000), "l2_gas": (17_031_002, 50_000), "l1_data_gas": (896, 200_000)}
        chain = stark.short_string(w.CHAIN)
        self.assertEqual(hex(stark.invoke_v3_hash(ACCOUNT, data, 0, chain, bounds)),
                         "0x2e7ddbced83331402a070d9126e62f986293379b57fd48ed123328179c5fb71")
        self.assertEqual(hex(stark.invoke_v3_hash(ACCOUNT, data, 7, chain, bounds)),
                         "0x75381f6a735e8aa2a363879bf8872984487ef62d310fcadfaaee4a242251a96")

    def test_an_eip191_owner_signature_is_laid_out_as_argent_reads_it(self):
        sig = rail.sign_digest(w.OWNER_KEY, b"\x11" * 32)
        r, s = int(sig[2:66], 16), int(sig[66:130], 16)
        mask = (1 << 128) - 1
        self.assertEqual(stark.argent_eip191_signature(OWNER, sig),
                         [1, 3, int(OWNER, 16), r & mask, r >> 128, s & mask, s >> 128, int(sig[130:], 16) - 27])


class OtherWallets(Harness):
    """In a chat every card is the main wallet's: another Butler wallet is acted for only by its own duty."""

    def test_money_commands_for_another_duty_wallet_are_refused_outside_its_own_duty(self):
        world = World()
        world.wallets = [{"walletId": "w-2", "label": "duty", "address": OTHER_WALLET.lower(), "chainType": "ethereum",
                          "status": "active", "boundDutyId": "duty-2"}]
        for argv in (["deposit", "--amount", "20", "--idempotency-key", "k:d"], ["setup"],
                     ["withdraw", "--all", "--idempotency-key", "k:w"],
                     ["buy", "--instrument", CALL, "--size", "0.2", "--max-cost", "11", "--idempotency-key", "k:b"],
                     ["cancel", "--order-id", "o-1", "--idempotency-key", "k:c"]):
            code, out, err = self.run_cli(world, *argv, "--wallet", OTHER_WALLET)
            self.assertEqual(code, 2, argv)
            self.assertIn("its teardown brings the money home", err)
            self.assertFalse(out["ok"])
        self.assertEqual(world.filed + world.trades, [])
        self.assertEqual(world.calls("POST", "/api/v2/swaps"), [])

    def test_its_own_duty_may(self):
        world = World()
        code, out, err = self.run_cli(world, "setup", "--wallet", OTHER_WALLET, "--auto-execute")
        self.assertEqual(code, 0, err)
        self.assertIn("--auto-execute", world.filed[0])

    def in_duty(self, world, *argv, env=()):
        with mock.patch.dict(os.environ, {"BEVO_SERVICE_ID": "d-1", "BEVO_SIGNER_ADDRESS": "", **dict(env)}):
            return self.run_cli(world, *argv)

    def test_a_duty_acts_as_the_wallet_butler_says_signs_there(self):
        for named in ([], ["--wallet", OTHER_WALLET], ["--wallet", OTHER_WALLET.lower(), "--auto-execute"]):
            world = World()
            world.signer = {"signerWallet": OTHER_WALLET, "walletScope": "duty"}
            code, out, err = self.in_duty(world, "setup", *named)
            self.assertEqual(code, 0, err)
            self.assertEqual((rail.WALLET["override"].lower(), rail.AUTO_EXECUTE), (OTHER_WALLET.lower(), True))
            self.assertTrue(all("--auto-execute" in a for a in world.filed))

    def test_a_duty_on_the_main_wallet_or_naming_another_one_does_nothing(self):
        own = {"signerWallet": OTHER_WALLET, "walletScope": "duty"}
        main = {"signerWallet": OWNER, "walletScope": "main"}
        for signer, named, words in ((main, [], "main wallet"), (main, ["--wallet", OTHER_WALLET, "--auto-execute"], "main wallet"),
                                     (own, ["--wallet", OWNER, "--auto-execute"], "leave --wallet out")):
            for argv in (["setup"], ["deposit", "--amount", "20", "--idempotency-key", "k:deposit"],
                         ["withdraw", "--all", "--idempotency-key", "k:w"],
                         ["buy", "--instrument", CALL, "--size", "0.2", "--max-cost", "11", "--idempotency-key", "k:b"]):
                world = World()
                world.signer = signer
                code, out, err = self.in_duty(world, *argv, *named)
                self.assertEqual((code, out["ok"]), (2, False), argv)
                self.assertIn(words, err)
                self.assertEqual((world.filed, world.trades, world.placed), ([], [], []))

    def test_an_unsaid_signer_does_nothing(self):
        for signer in (None, {"signerWallet": OTHER_WALLET, "walletScope": None}, {"walletScope": "duty"}):
            world = World()
            world.signer = signer
            code, out, _ = self.in_duty(world, "setup")
            self.assertEqual((code, out["ok"], world.filed), (1, False, []))

    def test_its_teardown_is_not_asked_again(self):
        args = types.SimpleNamespace(wallet=OTHER_WALLET, auto_execute=True)
        with mock.patch.dict(os.environ, {"BEVO_SERVICE_ID": "d-1", "BEVO_SIGNER_ADDRESS": OTHER_WALLET.lower()}), \
                mock.patch.object(rail, "duty_signer", side_effect=AssertionError("asked")):
            self.assertIsNone(paradex.own_wallet(args))
        self.assertEqual((args.wallet, args.auto_execute), (OTHER_WALLET, True))


class Platforms(Harness):
    """The Butler syncs a venue 8 s after a chat command or a duty note that runs this skill. The skill
    refreshes only what it cannot see: a card finished in the background, a deposit crediting, a
    resting order filling, an option settling."""

    BUY = ["buy", "--instrument", CALL, "--size", "0.2", "--max-cost", "11", "--idempotency-key", "k:b"]

    def sync(self, wallet=OWNER):
        return ["bevo-platforms", "sync", "--venue", rail.HUB_NAME, "--wallet", wallet]

    def synced_now(self):
        """Each refresh as the sync it runs, the delay (seconds, 0 for at once) first."""
        syncs = [a for a in self.synced if "watch-balance" not in a]
        return [(float(a[3]), a[4:]) if a[0] == sys.executable else (0, a) for a in syncs]

    def background(self, world, *argv):
        with mock.patch.dict(os.environ, {rail.WATCH_ENV: "1"}), mock.patch.object(rail, "notify", lambda line: None):
            return self.run_cli(world, *argv, butler=True)

    def test_a_chat_command_leaves_the_refresh_to_the_butler(self):
        world = World()
        self.keyed(world)
        self.run_cli(world, *self.BUY, butler=True)
        world.sign()
        code, _, err = self.run_cli(world, *self.BUY, butler=True)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.synced_now(), [])
        self.assertEqual([a[-3:] for a in self.synced if "watch-balance" in a], [["watch-balance", "--wallet", OWNER]])

    def test_the_background_run_refreshes_once_paradex_lists_the_fill_and_never_on_a_replay(self):
        world = World()
        self.keyed(world)
        self.run_cli(world, *self.BUY, butler=True)
        world.sign()
        code, _, err = self.background(world, *self.BUY)
        self.assertEqual(code, 0, err)
        self.assertEqual(self.synced_now(), [(rail.SETTLE_SEC, self.sync())])
        self.background(world, *self.BUY)
        self.assertEqual(len(self.synced_now()), 1)

    def test_an_account_read_refreshes_nothing_itself(self):
        world = World()
        self.keyed(world)
        self.run_cli(world, "account", butler=True)
        world.usdc = "990"
        self.run_cli(world, "account", butler=True)
        self.assertEqual(self.synced_now(), [])
        self.assertFalse(os.path.exists(os.path.join(rail.STATE_DIR, "platforms.json")))

    def test_a_deposit_filed_is_watched_from_the_usdc_it_found(self):
        world = World(base_usdc=50, usdc="7.5")
        self.keyed(world)
        spawned = []
        with mock.patch.object(rail, "watch_balance", lambda wallet, **kw: spawned.append(kw)):
            self.run_cli(world, "deposit", "--amount", "20", "--idempotency-key", "k:dep", butler=True)
        self.assertEqual(spawned, [{"deposit": True, "usdc": 7.5, "deposit_key": "k:dep:send",
                                     "deposit_route": "trade"}])

    def watcher(self, reads, plan, ledger=None):
        rail._write_watch(OWNER, plan)
        reads, clock = iter(reads), [1000.0]
        fake = types.SimpleNamespace(DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: self.synced.append(argv))
        with mock.patch.object(rail, "subprocess", fake), mock.patch.object(rail.shutil, "which", lambda n: "/bin/" + n), \
                mock.patch.object(rail, "read_request", lambda key, route: ledger or {"approvalStatus": "approved"}):
            rail.balance_watch_loop(OWNER, lambda: next(reads), now=lambda: clock[0],
                                    sleep=lambda s: clock.__setitem__(0, clock[0] + s))
        self.assertFalse(os.path.exists(rail._watch_path(OWNER)))
        return self.synced_now()

    def view(self, usdc, orders=()):
        return {"exists": True, "usdc": usdc, "positions": [], "openOrders": list(orders)}

    def test_the_watcher_refreshes_once_a_deposit_is_credited_then_stops(self):
        syncs = self.watcher([self.view(20), self.view(20), self.view(31)],
                             {"deposit_until": 1e9, "deposit_from": 20, "deposit_key": "k:deposit:send"})
        self.assertEqual(syncs, [(0, self.sync())])

    def test_a_deposit_credited_before_the_first_read_still_refreshes(self):
        self.assertEqual(self.watcher([self.view(31)], {"deposit_until": 1e9, "deposit_from": 20}), [(0, self.sync())])

    def test_a_deposit_whose_card_was_rejected_is_no_longer_followed(self):
        syncs = self.watcher([self.view(20)], {"deposit_until": 1e9, "deposit_from": 20, "deposit_key": "k:d"},
                             ledger={"approvalStatus": "rejected"})
        self.assertEqual(syncs, [])

    def test_the_watcher_follows_a_resting_order_until_it_is_off_the_book(self):
        order = lambda filled: {"orderId": "o-1", "filledSize": filled}
        syncs = self.watcher([self.view(20, [order(0)]), self.view(20, [order(0)]), self.view(18, [order(0.1)]),
                              self.view(15)], {"orders": {"o-1": 1e9}})
        self.assertEqual(len(syncs), 2)

    def test_an_account_read_asks_for_each_held_option_s_settlement_once(self):
        spawned = []
        fake = types.SimpleNamespace(DEVNULL=subprocess.DEVNULL,
                                     Popen=lambda argv, **kw: spawned.append(argv) or types.SimpleNamespace(pid=os.getpid()))
        held = {**self.view(20), "positions": [{"instrument": PUT, "size": -0.1, "expirySec": 4102444800}]}
        with mock.patch.object(rail, "subprocess", fake), mock.patch.object(rail.shutil, "which", lambda n: "/bin/" + n):
            rail.note_expiries(OWNER, held)
            rail.note_expiries(OWNER, held)
        self.assertEqual(len(spawned), 1)
        self.assertEqual(rail._read_watch(OWNER)["at"], [4102444800 + rail.SETTLE_AFTER_SEC])


class AccountRead(Harness):
    def test_positions_and_resting_orders_of_the_whole_account_show_with_the_cash_they_hold(self):
        world = World(usdc="500", positions=[w.long_put("0.3", "SHORT", PUT, "46")],
                      orders=[{"id": "o-old", "market": CALL, "side": "BUY", "size": "0.2", "remaining_size": "0.2",
                               "price": "40", "status": "OPEN"}], free_collateral="400")
        self.keyed(world)
        code, out, err = self.run_cli(world, "account")
        self.assertEqual(code, 0, err)
        a = out["account"]
        self.assertEqual(a["lockedForPutsUsd"], 405)
        self.assertEqual(a["reservedForOrdersUsd"], 8)
        # 500 + 0.3 x 46 premium settled - 405 locked - 8 held back by the order.
        self.assertEqual((a["usdc"], a["freeForNewPutsUsd"]), (513.8, 100.8))
        self.assertIn("Sold 0.3 ETH of the $1,350 put", a["positions"][0]["summary"])
        self.assertEqual(a["openOrders"][0]["orderId"], "o-old")

    def test_no_key_answers_setup_and_files_nothing(self):
        world = World()
        code, out, _ = self.run_cli(world, "account")
        self.assertEqual((code, out["action"]), (0, "setup"))
        self.assertEqual(world.filed, [])


class Portfolio(Harness):
    def read(self, world, address=OWNER):
        out = io.StringIO()
        # portfolio.read_only() swaps rail.save_cred out for the whole process, as a script should.
        with mock.patch("urllib.request.urlopen", world.urlopen), mock.patch.object(rail, "save_cred", rail.save_cred), \
                contextlib.redirect_stdout(out):
            portfolio.main(["--address", address])
        return json.loads(out.getvalue())

    def test_done(self):
        world = World(usdc="120", positions=[w.long_put("0.2", "LONG", CALL, "50")])
        self.keyed(world)
        got = self.read(world)
        self.assertEqual(got["status"], "done")
        data = got["data"]
        self.assertEqual((data["valueUsd"], data["currency"]), (120, "USD"))
        self.assertEqual(data["positions"][0]["id"], CALL)
        self.assertEqual(data["positions"][0]["side"], "long")

    def test_not_used_no_credential_and_errors(self):
        self.assertEqual(self.read(World(exists=False)), {"ok": True, "status": "not_used"})
        self.assertEqual(self.read(World())["error"]["code"], "NO_CREDENTIAL")
        revoked = World()
        self.keyed(revoked)
        revoked.subkeys.clear()
        self.assertEqual(self.read(revoked)["error"]["code"], "CREDENTIAL_INVALID")
        for status, code in ((429, "RATE_LIMITED"), (503, "VENUE_DOWN")):
            down = World()
            down.paradex = lambda *a, status=status: (status, {"error": "X", "message": "x"})
            self.assertEqual(self.read(down)["error"]["code"], code)
        self.assertEqual(json.loads(self.capture(["--address", "nope"]))["error"]["code"], "UNEXPECTED")

    def capture(self, argv):
        out = io.StringIO()
        with mock.patch.object(rail, "save_cred", rail.save_cred), contextlib.redirect_stdout(out):
            portfolio.main(argv)
        return out.getvalue()

    def test_it_writes_nothing_to_the_vault(self):
        world = World()
        self.keyed(world)
        self.vault.calls.clear()
        self.read(world)
        self.assertEqual([c for c in self.vault.calls if c[0] == "set"], [])


PUT_EXPIRY = 1798185600  # 25 Dec 2026 08:00 UTC
LATER = "ETH-USD-29JAN27-1400-P"
SOLD_PUT_FILLS = [{"market": PUT, "side": "SELL", "size": "0.5", "price": "40", "fee": "0.1", "fill_type": "FILL"}]


class Notices(Portfolio):
    """The expiry notices the portfolio read returns: a heads-up within a day, the outcome once settled."""

    def at(self, world, now, env=None):
        self.keyed(world)
        with mock.patch("time.time", lambda: now), mock.patch.dict(os.environ, env or {}):
            return self.read(world)

    def test_every_language_has_the_same_notes_and_placeholders_and_no_push_carries_a_figure(self):
        names = set(portfolio.WORDS["en"])
        for lang, words in portfolio.WORDS.items():
            self.assertEqual(set(words), names, lang)
            for name, text in words.items():
                self.assertEqual(set(portfolio.PLACEHOLDER.findall(text)),
                                 set(portfolio.PLACEHOLDER.findall(portfolio.WORDS["en"][name])), (lang, name))
                self.assertLessEqual(len(text), 1000)
        for kind, lines in portfolio.PUSH.items():
            self.assertEqual(set(lines), set(portfolio.WORDS), kind)
            for line in lines.values():
                self.assertFalse(portfolio.FIGURE.search(line.replace("{asset}", "ETH")), line)
                self.assertLessEqual(len(line), 120)

    def test_a_heads_up_within_a_day_of_expiry_only(self):
        world = World(positions=[w.long_put("0.5", "SHORT", PUT, "40"), w.long_put("0.5", "SHORT", LATER, "40")])
        got = self.at(world, PUT_EXPIRY - 10 * 3600)
        [n] = got["notices"]
        self.assertEqual(n["key"], "expiring:%s" % PUT)
        self.assertEqual(n["subject"], PUT)
        self.assertEqual(n["text"]["en"], "%s: ETH is at $1,500, above your $1,350: if it ends there you keep the "
                                          "whole premium and your collateral is free again · It settles in about "
                                          "10 hours." % PUT)
        self.assertIn("Paradex", n["text"]["ko"].replace(PUT, "") + n["push"]["ko"])
        self.assertEqual(n["push"]["en"], "Your ETH option on Paradex settles within a day")
        self.assertEqual(set(n["text"]), {"en", "ko", "zh"})
        self.assertNotIn("placedFrom", n)
        self.assertEqual(got["awakeUntil"], portfolio._iso(
            (market.parse(LATER)["expirySec"] + portfolio.AWAKE_SLACK_SECONDS) * 1000))
        self.assertEqual(self.at(world, PUT_EXPIRY - 30 * 3600)["notices"], [])

    def test_a_settled_option_is_told_from_the_fills_at_paradexs_settlement_price(self):
        world = World(positions=[])
        world.option_fills = SOLD_PUT_FILLS + [
            # Paradex's own settlement transfer, if it lists one, does not set the size.
            {"market": PUT, "side": "BUY", "size": "0.5", "price": "50", "fee": "0", "fill_type": "SETTLE_MARKET"},
            # Bought and sold back before expiry: nothing to tell.
            {"market": CALL, "side": "BUY", "size": "0.2", "price": "5", "fee": "0", "fill_type": "FILL"},
            {"market": CALL, "side": "SELL", "size": "0.2", "price": "6", "fee": "0", "fill_type": "FILL"}]
        world.settlements = {PUT: "1300", CALL: "1700"}
        got = self.at(world, PUT_EXPIRY + 2 * 3600)
        [n] = got["notices"]
        self.assertEqual(n["key"], "settled:%s" % PUT)
        # Sold 0.5 at 40 less a 0.10 fee is 19.90 in; at 1,300 it owes (1,350 - 1,300) x 0.5 = 25.
        self.assertEqual(n["text"]["en"], "%s: ETH settled at $1,300, under your $1,350. You agreed to buy 0.5 ETH at "
                                          "$1,350, which is $25.00 more than they are worth today · After the premium: "
                                          "-$5.10 · Paradex settles in cash, so you hold the loss in cash, not the ETH; "
                                          "the rest of your collateral is free cash in your Paradex account." % PUT)
        self.assertEqual(n["push"]["en"], "Your ETH option on Paradex has settled")
        self.assertEqual(n["expiresAt"], portfolio._iso((PUT_EXPIRY + portfolio.SETTLED_SPAN_SECONDS) * 1000))
        self.assertIsNone(got["awakeUntil"])
        [(query, _, _)] = world.calls("GET", "/v1/fills")
        self.assertEqual(query["asset_kind"], "OPTION")

    def test_a_bought_call_that_paid_says_what_it_cost_and_netted(self):
        world = World(positions=[])
        world.option_fills = [{"market": CALL, "side": "BUY", "size": "0.2", "price": "50", "fee": "0.05",
                               "fill_type": "FILL"}]
        world.settlements = {CALL: "1700"}
        [n] = self.at(world, PUT_EXPIRY + 3600)["notices"]
        self.assertEqual(n["text"]["en"], "%s: ETH settled at $1,700, past your $1,600: it paid $20.00 into your "
                                          "Paradex account · Against the $10.05 it cost: +$9.95." % CALL)

    def test_no_settlement_price_yet_still_held_or_too_old_tells_nothing(self):
        world = World(positions=[])
        world.option_fills = SOLD_PUT_FILLS
        self.assertEqual(self.at(world, PUT_EXPIRY + 3600)["notices"], [])
        world.settlements = {PUT: "1300"}
        self.assertEqual(self.at(world, PUT_EXPIRY + 4 * 86400)["notices"], [])
        held = World(positions=[w.long_put("0.5", "SHORT", PUT, "40")])
        held.option_fills, held.settlements = SOLD_PUT_FILLS, {PUT: "1300"}
        self.assertEqual(self.at(held, PUT_EXPIRY + 3600)["notices"], [])

    def test_fills_past_the_page_cap_drop_only_the_settled_notices(self):
        world = World(positions=[w.long_put("0.5", "SHORT", LATER, "40")])
        world.option_fills = lambda query: {"results": SOLD_PUT_FILLS, "next": "more"}
        world.settlements = {PUT: "1300"}
        got = self.at(world, market.parse(LATER)["expirySec"] - 3600)
        self.assertEqual([n["key"] for n in got["notices"]], ["expiring:%s" % LATER])
        self.assertEqual(got["status"], "done")

    def test_the_preview_tells_every_open_option_under_a_preview_key(self):
        world = World(positions=[w.long_put("0.5", "SHORT", PUT, "40"), w.long_put("0.5", "SHORT", LATER, "40")])
        got = self.at(world, PUT_EXPIRY - 5 * 86400, {"BEVO_NOTICE_PREVIEW": "1"})
        self.assertEqual(sorted(n["key"] for n in got["notices"]),
                         sorted("preview:expiring:%s" % name for name in (PUT, LATER)))

    def test_a_notice_carries_where_its_option_was_placed_from(self):
        env = {"BEVO_SKILL_DATA_DIR": self.tmp.name, "BEVO_SESSION_ID":
               "agent:main:bevo:duty:12345678-1234-1234-1234-123456789abc"}
        with mock.patch.dict(os.environ, env):
            rail.remember_placed_from(OWNER, PUT, PUT_EXPIRY + 86400)
        world = World(positions=[w.long_put("0.5", "SHORT", PUT, "40")])
        [n] = self.at(world, PUT_EXPIRY - 3600, env)["notices"]
        self.assertEqual(n["placedFrom"], {"dutyId": "12345678-1234-1234-1234-123456789abc"})


@unittest.skipUnless(shutil.which("node"), "needs node")
class PortfolioEmptyEnv(unittest.TestCase):
    def test_runs_in_an_empty_environment_and_leaves_no_files(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        before = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if ".git" not in p.parts)
        env = {"PATH": "/usr/bin:/bin:%s" % os.path.dirname(shutil.which("node")), "HOME": tmp}
        # No network here: an unreachable Paradex is VENUE_DOWN, still one envelope and exit 0.
        code = ("import sys, socket, runpy\n"
                "def no(*a, **k): raise OSError('offline')\n"
                "socket.getaddrinfo = no\n"
                "sys.argv = ['portfolio.py', '--address', '%s']\n"
                "runpy.run_path('%s', run_name='__main__')\n" % (OWNER, SCRIPTS / "portfolio.py"))
        done = subprocess.run([sys.executable, "-c", code], env=env, cwd=str(ROOT), capture_output=True, text=True,
                              timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)["error"]["code"], "VENUE_DOWN")
        after = sorted(p.relative_to(ROOT).as_posix() for p in ROOT.rglob("*") if ".git" not in p.parts)
        self.assertEqual(before, after)


def view(free, orders=(), positions=()):
    return {"exists": True, "freeForNewPutsUsd": free, "openOrders": list(orders), "positions": list(positions)}


class Teardown(unittest.TestCase):
    def run_withdraw(self, views):
        calls = []
        reads = iter(views)
        with mock.patch.object(venue, "_read", lambda address: next(reads)), \
                mock.patch.object(venue, "_helper", lambda address, *argv, **kw: (calls.append(argv), ({}, None))[1]):
            out = venue.withdraw(OTHER_WALLET, True)
        return out, calls

    def test_it_withdraws_with_all_after_cancelling_resting_orders_and_never_sells_an_option(self):
        order = {"orderId": "o-1", "accountId": None, "side": "buy", "size": 1, "filledSize": 0, "instrument": CALL,
                 "limitPricePerUnitUsd": 2}
        pos = {"instrument": PUT, "size": -0.1, "valueUsd": 5}
        out, calls = self.run_withdraw([view(5, orders=[order], positions=[pos]), view(12)])
        self.assertEqual([c[0] for c in calls], ["cancel", "withdraw"])
        self.assertEqual(calls[1][:2], ("withdraw", "--all"))
        self.assertIn(OTHER_WALLET[2:10].lower(), calls[1][-1])
        self.assertEqual(out["kept"][0]["key"], PUT)

    def test_dust_is_kept_and_only_the_pinned_wallet_withdraws(self):
        out, calls = self.run_withdraw([view(0.03), view(0.03)])
        self.assertEqual((calls, out["kept"][0]["reason"]), ([], "below_minimum"))
        with mock.patch.dict(os.environ, {"BEVO_SIGNER_ADDRESS": "0x" + "1" * 40}), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(venue.main(["withdraw", "--address", OTHER_WALLET, "--all", "--json"]), 1)

    def test_an_all_over_layerswaps_maximum_reports_the_rest_for_the_next_run(self):
        calls = []
        answer = {"withdrawn_usdc": "951", "left_usdc": "249.5", "max_usdc": "951"}
        reads = iter([view(1200.5), view(1200.5)])
        with mock.patch.object(venue, "_read", lambda address: next(reads)), \
                mock.patch.object(venue, "_helper", lambda address, *argv, **kw: (calls.append(argv), (answer, None))[1]):
            out = venue.withdraw(OTHER_WALLET, True)
        self.assertEqual([(r["key"], r["valueUsd"]) for r in out["pending"]], [("cash", 951), ("cash-rest", 249.5)])
        self.assertIn("next run", out["pending"][1]["title"])
        self.assertEqual(out["kept"], [])

    def test_an_unreadable_account_is_never_empty(self):
        with mock.patch.object(venue, "_read", mock.Mock(side_effect=rail.Refused("no key"))):
            out = venue.precheck(OTHER_WALLET)
        self.assertFalse(out["readable"])


def bevo_module():
    """The Butler runtime's real bevo.py (with bevo_types.py), from the folder BEVO_PY_DIR names; None
    when it is not set, so the test is skipped outside a checkout of the runtime."""
    folder = os.environ.get("BEVO_PY_DIR")
    if not folder or not (pathlib.Path(folder) / "bevo.py").exists():
        return None
    sys.path.insert(0, folder)
    try:
        import bevo
    finally:
        sys.path.remove(folder)
    return bevo


class Envelope(unittest.TestCase):
    def test_every_answer_reads_as_bevo_py_reads_it(self):
        bevo = bevo_module()
        if bevo is None:
            self.skipTest("BEVO_PY_DIR names no folder holding the runtime's bevo.py")
        cases = [(0, {"ready": False, "waiting_for": "approval", "card_line": "x"}, None, True),
                 (0, {"venue": "paradex", "resting": {"remaining_size": 0.1}, "status": "open"}, None, True),
                 (2, None, "refused: nothing traded", False), (1, None, "error: Paradex down", False),
                 (3, {"filled_size": 0.1}, "anomaly: over the bound", False)]
        for code, out, why, ok in cases:
            text = json.dumps(rail.envelope(code, out, why))
            got = bevo._result(code, text.encode(), (why or "").encode(), timed_out=False, not_started=None)
            self.assertIs(got.ok, ok, (code, out))
            if not ok:
                self.assertEqual(got.code, rail.ERROR_CODES[code])


class Reads(Harness):
    """Every read answers in the envelope too: `ok` on an answer, `{ok: false, error}` on stdout for a
    refusal or a failed read, so a duty's `bevo.run` never reads a healthy answer as unknown."""

    READS = [(["ticker", "--instrument", "NOPE"], 2), (["ticker", "--instrument", PUT], 0),
             (["settlement", "--instrument", PUT], 0), (["markets", "--underlying", "ETH"], 2),
             (["account", "--wallet", "0x12"], 2), (["account"], 0), (["account", "--full"], 0),
             (["quote", "--side", "buy", "--product", "call", "--underlying", "ETH"], 2)]

    def answers(self):
        world = World()
        self.keyed(world)
        for argv, want in self.READS:
            code, out, err = self.run_cli(world, *argv)
            yield argv, want, code, out, err

    def test_each_answer_carries_ok_and_each_refusal_is_on_stdout_too(self):
        for argv, want, code, out, err in self.answers():
            self.assertEqual(code, want, (argv, err))
            self.assertIs(out["ok"], code == 0, argv)
            if code:
                self.assertEqual(out["error"]["code"], rail.ERROR_CODES[code], argv)
                self.assertTrue(out["error"]["message"] and err.strip(), argv)

    def test_a_listing_keeps_one_row_per_line_under_rows(self):
        import quote
        rows = [{"underlying": "BTC", "expiries": ["2026-12-25"]}, {"underlying": "ETH", "expiries": []}]
        text = quote.shown(rail.read_answer(rows))
        self.assertEqual(json.loads(text), {"ok": True, "rows": rows})
        self.assertEqual(len(text.splitlines()), 4)

    def test_an_account_paradex_would_not_show_is_a_failed_read(self):
        world = World()
        self.keyed(world)
        with mock.patch.object(account, "read_paradex", mock.Mock(side_effect=rail.Unreadable("503"))):
            code, out, err = self.run_cli(world, "account")
        self.assertEqual((code, out["ok"], out["error"]["code"], out["available"]), (1, False, "unreadable", False))

    def test_the_reads_read_as_bevo_py_reads_them(self):
        bevo = bevo_module()
        if bevo is None:
            self.skipTest("BEVO_PY_DIR names no folder holding the runtime's bevo.py")
        for argv, _, code, out, err in self.answers():
            got = bevo._result(code, json.dumps(out).encode(), err.encode(), timed_out=False, not_started=None)
            self.assertIs(got.ok, code == 0, argv)


@unittest.skipUnless(shutil.which("node"), "needs node")
class SessionScript(unittest.TestCase):
    """rail._vault against the real session.mjs and tests/dev-signer.mjs's file vault."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = {"PARADEX_TRADE_SIGNER": str(pathlib.Path(__file__).with_name("dev-signer.mjs")),
               "DEV_SIGNER_VAULT": str(pathlib.Path(self.tmp.name) / "vault.json")}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        rail._SESSIONS.clear()
        self.addCleanup(rail._SESSIONS.clear)

    def test_a_key_saved_reads_back_under_paradex_and_nothing_is_printed(self):
        self.assertEqual(rail.load_cred(OWNER), {})
        rail._SESSIONS.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rail.save_cred(OWNER, {"key": "0x1234", "publicKey": "0xab", "account": ACCOUNT, "registeredAt": 5})
            rail._SESSIONS.clear()
            got = rail.load_cred(OWNER)
        self.assertEqual(out.getvalue(), "")
        self.assertEqual((got["key"], got["registeredAt"]), ("0x1234", 5))
        stored = json.loads((pathlib.Path(self.tmp.name) / "vault.json").read_text())
        self.assertEqual(list(stored), ["paradex." + OWNER.lower()])
        self.assertEqual(stored["paradex." + OWNER.lower()]["label"], "Paradex trading key (trading wallet)")

    def test_an_unknown_field_is_refused(self):
        with self.assertRaises(rail.Refused):
            rail._vault("set", OWNER, json.dumps({"secret": "x"}))


class Installed(unittest.TestCase):
    def text(self):
        return {p.relative_to(ROOT).as_posix(): p.read_text()
                for p in [ROOT / "SKILL.md", *sorted((ROOT / "references").rglob("*.md"))]}

    def test_scripts_compile_and_every_named_one_ships(self):
        for path in SCRIPTS.glob("*.py"):
            compile(path.read_text(), str(path), "exec")
        import re
        named = set()
        for body in self.text().values():
            named |= set(re.findall(r"scripts/([a-z_]+\.(?:py|mjs))", body))
        self.assertLessEqual(named, {p.name for p in SCRIPTS.iterdir()})

    def test_the_hub_limits_hold(self):
        files = [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts and "__pycache__" not in p.parts
                 and p.name != ".DS_Store" and not p.name.startswith(".vault")]
        self.assertLessEqual(len(files), 50)
        body = (ROOT / "SKILL.md").read_text().split("---", 2)[2]
        self.assertLessEqual(len(body), 12000)
        for readme in (ROOT / "templates").glob("*/README.md"):
            self.assertLess(len(readme.read_bytes()), 4096, readme)


if __name__ == "__main__":
    unittest.main()
