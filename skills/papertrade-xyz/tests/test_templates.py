"""The duty templates, run against a stand-in `bevo` whose `run` calls the real helper in-process, in a
duty, against the fake Papertrade and Butler: template, helper and venue together, with no network."""
import contextlib
import io
import json
import os
import pathlib
import sys
import time
import types
import unittest

import fakes
from fakes import pt, s

ROOT = pathlib.Path(__file__).resolve().parents[1]
DUTY_KEY = "c3" * 32
DUTY = s.address_of(DUTY_KEY)
SERVICE = "0b6f6a51-8a7e-4c39-9a2c-9d1c1f6f0c11"


class Done(Exception):
    pass


class Result:
    def __init__(self, exit_code, raw, stderr):
        self.exit_code, self.raw, self.stderr = exit_code, raw, stderr
        self.ok = raw.get("ok") if isinstance(raw, dict) else None


class Bevo:
    """What the duty sees as `bevo`. `between(n)` runs after tick n: the world moving."""

    def __init__(self, ticks, between=None):
        self.SERVICE_ID = SERVICE
        self.state, self.notes, self.statuses, self.logs, self.calls = {}, [], [], [], []
        self.finished = None
        self._ticks, self._between = ticks, between or (lambda n: None)

    def run(self, argv, timeout=None):
        self.calls.append(argv[2:])
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            code = pt.cli(list(argv[2:]), write=lambda line: out.write(line))
        return Result(code, json.loads(out.getvalue()), err.getvalue())

    def notify(self, name, **values):
        self.notes.append((name, values))

    def status(self, name, **values):
        self.statuses.append((name, values))

    def done(self, name, **values):
        self.finished = (name, values)
        raise Done(name)

    def fail(self, why):
        raise AssertionError("bevo.fail: %s" % why)

    def log(self, line):
        self.logs.append(line)

    def ticks(self):
        for n in range(self._ticks):
            self._between(n)
            yield n


def run_duty(template, params, bevo):
    code = (ROOT / "templates" / template / "duty.py").read_text()
    module = types.ModuleType("bevo")
    for name in ("SERVICE_ID", "state", "run", "notify", "status", "done", "fail", "log", "ticks"):
        setattr(module, name, getattr(bevo, name))
    sys.modules["bevo"] = module
    os.environ["PARAMS"] = json.dumps(params)
    try:
        exec(compile(code, template, "exec"), {"__name__": "__main__"})
    except Done:
        pass
    finally:
        sys.modules.pop("bevo", None)
        os.environ.pop("PARAMS", None)
    return bevo


def recipe(template):
    return json.loads((ROOT / "templates" / template / "recipe.json").read_text())


class Base(unittest.TestCase):
    def setUp(self):
        self.env = fakes.Env(net=fakes.FakeNet(balance_usd=0, funded=False), in_duty=True,
                             butler=fakes.FakeButler(owner_key=DUTY_KEY, scope="duty"))
        self.net, self.butler = self.env.net, self.env.butler
        self.butler.base_usdc = 60.0

    def tearDown(self):
        self.env.close()

    def credit(self, usd):
        self.net.balance += int(usd * fakes.WAD)
        self.net.flows.insert(0, {"kind": "Deposit", "amountRaw": str(int(usd * fakes.WAD)),
                                  "timestampMs": int(time.time() * 1000), "txHash": "0xd%d" % len(self.net.flows)})

    def words_used(self, bevo, template):
        """Every note and status the run sent is worded in the template's recipe."""
        r = recipe(template)
        for name, _ in bevo.notes:
            self.assertIn(name, r["notes"])
        for name, _ in bevo.statuses:
            self.assertIn(name, r["status"])
        if bevo.finished:
            self.assertIn(bevo.finished[0], r["notes"])


class Trade(Base):
    PARAMS = {"PAPERTRADE_SCRIPTS": str(ROOT / "scripts"), "MARKET": "BTC", "SIDE": "long", "MARGIN_USD": 20,
              "LEVERAGE": 100, "TAKE_PROFIT_PCT": 50, "STOP_LOSS_PCT": 40}

    def test_sets_up_opens_and_closes_at_the_target(self):
        def world(n):
            if n == 1:
                self.credit(38)
            if n == 4:
                self.net.mids["BTC"] = "100600"  # +0.6% at 100x: +60% of the margin
        bevo = run_duty("papertrade-trade", self.PARAMS, Bevo(8, world))
        self.assertEqual(bevo.finished[0], "closed", (bevo.notes, bevo.statuses, bevo.logs))
        self.assertEqual(len([c for c in self.butler.calls if c[:2] == ["acp", "trade"]]), 1)
        actions = [b["action"] for b in self.net.posted]
        self.assertEqual(actions, ["registerSessionKey", "openPosition", "closePositions"])
        self.assertEqual([n for n, _ in bevo.notes if n == "opened"], ["opened"])
        self.assertGreater(bevo.finished[1]["pnl"], 0)
        for call in bevo.calls:
            if call[0] in ("open", "close"):
                self.assertIn(SERVICE, call[call.index("--key") + 1])
        self.assertNotIn("--owner", [w for c in bevo.calls for w in c])
        self.words_used(bevo, "papertrade-trade")

    def test_stop_loss(self):
        def world(n):
            if n == 0:
                self.credit(38)
            if n == 3:
                self.net.mids["BTC"] = "99500"  # -0.5%: -50% of the margin
        bevo = run_duty("papertrade-trade", self.PARAMS, Bevo(6, world))
        self.assertEqual(bevo.finished[0], "closed")
        self.assertLess(bevo.finished[1]["pnl"], 0)

    def test_waits_for_the_entry_price(self):
        params = {**self.PARAMS, "ENTRY": "below", "ENTRY_PRICE": 99000}

        def world(n):
            if n == 0:
                self.credit(38)
        bevo = run_duty("papertrade-trade", params, Bevo(4, world))
        self.assertIsNone(bevo.finished)
        self.assertNotIn("openPosition", [b["action"] for b in self.net.posted])
        self.assertEqual(bevo.statuses[-1][0], "waiting_entry")
        self.words_used(bevo, "papertrade-trade")

    def test_bad_settings_end_it(self):
        bevo = run_duty("papertrade-trade", {**self.PARAMS, "TAKE_PROFIT_PCT": None, "STOP_LOSS_PCT": None},
                        Bevo(1))
        self.assertEqual(bevo.finished[0], "bad_settings")
        self.assertEqual(self.net.posted, [])

    def test_a_wallet_that_does_not_sign_ends_with_a_note(self):
        self.butler.auto = False

        def world(n):
            if n == 0:
                self.credit(38)
        bevo = run_duty("papertrade-trade", self.PARAMS, Bevo(4, world))
        self.assertEqual(bevo.finished[0], "needs_auto")


class Farm(Base):
    PARAMS = {"PAPERTRADE_SCRIPTS": str(ROOT / "scripts"), "MARKET": "BTC", "MARGIN_USD": 10, "LEVERAGE": 50,
              "MOVE_PCT": 0.5, "BUDGET_USD": 20}

    def setUp(self):
        super().setUp()
        self.clock = [time.time()]
        self.real_time = time.time
        time.time = lambda: self.clock[0]

    def tearDown(self):
        time.time = self.real_time
        super().tearDown()

    def later(self, s_):
        self.clock[0] += s_

    def test_one_cycle_then_stop_closes_the_legs(self):
        def world(n):
            self.later(130)
            if n == 0:
                self.credit(42)
            if n == 4:
                self.net.mids["BTC"] = "100600"  # past the 0.5% move
        bevo = run_duty("papertrade-farm", self.PARAMS, Bevo(9, world))
        actions = [b["action"] for b in self.net.posted]
        self.assertEqual(actions[:3], ["registerSessionKey", "openPosition", "openPosition"], bevo.logs)
        self.assertIn("closePositions", actions)
        self.assertIn("cycle_closed", [n for n, _ in bevo.notes], (bevo.notes, bevo.logs))
        self.assertEqual(bevo.state["cycles"], 1)
        self.words_used(bevo, "papertrade-farm")

        # The owner's "stop farming": a settings update restarts the program with its state kept.
        state = bevo.state
        again = Bevo(4, lambda n: self.later(130))
        again.state = state
        run_duty("papertrade-farm", {**self.PARAMS, "STOP": True}, again)
        self.assertEqual(again.finished[0], "stopped_asked", (again.notes, again.logs))
        self.assertEqual(self.net.positions, {})
        self.words_used(again, "papertrade-farm")

    def test_auto_stake_after_a_cycle(self):
        self.net.paper["balance"] = 990 * fakes.WAD

        def world(n):
            self.later(130)
            if n == 0:
                self.credit(42)
            if n == 4:
                self.net.mids["BTC"] = "100600"
        bevo = run_duty("papertrade-farm", {**self.PARAMS, "AUTO_STAKE": True}, Bevo(9, world))
        self.assertIn("paperStake", [b["action"] for b in self.net.posted], bevo.logs)
        self.assertIn("staked", [n for n, _ in bevo.notes])
        self.assertGreater(self.net.paper["staked"], 1000 * fakes.WAD)
        self.words_used(bevo, "papertrade-farm")

    def test_recipe_takes_the_scripts_folder_not_the_old_helper(self):
        r = recipe("papertrade-farm")
        self.assertIn("PAPERTRADE_SCRIPTS", r["params"]["required"])
        self.assertNotIn("PAPERTRADE_HELPER", r["params"]["properties"])
        self.assertNotIn("version", r)
        self.assertEqual(r["supersedes"], ["papertrade-farm@1"])


class LinkInstall(unittest.TestCase):
    NAMED = __import__("re").compile(r"(references/[\w./-]+\.md|scripts/[\w./-]+\.(?:md|py|mjs))")

    def test_every_script_is_named_where_a_link_install_finds_it(self):
        seen, queue = set(), ["SKILL.md"]
        while queue:
            path = queue.pop()
            if path in seen or not (ROOT / path).is_file():
                continue
            seen.add(path)
            if path.endswith(".md"):
                queue.extend(self.NAMED.findall((ROOT / path).read_text()))
        scripts = {"scripts/" + p.name for p in (ROOT / "scripts").iterdir()
                   if p.suffix in (".py", ".mjs") and not p.name.startswith("_")}
        self.assertEqual(sorted(scripts - seen), [])


if __name__ == "__main__":
    unittest.main()
