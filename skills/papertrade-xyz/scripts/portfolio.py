#!/usr/bin/env python3
"""What one wallet holds at Papertrade, as the Butler's `portfolio/v1`. Read-only: it never signs,
never reads the vault, and writes nothing but a contract-address cache and its record of money in
transit in its own HOME.

    portfolio.py [positions|orders|balances] [--walletid <id>] --address 0x...

Papertrade keeps every account on-chain, so this reads the Exchange contract on HyperEVM and prices
open positions at Hyperliquid's mid. USDC still waiting at the wallet's deposit address to be
credited is a move in `closeOut`, never part of `valueUsd`, so it is counted once. A wallet that
never deposited and holds nothing is `not_used`.
"""
import datetime
import json
import os
import re
import sys
import time

# A `__pycache__` beside the scripts would read as a changed install, which the sync refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import papertrade as pt  # noqa: E402
import venue  # noqa: E402

LIMIT = 50
CHAIN = "HyperEVM"
BOUND = 1e15
TIMEOUT = 6


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _num(value, low=-BOUND):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if low <= n <= BOUND else None


def _iso(secs):
    try:
        return datetime.datetime.fromtimestamp(float(secs), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _position(p):
    pnl = _num(p.get("pnlUsdBeforeFees"))
    details = [("Leverage", f"{p['leverage']}x"), ("Margin (USD)", f"{p['marginUsd']:.2f}"),
               ("Wiped out at", f"{p['wipedOutAtMovePct']:g}% against" if p.get("wipedOutAtMovePct") else None),
               ("Opened", _iso(p.get("openedAt")))]
    return {"id": str(p["id"])[:120], "market": f"{p['market']}-PERP"[:120], "outcome": None, "side": p["side"],
            "size": abs(_num(p["positionUsd"]) or 0) / (_num(p.get("entryPrice"), 0) or 1),
            "unit": str(p["market"])[:20], "entryPrice": _num(p.get("entryPrice"), 0),
            "markPrice": _num(p.get("markPrice"), 0), "valueUsd": _num(p.get("positionUsd"), 0), "pnlUsd": pnl,
            "openedAt": _iso(p.get("openedAt")) if p.get("openedAt") else None,
            "details": [{"label": label, "value": str(value)[:120]} for label, value in details if value]}


def to_portfolio(wallet, held, as_of=None):
    """`valueUsd` is the account's equity: free USDC, and each position's margin and its profit or
    loss before fees (a position never loses more than its margin). A position's own `valueUsd` is
    its size in dollars, which leverage makes larger than the money behind it, so it is not part of
    the sum."""
    equity = held["availableUsd"]
    for p in held["positions"]:
        equity += max(0.0, p["marginUsd"] + (p.get("pnlUsdBeforeFees") or 0))
    return {"wallet": wallet, "asOf": as_of or _iso(time.time()), "currency": "USD",
            "valueUsd": round(max(equity, 0), 6), "availableUsd": held["availableUsd"], "chain": CHAIN,
            "positions": [_position(p) for p in held["positions"][:LIMIT]], "orders": None}


def _failure(err):
    text = str(err)
    if "answered 429" in text:
        return Failure("RATE_LIMITED", "Papertrade is rate limiting this butler; the next sync reads it again")
    if "on-chain check failed" in text:
        return Failure("UNEXPECTED", text[:200])
    return Failure("VENUE_DOWN", text[:200])


def guarded(do):
    """`do()` with every call on a short timeout, and a refusal as the contract's Failure."""
    real = pt._http
    pt._http = lambda url, body=None, headers=None, timeout=None: real(url, body, headers,
                                                                       timeout=min(timeout or TIMEOUT, TIMEOUT))
    try:
        return do()
    except pt.Refused as e:
        raise _failure(e) from None
    finally:
        pt._http = real


def _known_account(address):
    try:
        flows = (pt._read_json(pt.FLOWS_FILE) or {}).get(address) or {}
        return bool(flows.get("seen")) or bool((flows.get("expect") or {}).get("deposit"))
    except Exception:
        return False


def read(address, what=None):
    def run():
        view = venue.close_out(address)
        if view is None:
            return None
        held, pending = view["_held"], view["_pending"]
        if not held["availableMicro"] and not held["positions"] and not pending and not view["_rows"] \
                and not pt._deposit_issued(address):
            return None
        return to_portfolio(address, held), venue.public(view)
    got = guarded(run)
    if got is None:
        return {"ok": True, "status": "not_used"}
    whole, close_out = got
    if what == "balances":
        data = {"valueUsd": whole["valueUsd"], "availableUsd": whole["availableUsd"]}
    elif what is not None:
        data = {what: whole[what]}
    else:
        data = whole
    return {"ok": True, "status": "done", "data": data, "closeOut": close_out}


def _args(argv):
    what, address, i = None, None, 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("positions", "orders", "balances") and what is None and i == 0:
            what = arg
        elif arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        else:
            raise Failure("BAD_ARGS", f"unknown argument {arg}"[:200])
        i += 1
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise Failure("BAD_ARGS", "--address is the wallet's 0x address")
    return what, address.lower()


def main(argv):
    address = None
    try:
        what, address = _args(argv)
        out = read(address, what)
    except Failure as e:
        out = {"ok": False, "status": "error", "data": None, "error": {"code": e.code, "message": str(e)[:200]}}
    except Exception as e:
        out = {"ok": False, "status": "error", "data": None,
               "error": {"code": "UNEXPECTED", "message": f"{type(e).__name__}: {e}"[:200]}}
    if out["status"] == "error" and address and _known_account(address):
        out["knownAccount"] = True
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
