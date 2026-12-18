#!/usr/bin/env python3
"""What one wallet has lent on Aave V3 (Base), as the Butler's `portfolio/v1`. Read-only.

    portfolio.py [--walletid <id>] --address 0x...

One position, USDC lent, at what is lent now, interest included: how much of it the
owner put in and how much is interest, the APY, and about a week's interest. All of it
is read on-chain (`ledger.py`); with the chain unreadable the balance and the APY are
AaveKit's (`aavekit.py`), unsplit.

A wallet that lent before and has taken everything out reports $0 and no position: the
server leaves a row as it was on `not_used`, so that would keep showing the old balance.
`not_used` is only a wallet that never lent here.
"""
import json
import os
import re
import sys
import time
from decimal import Decimal

# A `__pycache__` beside the scripts would read as a changed install, which the sync refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aavekit  # noqa: E402
import ledger  # noqa: E402

LABELS = {
    "put_in": ("Put in", "원금", "本金"),
    "earned": ("Earned", "이자 수익", "已赚利息"),
    "apy": ("APY (variable)", "연 수익률 (변동)", "年化收益率（浮动）"),
    "week": ("About a week", "주간 예상 이자", "每周约"),
}


class Failure(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _line(key, kind, value, show="card", **extra):
    en, ko, zh = LABELS[key]
    return {"key": key, "label": en, "kind": kind, "value": value, "show": show, **extra, "l10n": {"ko": ko, "zh": zh}}


def _money(x):
    return "$" + format(x, ",.2f")


def to_portfolio(wallet, pos, as_of=None):
    value = float(aavekit.cents(pos["usdc"]))
    as_of = as_of or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if not value:
        return {"wallet": wallet, "asOf": as_of, "currency": "USD", "valueUsd": 0.0, "availableUsd": None,
                "positions": [], "orders": []}
    apy = pos["apy_pct"]
    week = round(value * apy / 100 / 52, 2) if apy is not None else None
    earned = float(pos["earned"]) if pos["earned"] is not None else None
    lines, details = [], []
    if pos["put_in"] is not None:
        lines += [_line("put_in", "usd", float(pos["put_in"])), _line("earned", "usd", earned, emphasis="strong")]
        details += [{"label": "Put in", "value": _money(float(pos["put_in"]))},
                    {"label": "Earned", "value": _money(earned)}]
    if apy is not None:
        lines += [_line("apy", "pct", apy), _line("week", "usd", week, show="sheet", estimate=True)]
        details += [{"label": "APY (variable)", "value": "%s%%" % apy},
                    {"label": "About a week", "value": _money(week)}]
    return {"wallet": wallet, "asOf": as_of,
            "currency": "USD", "valueUsd": value, "availableUsd": None,
            "positions": [{"id": "aave-v3-base-usdc", "market": "USDC", "outcome": None, "side": "lent",
                           "size": float(pos["usdc"]), "unit": "USDC", "entryPrice": None, "markPrice": None,
                           "valueUsd": value, "pnlUsd": earned, "details": details, "lines": lines}],
            "orders": []}


def position(address):
    """{usdc, apy_pct, put_in, earned} for `address`, `usdc` 0 when all of it was taken out, or None
    when it never lent. Raises aavekit.Unavailable when neither the chain nor AaveKit can say."""
    try:
        got = ledger.position(address)
    except ledger.Unavailable:
        usdc, apy = aavekit.lent(address)
        if usdc < aavekit.CENT:
            # AaveKit cannot tell a wallet that took everything out from one that never lent.
            raise aavekit.Unavailable("the chain could not be read")
        return {"usdc": usdc, "apy_pct": apy, "put_in": None, "earned": None}
    if not got["used"]:
        return None
    if got["balance"] < 10_000:
        return {"usdc": Decimal(0), "apy_pct": None, "put_in": None, "earned": None}
    out = {"usdc": Decimal(got["balance"]) / 10**6, "apy_pct": ledger.rate(), "put_in": None, "earned": None}
    if got["put_in"] is not None:
        total = aavekit.cents(out["usdc"])
        out["put_in"] = min(aavekit.cents(Decimal(got["put_in"]) / 10**6), total)
        out["earned"] = total - out["put_in"]
    return out


def read(address):
    try:
        pos = position(address)
    except aavekit.Unavailable as e:
        raise Failure("RATE_LIMITED" if e.rate_limited else "VENUE_DOWN", str(e)[:200])
    if pos is None:
        return {"ok": True, "status": "not_used"}
    return {"ok": True, "status": "done", "data": to_portfolio(address, pos)}


def _args(argv):
    address, i = None, 0
    while i < len(argv):
        if argv[i] == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif argv[i] == "--walletid" and i + 1 < len(argv):
            i += 1
        else:
            raise Failure("BAD_ARGS", "unknown argument %s" % argv[i][:100])
        i += 1
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise Failure("BAD_ARGS", "--address is the wallet's 0x address")
    return address.lower()


def main(argv):
    try:
        out = read(_args(argv))
    except Failure as e:
        out = {"ok": False, "status": "error", "data": None, "error": {"code": e.code, "message": str(e)[:200]}}
    except Exception as e:
        out = {"ok": False, "status": "error", "data": None,
               "error": {"code": "UNEXPECTED", "message": ("%s: %s" % (type(e).__name__, e))[:200]}}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
