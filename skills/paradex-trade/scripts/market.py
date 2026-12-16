"""One Paradex option's live prices, and what it settled at, read straight from Paradex: keyless.

    python3 paradex.py ticker --instrument ETH-USD-25DEC26-3000-P
    python3 paradex.py settlement --instrument ETH-USD-25DEC26-3000-P

ticker: {instrument, index, mark, bid, ask, asOf (ms), expirySec}. `index` is Paradex's own price
for the underlying, the one the option settles against; a side nobody quotes is null. `expirySec`
is the market's own settlement time: a stock, index or commodity option settles at its market's
close, not at the name's 08:00 UTC.

settlement: {price}, the underlying's settlement price, or null while Paradex has not printed it.

Exit 0: JSON on stdout, `ok: true`. Exit 1: Paradex could not be read, never the same as "not settled
yet". Exit 2: Paradex lists no such option. Both print `{ok: false, error}` on stdout, the reason on
stderr too.
"""

import argparse
import calendar
import json
import os
import re
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rail  # noqa: E402
from rail import Unreadable  # noqa: E402

NAME = re.compile(r"^([A-Z0-9]+|k[A-Z0-9]+)-USD-(\d{1,2})([A-Z]{3})(\d{2})-(\d+(?:_\d+)?)-([PC])$")
MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]


class Unknown(ValueError):
    """Paradex lists no such option."""


def parse(name):
    """ETH-USD-25DEC26-3000-C -> {underlying, strike, type, expirySec at the name's 08:00 UTC}, or None.
    A decimal strike is written with "_" (HYPE-USD-6NOV26-72_5-P is the 72.5 put)."""
    m = NAME.match(str(name or ""))
    if not m:
        return None
    underlying, d, mon, yy, strike, kind = m.groups()
    if mon not in MONTHS:
        return None
    try:
        expiry = calendar.timegm((2000 + int(yy), MONTHS.index(mon) + 1, int(d), 8, 0, 0))
        time.gmtime(expiry)
    except (ValueError, OverflowError):
        return None
    value = float(strike.replace("_", "."))
    return {"underlying": underlying, "strike": int(value) if value.is_integer() else value, "type": kind,
            "expirySec": expiry}


def positive(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def market_expiry_sec(market):
    """When the market settles, from its spec's `expiry_at` (ms); None when it states none."""
    try:
        ms = float((market or {}).get("expiry_at"))
    except (TypeError, ValueError):
        return None
    return int(ms // 1000) if ms > 0 else None


def one(path, name):
    body = rail.paradex_request("GET", path, query={"market": name})
    return next((r for r in body.get("results") or [] if r.get("symbol") == name), None)


def ticker(instrument):
    name = instrument.strip().upper()
    if not parse(name):
        raise Unknown("%s is not a Paradex option name like ETH-USD-25DEC26-3000-P" % name)
    market, summary = rail.parallel(lambda: one("/v1/markets", name), lambda: one("/v1/markets/summary", name))
    if not market:
        raise Unknown("Paradex lists no option named %s" % name)
    index, mark = positive((summary or {}).get("underlying_price")), positive((summary or {}).get("mark_price"))
    if not index or mark is None:
        raise Unreadable("Paradex published no index or mark for %s" % name)
    out = {"instrument": name, "index": str(summary["underlying_price"]), "mark": str(summary["mark_price"]),
           "bid": str(summary["bid"]) if positive(summary.get("bid")) else None,
           "ask": str(summary["ask"]) if positive(summary.get("ask")) else None,
           "asOf": int(positive(summary.get("created_at")) or time.time() * 1000)}
    expiry = market_expiry_sec(market)
    if expiry:
        out["expirySec"] = expiry
    return out


def settlement(instrument):
    name = instrument.strip().upper()
    if not parse(name):
        raise Unknown("%s is not a Paradex option name like ETH-USD-25DEC26-3000-P" % name)
    try:
        body = rail.paradex_request("GET", "/v1/markets/settlement-price", query={"market": name})
    except rail.ParadexError as exc:
        # Paradex answers 404 until the option has settled.
        if exc.status == 404:
            return {"price": None}
        raise
    out = {"price": str(body["underlying_twap_price"]) if positive(body.get("underlying_twap_price")) else None}
    expiry = market_expiry_sec(body)
    if expiry:
        out["expirySec"] = expiry
    return out


def main(argv=None):
    parser = rail.Parser(prog="paradex.py", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for cmd in ("ticker", "settlement"):
        p = sub.add_parser(cmd)
        p.add_argument("--instrument", required=True)
        p.add_argument("--venue", choices=["paradex"], default="paradex", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        out = ticker(args.instrument) if args.command == "ticker" else settlement(args.instrument)
    except Unknown as exc:
        return rail.refuse(2, "unknown: %s" % exc)
    except Unreadable as exc:
        return rail.refuse(1, "error: %s" % exc)
    print(json.dumps(rail.read_answer(out)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
