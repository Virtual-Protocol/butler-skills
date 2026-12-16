import io
import json
import math
import os
import pathlib
import re
import sys
import tokenize
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
FOLDER = ROOT / "templates" / "variational-open"
DUTY = FOLDER / "duty.py"
RECIPE = json.loads((FOLDER / "recipe.json").read_text())
SERVICE = "0b6f6a51-8a7e-4c39-9a2c-9d1c1f6f0c11"
WALLET = "7d3c2b1a-0000-4000-8000-000000000001"
KEY_RE = re.compile(r"^[A-Za-z0-9:_.\-]{1,128}$")
SENDS = {"account", "signup", "deposit", "open"}
NEVER = {"points", "withdraw", "limit", "reverse", "margin", "tpsl", "cancel", "close"}
TICK_S = 300
NO_ACCOUNT = "Butler's wallet has no Variational account yet"


class Done(SystemExit):
    pass


class BevoError(Exception):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class Result:
    def __init__(self, ok=True, code=None, message=None):
        self.ok, self.code, self.message = ok, code, message


class Clock:
    def __init__(self, at=1_800_000_000.0):
        self.at = at

    def now(self):
        return self.at


def price_text(value):
    return "${:,.2f}".format(value)


def money(value):
    value = round(float(value), 6)
    return str(int(value)) if value == int(value) else repr(value)


class Variational:
    def __init__(self, clock, base=5.0, arb=0.0, signed_up=False, balance=0.0, fee="0.1", price=3000.0,
                 smallest_usd="3", status="open", signup_works=True, terms_due=False):
        self.clock = clock
        self.base, self.arb, self.signed_up, self.balance = base, arb, signed_up, balance
        self.fee, self.price, self.smallest_usd, self.market_status = fee, price, smallest_usd, status
        self.signup_works, self.terms_due = signup_works, terms_due
        self.position = None
        self.ledger, self.calls, self.status_asks, self.script = {}, [], [], {}
        self.trades, self.bridges, self.bridge_script = {}, [], []
        self.bridge_out = 4.476661

    def site(self, action, args, key):
        self.calls.append({"action": action, "args": dict(args), "key": key, "at": self.clock.now()})
        if key in self.ledger:
            return dict(self.ledger[key])
        planned = self.script.get(action)
        if planned:
            got = planned.pop(0)
            if isinstance(got, str):
                raise BevoError("site variational %s refused: %s: no" % (action, got), code=got)
            if callable(got):
                got = got(action, args, key)
            if got is not None:
                return dict(got)
        answer = getattr(self, "do_" + action)(args)
        self.ledger[key] = answer
        return dict(answer)

    def site_status(self, key):
        self.status_asks.append(key)
        return dict(self.ledger.get(key) or {"status": "not_found"})

    def market_text(self):
        qty = "0.001"
        return {
            "open": "open for trading; smallest long %s ETH (about $%s), smallest short %s ETH (about $%s); "
                    "takes at most about $50,000.00 more long and about $50,000.00 more short now, at the market's 1x"
                    % (qty, self.smallest_usd, qty, self.smallest_usd),
            "close-only": "close-only: a position there can be closed, not opened",
            "closed": "closed for trading right now: nothing can be opened or closed there until it reopens",
            "not listed": "not a market on Variational",
        }[self.market_status]

    def facts(self):
        out = {
            "Balance": "%s USDC" % money(self.balance),
            "Unrealized PnL": "0 USDC",
            "Withdrawable": "%s USDC" % money(self.balance),
            "Transfer fee": "%s USDC per deposit or withdrawal" % self.fee,
        }
        if self.position:
            p = self.position
            out["Position ETH"] = ", ".join([
                "%s %s" % (p["side"], p["size"]),
                "entry %s" % price_text(p["entry"]),
                "mark %s" % price_text(self.price),
                "value %s" % price_text(p["size"] * self.price),
                "PnL $0.00",
                "liquidation none given by Variational",
                "cross (shares the account balance), 1x",
                "no take profit",
                "no stop loss",
            ])
        else:
            out["Positions"] = "none"
        out["Market ETH"] = self.market_text()
        if self.terms_due:
            out["Airdrop terms"] = ("required, not signed: accept by 2026-12-31 or this wallet's $VAR airdrop is lost; "
                                    "Butler cannot sign them yet and the owner has been told")
        return out

    def do_signup(self, args):
        if self.signup_works:
            self.signed_up = True
        return {"status": "done", "summary": "Variational is set up for Butler's wallet."}

    def do_account(self, args):
        if not self.signed_up:
            return {"status": "done", "summary": NO_ACCOUNT, "facts": {"Account": "none yet"}}
        return {"status": "done", "summary": "Butler's Variational account", "facts": self.facts()}

    def do_deposit(self, args):
        amount = float(args["amount"])
        if amount > self.arb + 1e-9:
            return {"status": "not_done", "summary": "deposit not done: more than the wallet holds"}
        self.arb = round(self.arb - amount, 6)
        self.balance = round(self.balance + amount - float(self.fee), 6)
        return {"status": "done", "summary": "Deposited", "data": {"op": "deposit", "amountUsd": amount}}

    def do_open(self, args):
        if self.market_status != "open":
            return {"status": "not_done", "summary": "open stopped: ETH is closed for trading right now (closed)"}
        usd = float(args["usd"])
        qty = math.floor(usd / self.price * 10000) / 10000
        if usd < float(self.smallest_usd):
            return {"status": "not_done",
                    "summary": "open stopped: %s ETH is below Omni's minimum order of 0.001" % qty}
        self.position = {"side": args["side"], "size": qty, "entry": self.price}
        return {"status": "done", "summary": "Opened", "data": {
            "op": "open", "market": "ETH", "side": args["side"], "filledSize": qty, "fillPriceUsd": self.price,
            "quotedPriceUsd": self.price, "notionalUsd": round(qty * self.price, 2), "feeUsd": 0.002}}

    def bridge(self, argv, key):
        self.bridges.append({"argv": argv, "at": self.clock.now()})
        if key in self.trades:
            return Result(True)
        planned = self.bridge_script.pop(0) if self.bridge_script else None
        if planned == "lost":
            return Result(None, "TIMEOUT", "no answer")
        if planned == "refused":
            self.trades[key] = "refused"
            return Result(False, "REFUSED", "refused")
        self.trades[key] = "executed"
        self.base = 0.0
        self.arb = round(self.arb + self.bridge_out, 6)
        return Result(True)


class FakeBevo(types.ModuleType):
    def __init__(self, var, clock, ticks, state, tick_s=TICK_S):
        super().__init__("bevo")
        self.tick_s = tick_s
        self.SERVICE_ID = SERVICE
        self.BevoError = BevoError
        self.SITE_PENDING = frozenset({"pending_approval", "queued", "running"})
        self.var, self.clock, self.n_ticks, self.state = var, clock, ticks, state
        self.notes, self.statuses, self.fails, self.logs, self.dones, self.reads = [], [], [], [], [], []
        self.unsaved = []

    def key(self, *parts):
        assert parts and all(p is not None and str(p) != "" for p in parts), parts
        return re.sub(r"[^A-Za-z0-9:_.\-]", "-", ":".join(str(p) for p in parts))

    def site(self, name, action, args, idempotency_key=None):
        assert name == "variational", name
        assert idempotency_key and KEY_RE.match(idempotency_key), idempotency_key
        assert all(isinstance(v, str) for v in args.values()), args
        if (self.state.get("pending") or {}).get("key") != idempotency_key:
            self.unsaved.append(idempotency_key)
        return self.var.site(action, args, idempotency_key)

    def site_status(self, key):
        return self.var.site_status(key)

    def run(self, argv, timeout=300):
        assert argv[:2] == ["acp", "trade"], argv
        key = argv[argv.index("--idempotency-key") + 1]
        if (self.state.get("bridge") or {}).get("key") != key:
            self.unsaved.append(key)
        return self.var.bridge(argv, key)

    def settled(self, key, route=None, wait=0, again=False):
        fate = self.var.trades.get(key)
        if fate == "executed":
            return "executed"
        if fate == "refused":
            return "dropped"
        return "unknown"

    def exec_status(self, key, route="trade"):
        return {"state": "executed" if key in self.var.trades else "not_found"}

    def failure(self, key, route=None):
        return "the trade was refused" if self.var.trades.get(key) == "refused" else None

    def read(self, path, params=None):
        self.reads.append((path, dict(params or {})))
        assert path == "/wallets", path
        balances = [{"chainId": 8453, "symbol": "USDC", "amount": str(self.var.base)},
                    {"chainId": 42161, "symbol": "USDC", "amount": str(self.var.arb)}]
        return {"wallets": [
            {"walletId": "other", "boundDutyId": None, "chainType": "ethereum", "status": "active", "balances": []},
            {"walletId": WALLET, "boundDutyId": SERVICE, "chainType": "ethereum", "status": "active",
             "balances": [b for b in balances if float(b["amount"]) > 0]},
        ]}

    def ticks(self):
        for _ in range(self.n_ticks):
            self.clock.at += self.tick_s
            yield object()

    def status(self, next, last=None, next_at=None, **values):
        self.statuses.append((next, values))

    def notify(self, text, quiet=False, push=None, **values):
        self.notes.append((text, values))

    def fail(self, reason):
        self.fails.append(reason)

    def log(self, message):
        self.logs.append(message)

    def done(self, summary=None, **values):
        self.dones.append((summary, values))
        raise Done(0)


PARAMS = {"MARKET": "ETH", "SIDE": "long", "LEVERAGE": 1}


def run(var, clock, ticks=12, params=None, state=None, raw_params=None, tick_s=TICK_S):
    fake = FakeBevo(var, clock, ticks, state if state is not None else {}, tick_s)
    old_bevo, saved = sys.modules.get("bevo"), os.environ.get("PARAMS")
    sys.modules["bevo"] = fake
    os.environ["PARAMS"] = json.dumps(raw_params if raw_params is not None else {**PARAMS, **(params or {})})
    try:
        with mock.patch("time.time", clock.now):
            exec(compile(DUTY.read_text(), str(DUTY), "exec"), {"__name__": "__main__"})
    except Done:
        pass
    finally:
        if saved is None:
            os.environ.pop("PARAMS", None)
        else:
            os.environ["PARAMS"] = saved
        if old_bevo is None:
            sys.modules.pop("bevo", None)
        else:
            sys.modules["bevo"] = old_bevo
    return fake


def calls(var, action):
    return [c for c in var.calls if c["action"] == action]


def opt(argv, name):
    return argv[argv.index(name) + 1]


def k(*parts):
    return ":".join(["vo", SERVICE] + [str(p) for p in parts])


def timeline(var):
    events = [(c["at"], 0, c["action"]) for c in var.calls] + [(b["at"], 0, "bridge") for b in var.bridges]
    return [name for _, _, name in sorted(events, key=lambda e: e[0])]


def open_state(**extra):
    return {"phase": "open", "size": 3.93, "fee": "0.1", "smallest": 3.0, "account": True, "prechecked": True,
            "deposited": True, **extra}


def open_var(clock, **kw):
    return Variational(clock, base=0.0, signed_up=True, balance=4.37, **kw)


class VariationalOpenTest(unittest.TestCase):
    def assertClean(self, var, fake):
        self.assertEqual({c["action"] for c in var.calls} & NEVER, set())
        self.assertEqual(fake.unsaved, [])

    def test_01_no_account_signs_up_then_bridges_deposits_and_opens(self):
        clock = Clock()
        var = Variational(clock)
        fake = run(var, clock)
        self.assertEqual(timeline(var), ["account", "signup", "account", "bridge", "deposit", "account", "open"])
        signup, bridge = calls(var, "signup")[0], var.bridges[0]
        self.assertGreater(bridge["at"], signup["at"])
        self.assertGreater(bridge["at"], calls(var, "account")[1]["at"])
        argv = bridge["argv"]
        self.assertEqual([opt(argv, f) for f in ("--token-in", "--token-out", "--chain-in", "--chain-out", "--wallet",
                                                 "--idempotency-key", "--amount-in")],
                         ["usdc", "usdc", "8453", "42161", WALLET, k("bridge", 0), "5"])
        self.assertEqual(calls(var, "deposit")[0]["args"], {"amount": "4.47", "fee": "0.1"})
        self.assertEqual(calls(var, "open")[0]["args"], {"market": "ETH", "usd": "3.93", "side": "long", "leverage": "1"})
        self.assertEqual([n for n, _ in fake.notes], ["deposited"])
        self.assertEqual(fake.dones, [("opened", {"side": "long", "market": "ETH", "size": 3.93, "price": 3000.0,
                                                  "leverage": 1})])
        self.assertEqual(fake.fails, [])
        self.assertClean(var, fake)

    def test_02_an_existing_account_is_never_signed_up(self):
        clock = Clock()
        var = Variational(clock, signed_up=True, terms_due=True)
        fake = run(var, clock)
        self.assertEqual(timeline(var), ["account", "bridge", "deposit", "account", "open"])
        self.assertEqual(calls(var, "signup"), [])
        self.assertEqual(fake.dones[-1][0], "opened")
        self.assertClean(var, fake)

    def test_03_a_first_read_not_done_is_read_again_with_a_new_key(self):
        clock = Clock()
        var = Variational(clock)
        var.script["account"] = [{"status": "not_done", "summary": "could not read Variational: timeout"}]
        fake = run(var, clock, ticks=1)
        self.assertEqual([c["key"] for c in calls(var, "account")], [k("read", 0), k("read", 1)])
        self.assertEqual((fake.fails, fake.dones, var.bridges, calls(var, "signup")), ([], [], [], []))

        clock = Clock()
        var = Variational(clock)
        var.script["account"] = [{"status": "not_done", "summary": "could not read Variational: timeout"}] * 5
        fake = run(var, clock, ticks=5)
        self.assertEqual(len(calls(var, "account")), 6)
        self.assertEqual(fake.fails, [])
        self.assertEqual(calls(var, "signup"), [])

        clock = Clock()
        var = Variational(clock)
        var.script["account"] = [{"status": "unknown", "summary": "the result is unclear"}] * 6
        fake = run(var, clock, ticks=5)
        self.assertEqual(len(calls(var, "account")), 6)
        self.assertEqual(len(fake.fails), 1)
        self.assertEqual((fake.dones, var.bridges, calls(var, "signup")), ([], [], []))

    def test_04_still_none_yet_after_signup_never_bridges_and_stops_after_three(self):
        clock = Clock()
        var = Variational(clock, signup_works=False)
        fake = run(var, clock, ticks=30)
        self.assertEqual(timeline(var), ["account", "signup"] * 3 + ["account"])
        self.assertEqual([c["key"] for c in calls(var, "signup")], [k("signup", n) for n in range(3)])
        self.assertEqual(var.bridges, [])
        self.assertEqual(fake.reads, [])
        self.assertEqual(fake.dones[-1][0], "setup_failed")
        self.assertIn("did not set up", fake.dones[-1][1]["why"])

    def test_05_the_fee_is_sent_as_read_and_an_unreadable_fee_stops_before_money_moves(self):
        clock = Clock()
        var = Variational(clock, signed_up=True, fee="0.25")
        run(var, clock)
        self.assertEqual(calls(var, "deposit")[0]["args"]["fee"], "0.25")

        clock = Clock()
        var = Variational(clock, signed_up=True, fee="unknown")
        fake = run(var, clock, ticks=40)
        self.assertEqual((calls(var, "deposit"), var.bridges), ([], []))
        self.assertEqual(len(calls(var, "account")), 3)
        reads = [c["at"] for c in calls(var, "account")]
        self.assertGreaterEqual(reads[1] - reads[0], 1800)
        self.assertEqual(fake.dones[-1][0], "setup_failed")
        self.assertIn("transfer fee", fake.dones[-1][1]["why"])

    def test_06_arbitrum_usdc_is_rounded_down_to_the_cent(self):
        clock = Clock()
        var = Variational(clock, base=0.0, arb=4.476661, signed_up=True)
        fake = run(var, clock)
        self.assertEqual(var.bridges, [])
        self.assertEqual(calls(var, "deposit")[0]["args"]["amount"], "4.47")
        self.assertEqual(fake.dones[-1][0], "opened")

    def test_07_every_key_is_in_state_before_it_is_sent(self):
        clock = Clock()
        var = Variational(clock)
        var.script["deposit"] = [{"status": "queued"}]
        fake = run(var, clock, ticks=4)
        self.assertEqual(len(calls(var, "deposit")), 1)
        self.assertEqual(fake.state["pending"]["key"], k("deposit", 0))
        self.assertEqual(fake.unsaved, [])
        self.assertEqual(len(var.bridges), 1)

    def test_08_an_unknown_deposit_is_never_sent_again(self):
        clock = Clock()
        var = Variational(clock, signed_up=True)

        def landed(action, args, key):
            var.ledger[key] = {"status": "unknown", "summary": "the result is unclear"}
            var.do_deposit(args)
            return var.ledger[key]
        var.script["deposit"] = [landed]
        fake = run(var, clock, ticks=12)
        self.assertEqual(len(calls(var, "deposit")), 1)
        self.assertEqual(calls(var, "open")[0]["args"]["usd"], "3.93")
        self.assertEqual(fake.dones[-1][0], "opened")

        clock = Clock()
        var = Variational(clock, signed_up=True)
        var.script["deposit"] = [{"status": "unknown", "summary": "the result is unclear"}]
        fake = run(var, clock, ticks=40)
        self.assertEqual(len(calls(var, "deposit")), 1)
        self.assertEqual(calls(var, "open"), [])
        self.assertEqual(fake.dones[-1][0], "setup_failed")
        self.assertIn("after an hour", fake.dones[-1][1]["why"])
        deposit_at = calls(var, "deposit")[0]["at"]
        self.assertGreaterEqual(fake.clock.now() - deposit_at, 3600)
        self.assertLessEqual(len(calls(var, "account")), 8)

    def test_09_size_is_ninety_percent_of_the_balance_unless_size_usd_is_set(self):
        clock = Clock()
        var = Variational(clock, base=0.0, arb=4.97, signed_up=True)
        run(var, clock)
        self.assertEqual(var.balance, 4.87)
        self.assertEqual(calls(var, "open")[0]["args"]["usd"], "4.38")

        clock = Clock()
        var = Variational(clock, base=0.0, arb=4.97, signed_up=True)
        run(var, clock, params={"LEVERAGE": 2})
        self.assertEqual(calls(var, "open")[0]["args"], {"market": "ETH", "usd": "8.76", "side": "long", "leverage": "2"})

        clock = Clock()
        var = Variational(clock, base=0.0, arb=4.97, signed_up=True)
        fake = run(var, clock, params={"SIZE_USD": 4, "SIDE": "short"})
        self.assertEqual(calls(var, "open")[0]["args"], {"market": "ETH", "usd": "4", "side": "short", "leverage": "1"})
        self.assertEqual(fake.dones[-1][1]["size"], 4)

    def test_10_an_unknown_open_is_read_before_any_new_key(self):
        clock = Clock()
        var = open_var(clock)

        def landed(action, args, key):
            var.ledger[key] = {"status": "unknown", "summary": "the result is unclear"}
            var.do_open(args)
            return var.ledger[key]
        var.script["open"] = [landed]
        fake = run(var, clock, ticks=4, state=open_state())
        self.assertEqual(len(calls(var, "open")), 1)
        self.assertEqual(len(calls(var, "account")), 1)
        self.assertEqual(fake.dones[-1], ("opened", {"side": "long", "market": "ETH", "size": 3.93, "price": 3000.0,
                                                    "leverage": 1}))

        clock = Clock()
        var = open_var(clock)
        var.script["open"] = [{"status": "unknown", "summary": "the result is unclear"}]
        fake = run(var, clock, ticks=4, state=open_state())
        self.assertEqual([c["key"] for c in calls(var, "open")], [k("open", 0), k("open", 1)])
        self.assertEqual(len(calls(var, "account")), 1)
        self.assertEqual(fake.dones[-1][0], "opened")

    def test_11_not_listed_or_too_small_stops_before_any_money_moves(self):
        for kw, params, note in (({"status": "not listed"}, {}, "bad_market"),
                                 ({"smallest_usd": "10"}, {}, "too_small"),
                                 ({}, {"SIZE_USD": 2}, "too_small"),
                                 ({}, {"SIZE_USD": 50}, "too_big")):
            clock = Clock()
            var = Variational(clock, smallest_usd=kw.get("smallest_usd", "3"), status=kw.get("status", "open"))
            fake = run(var, clock, params=params)
            self.assertEqual(var.bridges, [], note)
            self.assertEqual(calls(var, "deposit"), [], note)
            self.assertEqual(fake.dones[-1][0], note)

        clock = Clock()
        var = Variational(clock, signed_up=True, status="closed")
        fake = run(var, clock, ticks=13)
        reads = [c["at"] for c in calls(var, "account")]
        self.assertEqual(len(reads), 2)
        self.assertGreaterEqual(reads[1] - reads[0], 3600)
        self.assertIn("market_closed", [s for s, _ in fake.statuses])
        self.assertEqual((var.bridges, fake.dones), ([], []))

    def test_12_never_calls_an_action_outside_read_signup_deposit_open(self):
        scenarios = [
            Variational(Clock()),
            Variational(Clock(), signed_up=True),
            Variational(Clock(), signup_works=False),
            Variational(Clock(), signed_up=True, fee="unknown"),
            Variational(Clock(), status="closed"),
        ]
        for var in scenarios:
            fake = run(var, var.clock, ticks=40)
            self.assertEqual({c["action"] for c in var.calls} - SENDS, set())
            self.assertClean(var, fake)
        code = DUTY.read_text()
        for action in NEVER:
            self.assertNotIn('"%s"' % action, code)

    def test_13_every_key_fits_the_grammar_and_starts_with_vo(self):
        clock = Clock()
        var = Variational(clock)
        var.script["account"] = [{"status": "not_done", "summary": "could not read Variational: timeout"}]
        var.script["open"] = [{"status": "unknown"}]
        fake = run(var, clock, ticks=20)
        keys = [c["key"] for c in var.calls] + [opt(b["argv"], "--idempotency-key") for b in var.bridges]
        self.assertTrue(all(KEY_RE.match(x) and len(x) <= 128 and x.startswith("vo:") for x in keys), keys)
        reads = [c["key"] for c in calls(var, "account")]
        self.assertEqual(len(reads), len(set(reads)))
        self.assertEqual(fake.dones[-1][0], "opened")

    def test_14_at_most_one_send_a_tick(self):
        def slow(var, name):
            def answer(action, args, key):
                var.ledger[key] = getattr(var, "do_" + name)(args)
                return {"status": "queued"}
            return answer

        for queued in ((), ("account", "signup", "deposit", "open")):
            clock = Clock()
            var = Variational(clock)
            for name in queued:
                var.script[name] = [slow(var, name)]
            fake = run(var, clock, ticks=20)
            times = [c["at"] for c in var.calls] + [b["at"] for b in var.bridges]
            self.assertEqual(len(times), len(set(times)), timeline(var))
            self.assertEqual(fake.dones[-1][0], "opened")
            if queued:
                self.assertEqual(len(var.status_asks), 4)

    def test_15_each_refusal_code(self):
        clock = Clock()
        var = open_var(clock)
        var.script["open"] = ["VARIATIONAL_DUTY_BROWSER_RESERVE"]
        fake = run(var, clock, ticks=13, state=open_state())
        opens = calls(var, "open")
        self.assertEqual([c["key"] for c in opens], [k("open", 0), k("open", 0)])
        self.assertGreaterEqual(opens[1]["at"] - opens[0]["at"], 3600)
        self.assertIn("browser_limit", [s for s, _ in fake.statuses])
        self.assertEqual(fake.fails, [])

        clock = Clock()
        var = open_var(clock)
        var.script["deposit"] = ["SITE_BROWSER_BUDGET"]
        fake = run(var, clock, ticks=13, state=open_state(phase="deposit", deposit_amount=4.47, deposited=None),)
        deposits = calls(var, "deposit")
        self.assertEqual([c["key"] for c in deposits], [k("deposit", 0), k("deposit", 0)])
        self.assertGreaterEqual(deposits[1]["at"] - deposits[0]["at"], 3600)

        for code in ("SITE_RUN_IN_PROGRESS", "SITE_WITHDRAWAL_LANDING", "SITE_BROWSER_UNAVAILABLE",
                     "VARIATIONAL_DUTY_NOT_RUNNING"):
            clock = Clock()
            var = open_var(clock)
            var.script["open"] = [code]
            fake = run(var, clock, ticks=1, state=open_state())
            self.assertEqual([c["key"] for c in calls(var, "open")], [k("open", 0), k("open", 0)], code)
            self.assertEqual((fake.dones[-1][0], fake.fails), ("opened", []), code)

        for code, note in (("VARIATIONAL_DUTY_NOT_AUTO", "needs_auto"), ("SITE_DUTY_NOT_ALLOWED", "needs_own_wallet"),
                           ("SITE_BAD_ARGS", "bad_settings")):
            for action, state in (("open", open_state()), ("signup", {"phase": "signup"})):
                clock = Clock()
                var = open_var(clock)
                var.script[action] = [code]
                fake = run(var, clock, ticks=2, state=state)
                self.assertEqual(len(fake.dones), 1)
                self.assertEqual(fake.dones[0][0], note)
                self.assertIsNone(fake.state["pending"])
                self.assertEqual(len(calls(var, action)), 1)

        clock = Clock()
        var = open_var(clock)
        var.script["open"] = [{"status": "not_done", "summary": "open stopped: Variational turned the order down"}] * 3
        fake = run(var, clock, ticks=5, state=open_state())
        self.assertEqual([c["key"] for c in calls(var, "open")], [k("open", n) for n in range(3)])
        self.assertEqual(fake.dones[-1][0], "open_failed")
        self.assertIn("turned the order down", fake.dones[-1][1]["why"])

        clock = Clock()
        var = open_var(clock, smallest_usd="4.5")
        fake = run(var, clock, ticks=2, state=open_state())
        self.assertEqual(len(calls(var, "open")), 1)
        self.assertEqual(fake.dones[-1][0], "too_small")

    def test_16_recipe_matches_the_code(self):
        code = DUTY.read_text()
        used_status = set(re.findall(r'bevo\.status\("(\w+)"', code))
        used_notes = set(re.findall(r'bevo\.(?:done|notify)\("(\w+)"', code))
        self.assertEqual(used_status, set(RECIPE["status"]))
        self.assertEqual(used_notes, set(RECIPE["notes"]))
        self.assertEqual(set(re.findall(r'PARAMS\.get\("(\w+)"\)', code)), set(RECIPE["params"]["properties"]))
        self.assertEqual(RECIPE["params"]["required"], ["MARKET", "SIDE"])
        self.assertNotIn("version", RECIPE)
        self.assertEqual(RECIPE["id"], FOLDER.name)
        self.assertEqual({key.split(":")[2] for key in RECIPE["keys"]},
                         set(re.findall(r'site_call\("(\w+)"', code)) | {"bridge"})
        for field in ("status", "notes"):
            self.assertLess(len(json.dumps(RECIPE[field], separators=(",", ":"))), 1024, field)
        for state, line in RECIPE["status"].items():
            filled = re.sub(r"\{(\w+)\}", lambda m: "in 59 min" if m.group(1) == "next" else "12345", line)
            self.assertLessEqual(len(filled), 46, state)
        skill = (ROOT / "SKILL.md").read_text()
        meta = json.loads(re.search(r"^metadata: (\{.*\})$", skill, re.M).group(1))
        self.assertEqual(meta["butler"]["templates"], ["variational-open"])
        self.assertNotIn("variational-farm", skill)
        tokens = tokenize.generate_tokens(io.StringIO(code).readline)
        self.assertEqual([t.string for t in tokens if t.type == tokenize.COMMENT], [])
        self.assertNotIn('"""', code)

    def test_17_bad_settings_stop_once_with_the_reason(self):
        for params, words in (({"SIDE": "both"}, "SIDE"), ({"LEVERAGE": 6}, "LEVERAGE"),
                              ({"SIZE_USD": 0.5}, "SIZE_USD"), ({"MARKET": "ETH/USD"}, "MARKET")):
            clock = Clock()
            var = Variational(clock)
            fake = run(var, clock, ticks=3, params=params)
            self.assertEqual(len(fake.dones), 1)
            self.assertEqual(fake.dones[0][0], "bad_settings")
            self.assertIn(words, fake.dones[0][1]["why"])
            self.assertEqual((var.calls, var.bridges), ([], []))
        clock = Clock()
        var = Variational(clock)
        fake = run(var, clock, ticks=3, raw_params={"SIDE": "long"})
        self.assertEqual(fake.dones[0][0], "bad_settings")
        self.assertEqual(var.calls, [])

    def test_18_a_dropped_bridge_is_filed_again_and_three_drops_stop(self):
        clock = Clock()
        var = Variational(clock, signed_up=True)
        var.bridge_script = ["refused", "refused", "refused"]
        fake = run(var, clock, ticks=20)
        keys = [opt(b["argv"], "--idempotency-key") for b in var.bridges]
        self.assertEqual(keys, [k("bridge", n) for n in range(3)])
        self.assertEqual(calls(var, "deposit"), [])
        self.assertEqual(fake.dones[-1][0], "setup_failed")

        clock = Clock()
        var = Variational(clock, signed_up=True)
        var.bridge_script = ["lost"]
        fake = run(var, clock, ticks=12)
        keys = [opt(b["argv"], "--idempotency-key") for b in var.bridges]
        self.assertEqual(keys, [k("bridge", 0), k("bridge", 0)])
        self.assertEqual(fake.dones[-1][0], "opened")

    def test_19_size_usd_is_capped_by_what_the_deposit_can_carry(self):
        clock = Clock()
        var = Variational(clock, base=5.0, signed_up=True)
        fake = run(var, clock, params={"SIZE_USD": 5})
        self.assertEqual((var.bridges, calls(var, "deposit"), calls(var, "open")), ([], [], []))
        self.assertEqual(fake.dones, [("too_big", {"size": 5, "funds": 5.0, "leverage": 1})])

        clock = Clock()
        var = Variational(clock, base=5.0, signed_up=True)
        fake = run(var, clock, params={"SIZE_USD": 4.41})
        self.assertEqual((len(var.bridges), len(calls(var, "deposit")), calls(var, "open")), (1, 1, []))
        self.assertEqual(fake.dones[-1], ("too_big", {"size": 4.41, "funds": 4.37, "leverage": 1}))

        clock = Clock()
        var = Variational(clock, base=5.0, signed_up=True)
        fake = run(var, clock, params={"SIZE_USD": 3.93})
        self.assertEqual(calls(var, "open")[0]["args"]["usd"], "3.93")
        self.assertEqual(fake.dones[-1][0], "opened")

        clock = Clock()
        var = open_var(clock)
        state = open_state(phase="size", size=None)
        fake = run(var, clock, ticks=3, params={"SIZE_USD": 4}, state=state)
        self.assertEqual(calls(var, "open"), [])
        self.assertEqual(len(calls(var, "account")), 1)
        self.assertEqual(fake.dones, [("too_big", {"size": 4, "funds": 4.37, "leverage": 1})])

    def test_20_an_open_unclear_twice_with_no_position_stops(self):
        clock = Clock()
        var = open_var(clock)
        var.script["open"] = [{"status": "unknown", "summary": "the result is unclear"}] * 2
        fake = run(var, clock, ticks=10, state=open_state())
        self.assertEqual([c["key"] for c in calls(var, "open")], [k("open", 0), k("open", 1)])
        self.assertEqual(len(calls(var, "account")), 2)
        self.assertEqual(fake.dones, [("open_failed", {"why": "open result unclear twice"})])
        self.assertEqual(fake.state["open_unknowns"], 2)
        self.assertIsNone(var.position)

    def test_21_a_lost_deposit_answer_with_money_on_variational_opens_without_resending(self):
        for status in ("not_done", "failed"):
            clock = Clock()
            var = Variational(clock, signed_up=True)

            def landed(action, args, key, status=status):
                var.do_deposit(args)
                var.ledger[key] = {"status": status, "summary": "deposit could not be confirmed"}
                return var.ledger[key]
            var.script["deposit"] = [landed]
            fake = run(var, clock, ticks=12)
            self.assertEqual(timeline(var), ["account", "bridge", "deposit", "account", "open"], status)
            self.assertEqual(len(var.bridges), 1, status)
            self.assertEqual(len(calls(var, "deposit")), 1, status)
            self.assertEqual(calls(var, "open")[0]["args"]["usd"], "3.93", status)
            self.assertTrue(fake.state["deposited"], status)
            self.assertEqual(fake.dones[-1][0], "opened", status)
            times = [c["at"] for c in var.calls] + [b["at"] for b in var.bridges]
            self.assertEqual(len(times), len(set(times)), status)
            self.assertClean(var, fake)


    def test_22_a_one_minute_timer_opens_a_new_wallet_in_about_ten_minutes(self):
        clock = Clock()
        var = Variational(clock)
        start = clock.now()
        fake = run(var, clock, ticks=12, tick_s=60)
        self.assertEqual(timeline(var), ["account", "signup", "account", "bridge", "deposit", "account", "open"])
        self.assertLessEqual(calls(var, "open")[0]["at"] - start, 600)
        self.assertEqual(fake.dones[-1][0], "opened")
        self.assertClean(var, fake)

    def test_23_an_unclear_answer_waits_five_minutes_on_a_one_minute_timer(self):
        clock = Clock()
        var = Variational(clock)
        var.script["account"] = [{"status": "not_done", "summary": "could not read Variational: timeout"}]
        fake = run(var, clock, ticks=4, tick_s=60)
        self.assertEqual([c["key"] for c in calls(var, "account")], [k("read", 0)])
        clock = Clock()
        var = Variational(clock)
        var.script["account"] = [{"status": "not_done", "summary": "could not read Variational: timeout"}]
        fake = run(var, clock, ticks=5, tick_s=60)
        reads = calls(var, "account")
        self.assertEqual([c["key"] for c in reads], [k("read", 0), k("read", 1)])
        self.assertGreaterEqual(reads[1]["at"] - reads[0]["at"], 300)
        self.assertEqual(fake.fails, [])


if __name__ == "__main__":
    unittest.main()
