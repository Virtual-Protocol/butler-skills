import json
import math
import os
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")

SCRIPTS = str(PARAMS.get("PM_SCRIPTS") or "").rstrip("/")
MARKET = str(PARAMS.get("MARKET") or "").strip()
SERIES = str(PARAMS.get("SERIES") or "").strip()
OUTCOME = str(PARAMS.get("OUTCOME") or "").strip()
ROUND_SECONDS = {"5m": 300, "15m": 900, "1h": 3600}
SERIES_ASSETS = ("btc", "eth", "sol", "xrp")

HELPER_TIMEOUT_S = 150
UNCLEAR_LIMIT = 10
MISS_LIMIT = 30
UNCLEAR = "no clear answer from the Polymarket scripts"


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def plain(value):
    if float(value) == int(float(value)):
        return str(int(float(value)))
    return ("%.6f" % float(value)).rstrip("0").rstrip(".")


USD = num(PARAMS.get("USD"))
MAX_PRICE = num(PARAMS.get("MAX_PRICE"))
BETS = num(PARAMS.get("BETS"))
BETS = 1 if BETS is None else BETS
DEPOSIT = num(PARAMS.get("DEPOSIT_USD"))


def deposit_usd():
    if DEPOSIT is not None:
        return DEPOSIT
    return max(3.0, math.ceil((USD or 0) * BETS * 100) / 100)


def pm(script, *args):
    r = bevo.run(["node", "%s/%s" % (SCRIPTS, script), *[str(a) for a in args]], timeout=HELPER_TIMEOUT_S)
    if isinstance(r.raw, dict) and "ok" in r.raw:
        return r.raw
    return None


def code_of(env):
    return ((env or {}).get("error") or {}).get("code")


def unclear(what):
    n = int(bevo.state.get("unclear") or 0) + 1
    bevo.state["unclear"] = n
    bevo.log("%s: %s (%d in a row)" % (what, UNCLEAR, n))
    if n >= UNCLEAR_LIMIT:
        bevo.fail("%s: %s, %d checks in a row" % (what, UNCLEAR, n))
    bevo.status("unclear")


def settings_problem():
    if not SCRIPTS or not os.path.isfile(SCRIPTS + "/bet.mjs"):
        return "the Polymarket scripts are not at %s" % (SCRIPTS or "PM_SCRIPTS (empty)")
    if bool(MARKET) == bool(SERIES):
        return "set MARKET or SERIES, not both"
    if not OUTCOME:
        return "OUTCOME is needed"
    if SERIES:
        asset, _, length = SERIES.partition("-updown-")
        if asset not in SERIES_ASSETS or length not in ROUND_SECONDS:
            return "SERIES is one of btc, eth, sol, xrp with -updown-5m, -15m or -1h"
        if OUTCOME not in ("Up", "Down"):
            return "OUTCOME is Up or Down for a SERIES"
    if USD is None or USD < 1:
        return "USD is at least 1"
    if MAX_PRICE is not None and not 0 < MAX_PRICE < 1:
        return "MAX_PRICE is between 0 and 1"
    if BETS < 1 or BETS != int(BETS):
        return "BETS is a whole number of at least 1"
    if DEPOSIT is not None and DEPOSIT < 3:
        return "DEPOSIT_USD is at least 3"
    return None


def note_scope(env):
    scope = (env or {}).get("walletScope")
    if scope and not bevo.state.get("scope"):
        bevo.state["scope"] = scope
        if scope == "main":
            bevo.notify("main_wallet")


def set_up():
    env = pm("setup.mjs", "--idempotency-key", "polymarket-setup:%s" % bevo.SERVICE_ID)
    if env is None:
        unclear("Polymarket setup")
        return False
    note_scope(env)
    if code_of(env) in ("GEOBLOCKED", "EXIT_MISMATCH"):
        bevo.state["finished"] = True
        bevo.done("blocked")
        return False
    if code_of(env) == "OWNER_DECLINED":
        bevo.state["finished"] = True
        bevo.done("declined")
        return False
    if env.get("ok") is False:
        bevo.log("setup: %s" % ((env.get("error") or {}).get("message") or "refused"))
        bevo.status("starting")
        return False
    if env.get("status") == "pending_owner_signature":
        bevo.status("approval")
        return False
    if env.get("status") != "ready":
        bevo.status("starting")
        return False
    bevo.state["unclear"] = 0
    return True


def funded():
    env = pm("status.mjs", "--need", plain(USD))
    if env is None:
        unclear("Polymarket status")
        return False
    if env.get("status") == "ready":
        return True
    if env.get("status") != "needs_deposit":
        bevo.status("starting")
        return False
    if bevo.state.get("deposited"):
        cash = num((env.get("data") or {}).get("cashUsd")) or 0
        waited = int(bevo.state.get("credit_checks") or 0) + 1
        bevo.state["credit_checks"] = waited
        if waited > 120:
            bevo.state["finished"] = True
            bevo.done("short", cash=cash, need=USD)
            return False
        bevo.status("funding")
        return False
    dep = pm("deposit.mjs", "--amount", plain(deposit_usd()), "--idempotency-key", "polymarket-deposit:%s" % bevo.SERVICE_ID)
    if dep is None:
        unclear("Polymarket deposit")
        return False
    if dep.get("ok") is False:
        bevo.log("deposit: %s" % ((dep.get("error") or {}).get("message") or "refused"))
        bevo.status("funding")
        return False
    if dep.get("status") == "deposit_card":
        bevo.state["deposited"] = True
        bevo.status("approval")
        return False
    bevo.state["deposited"] = True
    bevo.notify("deposited", amount=plain(deposit_usd()), quiet=True)
    bevo.status("funding")
    return dep.get("status") == "credited"


def current_round(now):
    length = ROUND_SECONDS[SERIES.partition("-updown-")[2]]
    start = int(now) // length * length
    return start, int(now) - start < length // 2


def bet(now):
    n = int(bevo.state.get("attempt") or 0)
    done = int(bevo.state.get("done") or 0)
    market = MARKET
    start = None
    if SERIES:
        start, early = current_round(now)
        if bevo.state.get("round") == start or not early:
            bevo.status("waiting_round", done=done)
            return
        market = "%s-%d" % (SERIES, start)
    args = ["--market", market, "--outcome", OUTCOME, "--usd", plain(USD), "--idempotency-key", "polymarket-bet:%s:%d" % (bevo.SERVICE_ID, n)]
    if MAX_PRICE is not None:
        args += ["--max-price", plain(MAX_PRICE)]
    env = pm("bet.mjs", *args)
    if env is None:
        unclear("Polymarket bet")
        return
    code = code_of(env)
    if env.get("ok") and not (num((env.get("data") or {}).get("filledShares")) or 0) > 0:
        env = {"ok": False, "error": {"code": "NOT_FILLED", "message": "the order ended with no shares filled"}}
        code = "NOT_FILLED"
    if env.get("ok"):
        data = env.get("data") or {}
        done += 1
        bevo.state.update(done=done, attempt=n + 1, unclear=0, round=start)
        bevo.notify("placed", n=done, shares=data.get("filledShares"), price=data.get("avgPrice"), cost=data.get("costUsd"))
        if done >= BETS:
            bevo.state["finished"] = True
            bevo.done("finished_main" if bevo.state.get("scope") == "main" else "finished")
            return
        bevo.status("betting", done=done)
        return
    if code == "ORDER_UNKNOWN":
        unclear("Polymarket bet %d" % n)
        return
    if code in ("GEOBLOCKED", "EXIT_MISMATCH"):
        bevo.state["finished"] = True
        bevo.done("blocked")
        return
    if code in ("MARKET_CLOSED", "NOT_FOUND") and SERIES:
        bevo.state.update(attempt=n + 1, round=start)
        bevo.log("bet %d: %s" % (n, (env.get("error") or {}).get("message") or code))
        bevo.status("waiting_round", done=done)
        return
    if code in ("MARKET_CLOSED", "NOT_FOUND"):
        bevo.state["finished"] = True
        bevo.done("closed", why=((env.get("error") or {}).get("message") or "closed")[:120])
        return
    misses = int(bevo.state.get("misses") or 0) + 1
    bevo.state.update(attempt=n + 1, misses=misses)
    bevo.log("bet %d: %s" % (n, (env.get("error") or {}).get("message") or code))
    if misses >= MISS_LIMIT:
        bevo.fail("Polymarket refused %d bets in a row: %s" % (misses, code))
        return
    bevo.status("waiting_price" if code == "NOT_FILLED" else "betting", done=done)


def step(now):
    if bevo.state.get("finished"):
        return
    problem = settings_problem()
    if problem:
        bevo.state["finished"] = True
        bevo.done("bad_settings", why=problem)
        return
    if not set_up() or not funded():
        return
    bet(now)


step(time.time())

for tick in bevo.ticks():
    step(tick.at.timestamp())
