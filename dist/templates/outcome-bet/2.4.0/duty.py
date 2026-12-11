"""Place one Outcome.xyz bet (Hyperliquid HIP-4) from the duty's own wallet, then finish.

Each run calls the skill's bet.mjs, the same command a chat bet runs: it deposits once into
Hyperliquid, sets up the trading key, moves USDC to spot, then buys BUDGET_USD of one side at
the best ask with a fill-or-kill order. Every step under it is keyed, so a run that is cut
short is simply run again under the same key. A bet that matched nothing buys nothing and is
tried again on the next run under a new key. Once it fills the duty finishes in that run.

Settings: OUTCOME_SCRIPTS, MARKET_ID, OUTCOME, BUDGET_USD, MAX_PRICE.
"""

import json
import math
import os
import subprocess
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")

SCRIPTS = str(PARAMS.get("OUTCOME_SCRIPTS") or "").rstrip("/")
MARKET_ID = str(PARAMS.get("MARKET_ID") or "")
OUTCOME = str(PARAMS.get("OUTCOME") or "YES")
BUDGET = float(PARAMS.get("BUDGET_USD") or 0)
MAX_PRICE = PARAMS.get("MAX_PRICE")

ORDER_MIN_USD = 2.0
SCRIPT_TIMEOUT_S = 180
LOST = ("ORDER_UNKNOWN", "UNEXPECTED", "TIMEOUT", "NO_JSON")
UNCLEAR_LIMIT = 5
WAITING = ("depositing", "pending_owner_signature", "in_progress")


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def answer_of(text):
    text = (text or "").strip()
    if not text:
        return None
    for line in reversed(text.splitlines()):
        start = line.find("{")
        if start < 0:
            continue
        try:
            value = json.loads(line[start:])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def script(name, *args):
    """One skill script -> (ok, status, data, code, message). ok is None when nothing readable came back."""
    try:
        done = subprocess.run(
            ["node", "%s/%s" % (SCRIPTS, name), *args],
            capture_output=True,
            text=True,
            timeout=SCRIPT_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None, None, {}, "TIMEOUT", "%s: no answer within %d s" % (name, SCRIPT_TIMEOUT_S)
    except OSError as error:
        return False, None, {}, "CANNOT_RUN", "%s: %s" % (name, error)
    answer = answer_of(done.stdout)
    if answer is None:
        tail = (done.stderr or "").strip()[-200:]
        return None, None, {}, "NO_JSON", "%s printed nothing readable %s" % (name, tail)
    error = answer.get("error") or {}
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    return answer.get("ok") is True, answer.get("status"), data, error.get("code"), error.get("message")


def finish_filled(shares, price):
    cost = round(shares * price, 2) if price is not None else None
    bevo.state["filled"] = {"shares": shares, "price": price, "at": time.time()}
    bevo.done("filled", shares=shares, price=price, cost=cost)


def key_for(n):
    return "outcome-bet:%s:%d" % (bevo.SERVICE_ID, n)


def bet_once():
    n = int(bevo.state.get("bet_try") or 0)
    args = ["--market", MARKET_ID, "--outcome", OUTCOME, "--usd", "%.2f" % BUDGET, "--idempotency-key", key_for(n)]
    if num(MAX_PRICE) is not None:
        args += ["--max-price", repr(num(MAX_PRICE))]
    ok, status, data, code, message = script("bet.mjs", *args)
    bevo.log("bet.mjs try %d: ok=%s status=%s code=%s" % (n, ok, status, code))
    if data.get("walletScope") == "main" and not bevo.state.get("told_main"):
        bevo.state["told_main"] = True
        bevo.notify("main_wallet")
    if ok is True and status == "done":
        shares = num(data.get("filledShares"))
        if data.get("orderStatus") == "filled" and shares:
            finish_filled(shares, num(data.get("price")))
            return
        bevo.state.update(bet_try=n + 1)
        bevo.status("retrying")
        return
    if ok is True and status == "already_placed":
        shares = num(data.get("heldShares"))
        if shares:
            finish_filled(shares, None)
            return
        bevo.state.update(bet_try=n + 1)
        bevo.status("retrying")
        return
    if ok is True and status in WAITING:
        if status == "depositing" and not bevo.state.get("deposit_told"):
            bevo.state["deposit_told"] = True
            bevo.notify("deposited", amount=data.get("depositUsdc"), quiet=True)
        bevo.status("depositing" if status == "depositing" else "preparing")
        return
    if code == "NO_ASK":
        bevo.status("no_ask")
        return
    if code == "ABOVE_MAX_PRICE":
        bevo.status("above_max", ask=(data or {}).get("ask"))
        return
    if code == "NOT_FILLED":
        bevo.state.update(bet_try=n + 1, unclear=0)
        bevo.status("retrying")
        return
    if code == "INSUFFICIENT_FUNDS":
        bevo.status("waiting_topup")
        return
    if code == "TOO_SMALL":
        bevo.done("too_small", ask=(data or {}).get("ask"))
        return
    if code == "DEPOSIT_REFUSED":
        bevo.done("deposit_failed", why=message)
        return
    if ok is None or code in LOST:
        unclear = int(bevo.state.get("unclear") or 0) + 1
        bevo.state["unclear"] = unclear
        bevo.status("unclear")
        if unclear >= UNCLEAR_LIMIT:
            bevo.fail("bet: no clear answer after %d tries (%s)" % (unclear, message or code or "unreadable"))
        return
    bevo.fail("bet: %s" % (message or code or "refused"))


for tick in bevo.ticks():
    if bevo.state.get("filled"):
        continue
    if not SCRIPTS or not MARKET_ID or BUDGET < ORDER_MIN_USD:
        bevo.fail("settings: OUTCOME_SCRIPTS, MARKET_ID and BUDGET_USD >= 2 are required")
        continue
    bet_once()
