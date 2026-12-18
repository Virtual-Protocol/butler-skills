"""Offline checks of scripts/aave.py: the address book, every eth_call and AaveKit are stubbed."""
import contextlib
import io
import json
import pathlib
import runpy
import subprocess
import sys
import unittest
from decimal import Decimal as D
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import aavekit  # noqa: E402

SCRIPT = str(pathlib.Path(__file__).resolve().parent.parent / "scripts" / "aave.py")

POOL = "0x" + "a1" * 20
PROVIDER = "0x" + "b2" * 20
USDC = "0x" + "c3" * 20
AUSDC = "0x" + "d4" * 20
OWNER = "0x" + "e5" * 20
MAX_UINT = 2**256 - 1

BOOK = f"""export const POOL_ADDRESSES_PROVIDER = '{PROVIDER}';
export const POOL = '{POOL}';
export const ASSETS = {{
  USDC: {{
    UNDERLYING: '{USDC}',
    A_TOKEN: '{AUSDC}',
  }},
}};
"""

word = lambda n: format(n, "064x")
addr = lambda a: a.lower()[2:].rjust(64, "0")


def config(active=True, frozen=False, paused=False, cap=0):
    return (active << 56) | (frozen << 57) | (paused << 60) | (cap << 116)


class Chain:
    """What the stubbed RPC answers. Amounts are in USDC base units (6 decimals)."""

    def __init__(self, **kw):
        self.wallet = kw.get("wallet", 50_000_000)
        self.earning = kw.get("earning", 20_000_000)
        self.cash = kw.get("cash", 1_000_000_000)
        self.supply = kw.get("supply", 10_000_000_000)
        self.allowance = kw.get("allowance", 0)
        self.config = kw.get("config", config())
        self.provider_pool = kw.get("provider_pool", POOL)
        self.atoken = kw.get("atoken", AUSDC)

    def call(self, to, data):
        to, sel, arg = to.lower(), data[:10], data[10:]
        if (to, sel) == (PROVIDER, "0x026b1d5f"):
            return addr(self.provider_pool)
        if (to, sel) == (POOL, "0x35ea6a75"):
            rate = 5 * 10**25  # 5% a year, in ray
            return "".join(word(w) for w in [self.config, 0, rate, 0, rate, 0, 0, 0]) + addr(self.atoken) + word(0) * 6
        if sel == "0x70a08231":
            who = "0x" + arg[24:64]
            if to == USDC:
                return word(self.cash if who == AUSDC else self.wallet)
            return word(self.earning)
        if (to, sel) == (AUSDC, "0x18160ddd"):
            return word(self.supply)
        if (to, sel) == (USDC, "0xdd62ed3e"):
            return word(self.allowance)
        raise AssertionError(f"unexpected call {to} {data}")


class Automation:
    """A stub `bevo-automation` and `acp`: answers `list` with these duties, records every call and send."""

    def __init__(self, duties=(), fail=(), acp=None):
        self.acp = acp or mock.MagicMock(returncode=0, stdout='{"status": "manual_signing_required", "approvalId": 7}', stderr="")
        self.sent = []
        self.duties = list(duties)
        self.fail = set(fail)
        self.calls = []

    def __call__(self, argv, **kw):
        if argv[0] == "acp":
            self.sent.append(argv)
            if isinstance(self.acp, Exception):
                raise self.acp
            return self.acp
        assert argv[0] == "bevo-automation", argv
        self.calls.append(argv[1:])
        res = mock.MagicMock(returncode=0, stdout="", stderr="")
        if argv[1] in self.fail:
            res.returncode, res.stderr = 1, "%s refused" % argv[1]
        elif argv[1] == "list":
            res.stdout = json.dumps({"duties": self.duties}, indent=2)
        return res


DUTY = "bdf2fcf7-fd35-41a9-9986-b11865da68b9"
KIT_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


HISTORY = [(D("19.5"), "2026-01-01T00:00:00Z")]


def run(chain, *args, automation=None, history=HISTORY, butler=True):
    automation = automation or Automation()
    run.spawned = spawned = []
    position = mock.Mock(side_effect=[history])
    run.position = position

    def urlopen(req, timeout=None):
        if req.data is None:
            body = BOOK
        else:
            params = json.loads(req.data)["params"][0]
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": "0x" + chain.call(params["to"], params["data"])})
        res = mock.MagicMock()
        res.__enter__.return_value.read.return_value = body.encode()
        return res

    stdout = io.StringIO()
    with mock.patch("urllib.request.urlopen", urlopen), mock.patch.object(sys, "argv", [SCRIPT, *args]), \
            mock.patch("subprocess.run", automation), mock.patch.object(aavekit, "history", position), \
            mock.patch("subprocess.Popen", lambda argv, **kw: spawned.append((argv, kw))), \
            mock.patch("shutil.which", lambda name: "/usr/bin/" + name if butler else None):
        with contextlib.redirect_stdout(stdout), contextlib.suppress(SystemExit):
            runpy.run_path(SCRIPT, run_name="__main__")
    return json.loads(stdout.getvalue())


class Arguments(unittest.TestCase):
    def test_refuses_before_any_read(self):
        chain = mock.MagicMock()
        chain.call.side_effect = AssertionError("read the network")
        self.assertEqual(run(chain, "borrow", OWNER), {"error": "bad_command"})
        self.assertEqual(run(chain, "status", "0x1234"), {"error": "bad_address"})
        self.assertEqual(run(chain), {"error": "bad_command"})

    def test_refuses_a_bad_amount(self):
        for amount in ["", "-5", "0", "NaN", "lots"]:
            self.assertEqual(run(Chain(), "supply", OWNER, amount, KEY)["error"], "bad_amount", amount)


class Status(unittest.TestCase):
    def test_reads_the_market_and_the_owner(self):
        s = run(Chain(), "status", OWNER)
        self.assertNotIn("error", s)
        self.assertEqual(s["chain_id"], 8453)
        self.assertEqual((s["pool"], s["usdc"], s["ausdc"]), (POOL, USDC, AUSDC))
        self.assertEqual((s["wallet_usdc"], s["earning_usdc"]), (50.0, 20.0))
        self.assertEqual(s["utilization_pct"], 90.0)
        self.assertAlmostEqual(s["apy_pct"], 5.13, places=2)
        self.assertIsNone(s["cap_room_usdc"])

    def test_refuses_a_pool_the_provider_does_not_point_at(self):
        self.assertEqual(run(Chain(provider_pool=OWNER), "status", OWNER), {"error": "address_mismatch"})

    def test_refuses_an_atoken_the_pool_does_not_name(self):
        self.assertEqual(run(Chain(atoken=OWNER), "status", OWNER), {"error": "address_mismatch"})


class Quote(unittest.TestCase):
    def test_says_what_the_amount_earns_and_what_the_fee_costs(self):
        bot = Automation()
        q = run(Chain(), "quote", OWNER, "10", "0.06", automation=bot)
        self.assertNotIn("error", q)
        self.assertEqual((q["lend_usdc"], q["earning_now_usdc"], q["earning_after_usdc"]), (10.0, 20.0, 30.0))
        self.assertAlmostEqual(q["est_week_usd"], 10 * 5.13 / 100 / 52, places=3)
        self.assertAlmostEqual(q["fee_weeks"], 6.1, places=1)
        self.assertEqual(q["summary"].split("\n"), [
            "- Lending $10.00 at 5.13% (variable) earns about 1.0 cents a week, 4.3 cents a month.",
            "- With the $20.00 already lent, $30.00 would be earning: about 3.0 cents a week, $0.13 a month.",
            "- The $0.06 of fees is about 6.1 weeks (about 1.4 months) of the new $10.00's interest:"
            " that long before the move pays for itself.",
        ])
        self.assertEqual(bot.calls, [])

    def test_a_first_supply_has_no_line_for_what_is_already_lent(self):
        self.assertNotIn("already lent", run(Chain(earning=0), "quote", OWNER, "5")["summary"])
        self.assertIn("already lent", run(Chain(), "quote", OWNER, "5")["summary"])

    def test_no_fee_line_without_a_move(self):
        q = run(Chain(), "quote", OWNER, "10")
        self.assertEqual((q["fee_usd"], q["fee_weeks"]), (0, 0))
        self.assertEqual(len(q["summary"].split("\n")), 2)

    def test_refuses_a_bad_amount_or_fee(self):
        for args in [("0",), ("lots",), ("10", "$0.06"), ("10", "-1")]:
            self.assertEqual(run(Chain(), "quote", OWNER, *args)["error"], "bad_amount", args)


class Split(unittest.TestCase):
    def test_status_says_what_was_put_in_and_what_is_interest(self):
        s = run(Chain(), "status", OWNER)
        self.assertEqual((s["earning_usdc"], s["put_in_usdc"], s["earned_usdc"]), (20.0, 19.5, 0.5))
        self.assertNotIn("split_detail", s)

    def test_a_fresh_supply_has_earned_nothing(self):
        s = run(Chain(), "status", OWNER, history=[(D(20), "2026-01-01T00:00:00Z")])
        self.assertEqual((s["put_in_usdc"], s["earned_usdc"]), (20.0, 0.0))

    def test_no_split_still_answers_the_status_and_says_why(self):
        for history, why in [(aavekit.Unavailable("AaveKit answered 503"), "503"),
                             ([(D(25), "2026-01-01T00:00:00Z")], "does not add up"),
                             ([(D(1), "2026-01-01T00:00:00Z")], "does not add up")]:
            s = run(Chain(), "status", OWNER, history=history)
            self.assertEqual((s["earning_usdc"], s["put_in_usdc"], s["earned_usdc"]), (20.0, None, None))
            self.assertIn(why, s["split_detail"])

    def test_nothing_lent_reads_no_history(self):
        s = run(Chain(earning=0), "status", OWNER)
        self.assertEqual((s["put_in_usdc"], s["earned_usdc"]), (None, None))
        run.position.assert_not_called()

    def test_building_transactions_reads_no_history(self):
        for args in [("supply", OWNER, "1", KEY), ("withdraw", OWNER, "all", KEY), ("quote", OWNER, "1")]:
            self.assertNotIn("earned_usdc", run(Chain(), *args))
            run.position.assert_not_called()


class OldDuty(unittest.TestCase):
    def duty(self, recipe="earn-account@2", id=DUTY):
        return {"id": id, "name": "earn-account-aave", "mode": "code", "recipe": recipe, "state": "live"}

    def test_status_deletes_the_stable_earn_duty(self):
        bot = Automation([{"id": "x", "name": "btc-dca", "recipe": "dca@1"}, self.duty(), self.duty("earn-account@1", "old")])
        s = run(Chain(), "status", OWNER, automation=bot)
        self.assertEqual(s["old_duty"], "removed")
        self.assertEqual(bot.calls, [["list"], ["delete", DUTY], ["delete", "old"]])

    def test_says_nothing_when_there_is_none(self):
        bot = Automation([{"id": "x", "name": "btc-dca", "recipe": "dca@1"}])
        s = run(Chain(), "status", OWNER, automation=bot)
        self.assertNotIn("old_duty", s)
        self.assertEqual(bot.calls, [["list"]])

    def test_says_when_it_could_not_delete_it(self):
        bot = Automation([self.duty()], fail={"delete"})
        self.assertEqual(run(Chain(), "status", OWNER, automation=bot)["old_duty"], "not_removed")

    def test_an_unreadable_duty_list_still_answers_the_status(self):
        s = run(Chain(), "status", OWNER, automation=Automation(fail={"list"}))
        self.assertEqual((s["old_duty"], s["earning_usdc"]), ("unknown", 20.0))

    def test_building_transactions_touches_no_duty(self):
        bot = Automation([self.duty()])
        for args in [("supply", OWNER, "1", KEY), ("withdraw", OWNER, "all", KEY), ("quote", OWNER, "1")]:
            self.assertNotIn("old_duty", run(Chain(), *args, automation=bot))
        self.assertEqual(bot.calls, [])

KEY = "aave-e5e5e5e5-202612171100"


def sent(automation):
    """The one transaction filed: (to, data, key)."""
    (argv,) = automation.sent
    assert argv[:5] == ["acp", "wallet", "send-transaction", "--chain-id", "8453"] and argv[-1] == "--json", argv
    flags = dict(zip(argv[5:-1:2], argv[6:-1:2]))
    return flags["--to"], flags["--data"], flags["--idempotency-key"]


class Supply(unittest.TestCase):
    def test_files_the_exact_approve_first_and_says_the_supply_follows(self):
        acp = Automation()
        s = run(Chain(), "supply", OWNER, "10", KEY, automation=acp)
        self.assertEqual(sent(acp), (USDC, "0x095ea7b3" + addr(POOL) + word(10_000_000), KEY + ":approve"))
        self.assertEqual((s["op"], s["then"], s["amount_usdc"], s["sent"]["approvalId"]), ("approve", "supply", 10.0, 7))

    def test_supplies_for_the_owner_once_the_allowance_covers_it(self):
        acp = Automation()
        s = run(Chain(allowance=10_000_000), "supply", OWNER, "10", KEY, automation=acp)
        self.assertEqual(sent(acp), (POOL, "0x617ba037" + addr(USDC) + word(10_000_000) + addr(OWNER) + word(0), KEY + ":supply"))
        self.assertEqual((s["op"], s["then"]), ("supply", None))

    def test_refusals_file_nothing(self):
        closed = [config(active=False), config(frozen=True), config(paused=True)]
        for chain, amount, error in [(Chain(), "50.01", "not_enough_usdc"), *((Chain(config=c), "1", "market_closed") for c in closed),
                                     (Chain(config=config(cap=10_005)), "6", "supply_cap_reached")]:
            acp = Automation()
            self.assertEqual(run(chain, "supply", OWNER, amount, KEY, automation=acp)["error"], error)
            self.assertEqual(acp.sent, [])

    def test_the_room_left_under_the_cap(self):
        self.assertEqual(run(Chain(config=config(cap=10_005)), "supply", OWNER, "6", KEY)["cap_room_usdc"], 5.0)


class Withdraw(unittest.TestCase):
    def test_withdraws_everything_to_the_owner(self):
        acp = Automation()
        s = run(Chain(), "withdraw", OWNER, "all", KEY, automation=acp)
        self.assertEqual(sent(acp), (POOL, "0x69328dec" + addr(USDC) + word(MAX_UINT) + addr(OWNER), KEY + ":withdraw"))
        self.assertEqual((s["op"], s["then"], s["amount_usdc"]), ("withdraw", None, 20.0))

    def test_refusals_file_nothing(self):
        for chain, amount, error in [(Chain(), "21", "more_than_earning"), (Chain(cash=5_000_000), "6", "not_enough_liquidity"),
                                     (Chain(config=config(paused=True)), "1", "market_paused")]:
            acp = Automation()
            self.assertEqual(run(chain, "withdraw", OWNER, amount, KEY, automation=acp)["error"], error)
            self.assertEqual(acp.sent, [])

    def test_still_withdraws_from_a_frozen_market(self):
        self.assertIn("sent", run(Chain(config=config(frozen=True)), "withdraw", OWNER, "1", KEY))


class Refresh(unittest.TestCase):
    def card(self, **extra):
        return mock.MagicMock(returncode=0, stdout=json.dumps({"status": "manual_signing_required", "approvalId": 7, **extra}), stderr="")

    def test_a_lend_or_withdrawal_card_refreshes_the_row_once_approved(self):
        for chain, args, op in [(Chain(allowance=10_000_000), ("supply", OWNER, "10", KEY), "supply"),
                                (Chain(), ("withdraw", OWNER, "all", KEY), "withdraw")]:
            run(chain, *args, automation=Automation(acp=self.card()))
            (argv, kw), = run.spawned
            self.assertEqual((pathlib.Path(argv[1]).name, argv[2:]), ("refresh.py", [OWNER, KEY + ":" + op]))
            self.assertTrue(kw["start_new_session"])

    def test_no_refresh_for_the_allowance_a_replay_a_sent_transaction_or_off_a_butler(self):
        for chain, card, butler in [(Chain(), self.card(), True),
                                    (Chain(allowance=10_000_000), self.card(replay=True), True),
                                    (Chain(allowance=10_000_000), mock.MagicMock(returncode=0, stdout='{"status": "executed"}', stderr=""), True),
                                    (Chain(allowance=10_000_000), self.card(), False)]:
            run(chain, "supply", OWNER, "10", KEY, automation=Automation(acp=card), butler=butler)
            self.assertEqual(run.spawned, [])


class Send(unittest.TestCase):
    def test_no_calldata_is_ever_printed(self):
        refused = mock.MagicMock(returncode=1, stdout="", stderr="server rejected the request (400)")
        for acp in (None, refused, OSError("no acp"), subprocess.TimeoutExpired(["acp", "--data", "0x69328dec00"], 100)):
            self.assertNotIn("0x69328dec", json.dumps(run(Chain(), "withdraw", OWNER, "all", KEY, automation=Automation(acp=acp))))

    def test_a_send_that_did_not_answer_is_unclear_and_names_its_key(self):
        for acp in (mock.MagicMock(returncode=1, stdout="", stderr="refused"), mock.MagicMock(returncode=0, stdout="?", stderr=""),
                    OSError("no acp"), subprocess.TimeoutExpired("acp", 100)):
            s = run(Chain(), "withdraw", OWNER, "1", KEY, automation=Automation(acp=acp))
            self.assertEqual((s["error"], s["key"]), ("send_unclear", KEY + ":withdraw"))

    def test_nothing_is_sent_without_a_key(self):
        for key in ("", "withdraw", "aave-<KEY>", "aave-x; rm"):
            acp = Automation()
            self.assertEqual(run(Chain(), "withdraw", OWNER, "1", key, automation=acp)["error"], "bad_key", key)
            self.assertEqual(acp.sent, [])


if __name__ == "__main__":
    unittest.main()
