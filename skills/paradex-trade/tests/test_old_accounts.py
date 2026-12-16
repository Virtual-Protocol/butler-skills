"""A Paradex account this skill holds no trading key for (one opened before it, under a key the server
held): the teardown reads, cancels and withdraws under the wallet's own signatures, and a chat acts for a
free Butler wallet with cards filed for that wallet."""
import contextlib
import io
import json
import os
import subprocess
import types
from unittest import mock

from world import ACCOUNT, CALL, PUT, Harness, World, long_put  # noqa: F401
import world as w
import paradex
import rail
import venue

DUTY_KEY = w.OTHER_KEY
DUTY = rail.address_of(DUTY_KEY)
TEARDOWN_ENV = {"BEVO_SIGNER_ADDRESS": DUTY, "BEVO_SIGNER_WALLET_ID": "w-duty", "BEVO_SERVICE_ID": "duty-1"}


def resting(oid="o-9"):
    return {"id": oid, "market": CALL, "side": "BUY", "size": "1", "remaining_size": "1", "price": "2",
            "status": "OPEN", "type": "LIMIT", "instruction": "GTC"}


class Keyless(Harness):
    def setUp(self):
        super().setUp()
        # venue.py makes its process read-only for good (portfolio.read_only), as a script should.
        patch = mock.patch.object(rail, "save_cred", rail.save_cred)
        patch.start()
        self.addCleanup(patch.stop)

    def world(self, **kw):
        world = World(**kw)
        world.auth_wallet = DUTY
        world.hands_free = {True: DUTY_KEY}
        return world

    @contextlib.contextmanager
    def butler(self, world, env=TEARDOWN_ENV):
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired,
                                     DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: None)

        def helper(address, *argv, **kw):
            # As venue._helper: run again while it waits on its own hands-free signature.
            for _ in range(3):
                code, out, err = self.run_cli(world, *argv, "--wallet", address, "--auto-execute")
                if code != 0:
                    return None, (err.strip().splitlines() or ["exit %d" % code])[-1]
                if not out.get("waiting_for"):
                    return out, None
            return None, "the duty's wallet did not sign by itself"

        with mock.patch.dict(os.environ, env), mock.patch.object(rail, "subprocess", fake), \
                mock.patch("urllib.request.urlopen", world.urlopen), mock.patch.object(venue, "_helper", helper):
            yield

    def test_precheck_signs_nothing_and_is_never_empty_for_an_unread_account(self):
        world = self.world(usdc="300")
        with self.butler(world):
            out = venue.precheck(DUTY)
        self.assertTrue(out["readable"])
        self.assertEqual([p["key"] for p in out["positions"]], ["account"])
        self.assertFalse(out["positions"][0]["closable"])
        self.assertEqual(world.filed, [])
        self.assertNotIn("set", [c for c, _ in self.vault.calls])

    def test_the_teardown_reads_cancels_and_withdraws_under_the_wallets_own_signatures(self):
        world = self.world(usdc="300", orders=[resting()], positions=[long_put("0.1")])
        with self.butler(world):
            out = venue.withdraw(DUTY, True)
            after = venue.precheck(DUTY)
        sign_ins = [a for a in world.filed_kind("sign-message") if "Paradex Auth" in a[a.index("--message") + 1]]
        self.assertTrue(sign_ins)
        self.assertTrue(all("--auto-execute" in a for a in world.filed))
        self.assertEqual(world.deleted, ["o-9"])
        self.assertEqual(len(world.invokes), 1)
        self.assertEqual([r["key"] for r in out["pending"]], ["cash"])
        self.assertEqual([(r["key"], r["reason"]) for r in out["kept"]], [(PUT, "not_closable")])
        # No key was made or kept: the vault was only read.
        self.assertNotIn("set", [c for c, _ in self.vault.calls])
        self.assertEqual(world.subkeys, {})
        # The precheck after it answers what the teardown read last, not the unread row.
        self.assertTrue(after["readable"])
        self.assertEqual([p["key"] for p in after["positions"]], [PUT])

    def test_an_emptied_account_reads_empty_and_a_fresh_reading_signs_in_no_more(self):
        world = self.world(usdc="0")
        with self.butler(world):
            first = venue.withdraw(DUTY, True)
            after = venue.precheck(DUTY)
            filed = len(world.filed)
            again = venue.withdraw(DUTY, True)
        self.assertEqual((first["kept"], first["pending"]), ([], []))
        self.assertEqual((after["positions"], after["orders"], after["freeUsd"]), ([], [], 0))
        self.assertEqual(len(world.filed), filed)
        self.assertEqual(again["kept"], [])

    def test_a_reading_goes_stale(self):
        world = self.world(usdc="0")
        clock = [1000.0]
        with self.butler(world):
            venue.withdraw(DUTY, True, now=lambda: clock[0])
            clock[0] += venue.READING_SEC + 1
            out = venue.precheck(DUTY, now=lambda: clock[0])
        self.assertEqual([p["key"] for p in out["positions"]], ["account"])

    def test_on_a_runtime_or_server_without_starknet_signing_the_cash_is_kept_as_refused(self):
        for answer in ("old_runtime", "old_server"):
            with self.subTest(answer):
                world = self.world(usdc="300")
                world.starknet_answer = answer
                with self.butler(world):
                    out = venue.withdraw(DUTY, True)
                self.assertEqual(world.invokes, [])
                [kept] = out["kept"]
                self.assertEqual((kept["key"], kept["reason"]), ("cash", "refused"))
                self.assertIn("cannot withdraw from Paradex yet", kept["title"])

    def test_the_duty_signs_the_withdrawal_at_once_and_sends_it_with_the_skills_own_hash(self):
        world = self.world(usdc="300")
        with self.butler(world):
            out = venue.withdraw(DUTY, True)
        [card] = world.filed_kind("starknet")
        self.assertIn("--auto-execute", card)
        [tx] = world.invokes
        self.assertEqual(int(tx["signature"][2], 16), int(DUTY, 16))
        self.assertEqual([r["key"] for r in out["pending"]], ["cash"])

    def test_outside_its_duty_the_wallet_signs_nothing(self):
        world = self.world(usdc="300")
        env = {k: v for k, v in TEARDOWN_ENV.items() if k != "BEVO_SERVICE_ID"}
        with self.butler(world, env), mock.patch.dict(os.environ, {"BEVO_SERVICE_ID": ""}):
            out = venue.withdraw(DUTY, True)
        self.assertEqual(world.filed, [])
        self.assertEqual([(r["key"], r["reason"]) for r in out["kept"]], [("account", "refused")])

    def test_a_held_key_is_still_used(self):
        world = self.world(usdc="300")
        self.vault.put(DUTY, {"key": hex(w.TRADE_KEY), "publicKey": w.TRADE_PUB, "account": ACCOUNT, "registeredAt": 1})
        world.subkeys[w.TRADE_PUB] = {"name": "butler-skill"}
        with self.butler(world):
            out = venue.withdraw(DUTY, True)
        self.assertFalse([a for a in world.filed_kind("sign-message") if "Paradex Auth" in a[a.index("--message") + 1]])
        self.assertEqual(len(world.invokes), 1)
        self.assertEqual([r["key"] for r in out["pending"]], ["cash"])


FREE = {"walletId": "w-free", "label": "old-options", "address": None, "chainType": "ethereum", "status": "active",
        "boundDutyId": None}


class ChatForAFreeWallet(Harness):
    def world(self, bound=None):
        world = World()
        world.auth_wallet = DUTY
        world.wallets = [{**FREE, "address": DUTY.lower(), "boundDutyId": bound}]
        return world

    def test_every_card_is_filed_for_the_free_wallet_by_its_id(self):
        world = self.world()
        code, out, err = self.run_cli(world, "withdraw", "--all", "--idempotency-key", "k:w", "--wallet", "old-options")
        self.assertEqual(code, 0, err)
        self.assertEqual(out["waiting_for"], "signature")
        self.assertTrue(world.filed)
        for argv in world.filed:
            self.assertEqual(argv[argv.index("--wallet") + 1], "w-free")
            self.assertNotIn("--auto-execute", argv)

    def test_a_runtime_that_cannot_name_the_wallet_files_nothing_and_never_falls_back(self):
        world = self.world()
        world.wallet_option_unknown = True
        code, out, err = self.run_cli(world, "withdraw", "--all", "--idempotency-key", "k:w", "--wallet", "old-options")
        self.assertEqual(code, 2)
        self.assertIn("cannot sign for that wallet yet", err)
        self.assertEqual(world.filed, [])
        self.assertEqual(len(world.reading_refused), 1)

    def test_a_duty_wallet_is_refused_and_told_how_its_money_comes_home(self):
        world = self.world(bound="duty-7")
        for argv in (["withdraw", "--all", "--idempotency-key", "k:w"], ["orders"],
                     ["cancel", "--order-id", "o-1", "--idempotency-key", "k:c"]):
            code, out, err = self.run_cli(world, *argv, "--wallet", "old-options")
            self.assertEqual(code, 2, argv)
            self.assertIn("its teardown brings the money home", err)
            self.assertNotIn("acp options", err)
        self.assertEqual(world.filed, [])

    def test_money_only_comes_out_of_a_free_wallet(self):
        world = self.world()
        for argv in (["deposit", "--amount", "20", "--idempotency-key", "k:d"],
                     ["buy", "--instrument", CALL, "--size", "0.2", "--max-cost", "11", "--idempotency-key", "k:b"]):
            code, out, err = self.run_cli(world, *argv, "--wallet", "old-options")
            self.assertEqual(code, 2, argv)
        self.assertEqual(world.filed + world.trades, [])

    def test_an_unknown_wallet_is_refused(self):
        world = self.world()
        code, out, err = self.run_cli(world, "withdraw", "--all", "--idempotency-key", "k:w", "--wallet", "nope")
        self.assertEqual(code, 2)
        self.assertEqual(world.filed, [])
