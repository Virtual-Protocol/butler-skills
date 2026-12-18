#!/usr/bin/env python3
"""What one wallet has lent on Aave V3 (Base), as the Butler's `portfolio/v1`. Read-only.

    portfolio.py [--walletid <id>] --address 0x...

One position, USDC lent, at what is lent now, interest included: how much of it the
owner put in and how much is interest, the APY, and about a week's interest. The balance
and the APY are read on-chain, so the row is right the moment a supply or withdrawal
lands (AaveKit's when Base cannot be read); the split is Aave's API's (`aavekit.py`). With
the history unreadable or not yet caught up, the row shows the balance and the APY, unsplit.

A wallet that lent before and has taken everything out reports $0 and no position: the
server leaves a row as it was on `not_used`, so that would keep showing the old balance.
`not_used` is only a wallet that never lent here.
"""
import json
import os
import re
import sys
import time
import urllib.request
from decimal import Decimal

# A `__pycache__` beside the scripts would read as a changed install, which the sync refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aavekit  # noqa: E402

RPCS = ["https://mainnet.base.org", "https://base-rpc.publicnode.com"]
PROVIDER = "0xe20fcbdbffc4dd138ce8b2e6fbb6cb49777ad64d"
POOL = "0xa238dd80c259a72e81d7e4664a9801593f98d1c5"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
AUSDC = "0x4e65fe4dba92790696d040ac24aa414708f5c0ab"

LABELS = {
    "put_in": ("Put in", "원금", "本金"),
    "earned": ("Earned", "이자 수익", "已赚利息"),
    "apy": ("APY (variable)", "연 수익률 (변동)", "年化收益率（浮动）"),
    "week": ("About a week", "주간 예상 이자", "每周约"),
    "chain_id": ("Chain ID", "체인 ID", "链 ID"),
    "token": ("Token contract", "토큰 컨트랙트", "代币合约"),
}
CHAIN_ID = 8453
# Checksummed, as explorers and wallets show it.
USDC_TOKEN = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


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
    # Hidden: which token on which chain, for whatever reads the row rather than for the owner.
    # Per position, not the portfolio's `chain`: one Aave row can hold markets on several chains.
    lines += [_line("chain_id", "number", CHAIN_ID, show="none"), _line("token", "text", USDC_TOKEN, show="none")]
    return {"wallet": wallet, "asOf": as_of,
            "currency": "USD", "valueUsd": value, "availableUsd": None,
            "positions": [{"id": "aave-v3-base-usdc", "market": "USDC", "outcome": None, "side": "lent",
                           "size": float(pos["usdc"]), "unit": "USDC", "entryPrice": None, "markPrice": None,
                           "valueUsd": value, "pnlUsd": earned, "details": details, "lines": lines}],
            "orders": []}


class ChainDown(Exception):
    pass


def _batch(url, calls):
    body = json.dumps([{"jsonrpc": "2.0", "id": i, "method": "eth_call", "params": [{"to": to, "data": data}, "latest"]}
                       for i, (to, data) in enumerate(calls)]).encode()
    req = urllib.request.Request(url, body, {"Content-Type": "application/json", "User-Agent": "butler-aave"})
    with urllib.request.urlopen(req, timeout=8) as f:
        got = {r.get("id"): r.get("result") for r in json.loads(f.read().decode())}
    words = []
    for i in range(len(calls)):
        r = got.get(i)
        if not isinstance(r, str) or len(r) <= 2:
            raise ChainDown("no answer to call %d" % i)
        words.append([int(r[j:j + 64], 16) for j in range(2, len(r), 64)])
    return words


def chain_lent(address):
    """(USDC lent now, interest included, APY in percent), read on Base. Raises ChainDown when
    no RPC answers, or Aave's contracts are not the pinned ones."""
    word = lambda a: a[2:].lower().rjust(64, "0")
    calls = [(PROVIDER, "0x026b1d5f"), (POOL, "0x35ea6a75" + word(USDC)), (AUSDC, "0x70a08231" + word(address))]
    err = None
    for url in RPCS:
        try:
            pool, reserve, balance = _batch(url, calls)
            break
        except Exception as e:
            err = e
    else:
        raise ChainDown(str(err)[:200])
    if "0x%040x" % pool[0] != POOL or "0x%040x" % reserve[8] != AUSDC:
        raise ChainDown("Aave's contracts are not the pinned ones")
    rate = reserve[2] / 1e27
    return Decimal(balance[0]) / 10**6, round(((1 + rate / 31536000) ** 31536000 - 1) * 100, 2)


def position(address):
    """{usdc, apy_pct, put_in, earned} for `address`, `usdc` 0 when all of it was taken out, or None
    when it never lent. Raises aavekit.Unavailable when AaveKit cannot say."""
    try:
        usdc, apy = chain_lent(address)
    except ChainDown:
        usdc, apy = aavekit.lent(address)
    try:
        events = aavekit.history(address)
    except aavekit.Unavailable:
        if usdc < aavekit.CENT:
            # Without the history a wallet that took everything out looks like one that never lent.
            raise
        return {"usdc": usdc, "apy_pct": apy, "put_in": None, "earned": None}
    if usdc < aavekit.CENT:
        return {"usdc": Decimal(0), "apy_pct": None, "put_in": None, "earned": None} if events else None
    got = aavekit.split(usdc, events)
    return {"usdc": usdc, "apy_pct": apy,
            "put_in": got["put_in"] if got else None, "earned": got["earned"] if got else None}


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
