"""Trade one Papertrade market from the duty's wallet: open on the owner's entry rule, close at their
target, their stop or after a set time, and repeat up to MAX_TRADES times.

Setup starts the moment the program does (the owner's funding card approved), not on the first tick:
the helper's `ready` moves the wallet's USDC to its Papertrade deposit address once, waits for the
credit, and has the wallet register Butler's session key. Papertrade keeps no stop orders, so the
target and the stop are checked here, once a minute, on the position's result before fees.

Every open and close carries its own key, and the helper sends each one once; an open that has not
landed is looked for by its key before anything is sent again, so one open never becomes two.

Settings: PAPERTRADE_SCRIPTS, MARKET, SIDE, MARGIN_USD, LEVERAGE, ENTRY, ENTRY_PRICE, TAKE_PROFIT_PCT,
STOP_LOSS_PCT, CLOSE_AFTER_HOURS, MAX_TRADES, DEPOSIT_USD.
"""

import json
import math
import os
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")

SCRIPTS = str(PARAMS.get("PAPERTRADE_SCRIPTS") or "").rstrip("/")
HELPER = SCRIPTS + "/papertrade.py"
MARKET = str(PARAMS.get("MARKET") or "").strip().upper()
SIDE = str(PARAMS.get("SIDE") or "").strip().lower()
ENTRY = str(PARAMS.get("ENTRY") or "now").strip().lower()

HELPER_TIMEOUT_S = 300
UNCLEAR_LIMIT = 10
OPEN_REFUSALS_LIMIT = 5
LAND_WAIT_S = 300
CLOSE_WAIT_S = 120
UNCLEAR = "no clear answer from the Papertrade helper"


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def plain(value):
    """A figure as the helper takes it: 20, 0.5, never 20.0 or 5e-01."""
    if float(value) == int(float(value)):
        return str(int(float(value)))
    return ("%.6f" % float(value)).rstrip("0").rstrip(".")


MARGIN = num(PARAMS.get("MARGIN_USD"))
LEVERAGE = num(PARAMS.get("LEVERAGE"))
ENTRY_PRICE = num(PARAMS.get("ENTRY_PRICE"))
TAKE_PROFIT = num(PARAMS.get("TAKE_PROFIT_PCT"))
STOP_LOSS = num(PARAMS.get("STOP_LOSS_PCT"))
CLOSE_AFTER = num(PARAMS.get("CLOSE_AFTER_HOURS"))
MAX_TRADES = num(PARAMS.get("MAX_TRADES"))
MAX_TRADES = 1 if MAX_TRADES is None else MAX_TRADES
DEPOSIT = num(PARAMS.get("DEPOSIT_USD"))


def key_for(kind):
    n = int(bevo.state.get("seq") or 0)
    bevo.state["seq"] = n + 1
    return "pt:%s:%s:%d" % (bevo.SERVICE_ID, kind, n)


def pt(*args):
    """One helper command -> (answer, None) on exit 0, else (None, why): the helper's own `error:`
    line, or UNCLEAR when nothing readable came back."""
    r = bevo.run(["python3", HELPER, *[str(a) for a in args]], timeout=HELPER_TIMEOUT_S)
    if r.exit_code == 0 and isinstance(r.raw, dict):
        bevo.state["unclear"] = 0
        return r.raw, None
    if r.exit_code == 1:
        for line in reversed((r.stderr or "").splitlines()):
            if line.startswith("error: "):
                return None, line[len("error: "):].strip()[:300]
    return None, UNCLEAR


def unclear(what, why):
    """No clear answer: wait for the next tick, and fail only once it keeps happening."""
    n = int(bevo.state.get("unclear") or 0) + 1
    bevo.state["unclear"] = n
    bevo.log("%s: %s (%d in a row)" % (what, why, n))
    if n >= UNCLEAR_LIMIT:
        bevo.fail("%s: %s, %d checks in a row" % (what, why, n))
    bevo.status("unclear")


def settings_problem():
    if not SCRIPTS or not os.path.isfile(HELPER):
        return "the Papertrade helper is not at %s" % (HELPER if SCRIPTS else "PAPERTRADE_SCRIPTS (empty)")
    if not MARKET:
        return "MARKET is empty"
    if SIDE not in ("long", "short"):
        return "SIDE is long or short"
    if MARGIN is None or MARGIN < 10:
        return "MARGIN_USD is at least 10"
    if LEVERAGE is None or LEVERAGE < 1 or LEVERAGE != int(LEVERAGE):
        return "LEVERAGE is a whole number of at least 1"
    if ENTRY not in ("now", "below", "above"):
        return "ENTRY is now, below or above"
    if ENTRY != "now" and (ENTRY_PRICE is None or ENTRY_PRICE <= 0):
        return "ENTRY_PRICE is the price to wait for"
    for name, value in (("TAKE_PROFIT_PCT", TAKE_PROFIT), ("STOP_LOSS_PCT", STOP_LOSS), ("CLOSE_AFTER_HOURS", CLOSE_AFTER)):
        if value is not None and value <= 0:
            return "%s is above 0" % name
    if TAKE_PROFIT is None and STOP_LOSS is None and CLOSE_AFTER is None:
        return "a trade needs a way out: TAKE_PROFIT_PCT, STOP_LOSS_PCT or CLOSE_AFTER_HOURS"
    if MAX_TRADES < 1 or MAX_TRADES != int(MAX_TRADES):
        return "MAX_TRADES is a whole number of at least 1"
    if DEPOSIT is not None and DEPOSIT < MARGIN:
        return "DEPOSIT_USD is at least MARGIN_USD"
    return None


def set_up():
    """True once the session key is registered and the account holds MARGIN_USD (the helper's `ready`);
    the first run also moves the funding card's USDC into Papertrade."""
    args = ["ready", "--need", plain(MARGIN), "--key", "pt:%s:setup:0" % bevo.SERVICE_ID]
    if DEPOSIT is not None:
        args += ["--deposit", plain(DEPOSIT)]
    got, why = pt(*args)
    if got is None:
        if why == UNCLEAR:
            unclear("Papertrade setup", why)
        else:
            bevo.fail("Papertrade setup: %s" % why)
        return False
    if got.get("walletScope") and not bevo.state.get("scope"):
        bevo.state["scope"] = got["walletScope"]
        if got["walletScope"] == "main":
            bevo.notify("main_wallet")
    status = got.get("status")
    if status == "ready":
        return True
    if status == "setup_card":
        bevo.state["finished"] = True
        bevo.done("needs_auto")
        return False
    if status in ("deposit_failed", "setup_failed", "short"):
        bevo.state["finished"] = True
        bevo.done("not_started", why=str(got.get("why") or status)[:160])
        return False
    if status in ("depositing", "crediting") and not bevo.state.get("deposit_told") and got.get("depositUsd"):
        bevo.state["deposit_told"] = True
        bevo.notify("deposited", amount=got["depositUsd"], quiet=True)
    if status == "waiting_funds":
        bevo.status("waiting_funds")
    elif status == "depositing":
        bevo.status("depositing")
    elif status == "deposit_card":
        bevo.status("deposit_card")
    elif status == "crediting":
        bevo.status("crediting")
    elif status == "registering":
        bevo.status("registering")
    else:
        bevo.status("starting")
    return False


def trades_done():
    return int(bevo.state.get("trades") or 0)


def entry_met():
    if ENTRY == "now":
        return True
    mk, why = pt("markets")
    market = next((m for m in (mk or {}).get("markets", []) if m.get("symbol") == MARKET), None)
    price = num((market or {}).get("markPrice"))
    if price is None:
        unclear("Papertrade price", why or "no price for %s" % MARKET)
        return False
    if (price <= ENTRY_PRICE) if ENTRY == "below" else (price >= ENTRY_PRICE):
        return True
    bevo.status("waiting_entry", price=price)
    return False


def take_open(position):
    bevo.state.update(opening=None, open_refusals=0,
                      opened={"id": position["id"], "at": time.time(), "entry": position.get("entryPrice")})
    bevo.notify("opened", trade=trades_done() + 1, price=position.get("entryPrice"),
                position=round(num(position.get("positionUsd")) or MARGIN * LEVERAGE, 2),
                wiped=position.get("wipedOutAtMovePct"))
    bevo.status("holding", pct=0)


def try_open(acct):
    key = key_for("open")
    before = sorted(p["id"] for p in acct.get("positions") or [])
    bevo.state["opening"] = {"key": key, "at": time.time(), "before": before}
    got, why = pt("open", "--market", MARKET, "--side", SIDE, "--margin", plain(MARGIN),
                  "--leverage", str(int(LEVERAGE)), "--key", key)
    if got is not None and got.get("needsApproval"):
        bevo.state["finished"] = True
        bevo.done("needs_auto")
        return
    if got is not None and got.get("done"):
        if isinstance(got.get("position"), dict):
            take_open(got["position"])
        else:
            bevo.status("opening")  # accepted and queued: the next ticks look for it
        return
    if why and why != UNCLEAR and "may have reached Papertrade" not in why:
        # Refused before or by Papertrade: nothing is open under this key.
        bevo.state["opening"] = None
        refusals = int(bevo.state.get("open_refusals") or 0) + 1
        bevo.state["open_refusals"] = refusals
        bevo.log("open %s refused: %s" % (key, why))
        if refusals >= OPEN_REFUSALS_LIMIT:
            bevo.state["finished"] = True
            bevo.done("open_failed", why=why[:120])
            return
        bevo.status("retrying")
        return
    bevo.log("open %s: %s" % (key, why))
    bevo.status("opening")


def check_open(acct):
    """An open that has not shown yet: found among the positions, still in Papertrade's queue, or
    gone (nothing opened) once Papertrade no longer holds it."""
    opening = bevo.state["opening"]
    new = [p for p in acct.get("positions") or [] if p["id"] not in set(opening["before"])
           and p.get("market") == MARKET and p.get("side") == SIDE and p.get("leverage") == LEVERAGE]
    if new:
        take_open(new[0])
        return
    if time.time() - opening["at"] < LAND_WAIT_S:
        bevo.status("opening")
        return
    got, why = pt("intent", "--key", opening["key"])
    if got is None:
        unclear("Papertrade intent %s" % opening["key"], why)
        return
    if got.get("stillQueued"):
        bevo.status("opening")
        return
    bevo.log("open %s did not land (%s)" % (opening["key"], json.dumps(got)[:200]))
    bevo.state["opening"] = None
    bevo.status("retrying")


def close_now(position, why):
    pending = bevo.state.get("closing")
    if pending and time.time() - pending["at"] < CLOSE_WAIT_S:
        bevo.status("closing")
        return
    key = key_for("close")
    bevo.state["closing"] = {"key": key, "at": time.time(), "why": why}
    got, err = pt("close", "--ids", position["id"], "--key", key)
    if got is not None and got.get("needsApproval"):
        bevo.state["finished"] = True
        bevo.done("needs_auto")
        return
    if got is None:
        bevo.log("close %s (%s): %s" % (position["id"], why, err))
    bevo.status("closing")


def finish_trade():
    """The position is gone: the target, the stop, the time limit, a wipe-out, or the owner."""
    opened = bevo.state["opened"]
    hist, _ = pt("history", "--limit", "20")
    row = next((t for t in (hist or {}).get("trades", []) if t.get("positionId") == opened["id"]), None)
    if row is None and time.time() - float(bevo.state.get("gone_at") or time.time()) < 300:
        bevo.state.setdefault("gone_at", time.time())
        bevo.status("closing")
        return
    pnl = round(num((row or {}).get("pnlUsd")) or 0, 2) + 0.0
    total = round(float(bevo.state.get("pnl") or 0) + pnl, 2) + 0.0
    done_so_far = trades_done() + 1
    bevo.state.update(trades=done_so_far, opened=None, closing=None, gone_at=None, pnl=total)
    wiped = (row or {}).get("outcome") == "liquidated"
    bevo.log("trade %d closed: %s (%s)" % (done_so_far, pnl, "liquidated" if wiped else "closed"))
    if done_so_far >= MAX_TRADES:
        bevo.state["finished"] = True
        if bevo.state.get("scope") == "main":
            bevo.done("closed_main", trades=done_so_far, pnl=pnl, total=total)
        else:
            bevo.done("closed", trades=done_so_far, pnl=pnl, total=total)
        return
    if wiped:
        bevo.notify("wiped_one", trade=done_so_far, pnl=pnl, left=int(MAX_TRADES) - done_so_far)
    else:
        bevo.notify("closed_one", trade=done_so_far, pnl=pnl, left=int(MAX_TRADES) - done_so_far)
    if ENTRY != "now":
        bevo.status("waiting_entry", price=None)
    else:
        bevo.status("starting")


def watch(acct):
    opened = bevo.state["opened"]
    position = next((p for p in acct.get("positions") or [] if p["id"] == opened["id"]), None)
    if position is None:
        finish_trade()
        return
    pnl = num(position.get("pnlUsdBeforeFees"))
    margin = num(position.get("marginUsd")) or MARGIN
    pct = round(pnl / margin * 100, 2) if pnl is not None and margin else None
    if pct is not None and TAKE_PROFIT is not None and pct >= TAKE_PROFIT:
        close_now(position, "target")
        return
    if pct is not None and STOP_LOSS is not None and pct <= -STOP_LOSS:
        close_now(position, "stop")
        return
    if CLOSE_AFTER is not None and time.time() - opened["at"] >= CLOSE_AFTER * 3600:
        close_now(position, "time")
        return
    if bevo.state.get("closing"):
        close_now(position, bevo.state["closing"].get("why") or "again")
        return
    bevo.status("holding", pct=pct if pct is not None else 0)


def step():
    if bevo.state.get("finished"):
        return
    problem = settings_problem()
    if problem:
        bevo.state["finished"] = True
        bevo.done("bad_settings", why=problem)
        return
    if not bevo.state.get("set_up"):
        if not set_up():
            return
        bevo.state["set_up"] = True
    acct, why = pt("account")
    if acct is None:
        unclear("Papertrade account", why)
        return
    key = (acct.get("sessionKey") or {}).get("action")
    if key == "renew":
        set_up()  # registers the same key again; it still signs meanwhile
    elif key != "ready" and not set_up():
        if not bevo.state.get("told_key") and not bevo.state.get("finished"):
            bevo.notify("key_hold")
            bevo.state["told_key"] = True
        return
    bevo.state["told_key"] = False
    if bevo.state.get("opened"):
        watch(acct)
        return
    if bevo.state.get("opening"):
        check_open(acct)
        return
    if (num(acct.get("availableUsd")) or 0) < MARGIN:
        bevo.state["finished"] = True
        bevo.done("short", available=acct.get("availableUsd"))
        return
    if not entry_met():
        return
    try_open(acct)


# Set up at once: the first tick can be a minute after the owner approved the funding card.
step()

for tick in bevo.ticks():
    step()
