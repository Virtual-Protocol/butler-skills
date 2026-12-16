"""The owner's Paradex account, read straight from Paradex: free USDC, positions, resting orders.

    python3 paradex.py account                  the owner's main wallet
    python3 paradex.py account --wallet 0x...   another Butler wallet the agent controls (a duty's own)

Paradex says keylessly whether a wallet has an account (`exists: false` when it has none). It shows
the account itself only to a key the wallet registered, so the read goes under the trading key in
Butler's vault. One with an account and no key yet answers `{"available": false, "action":
"setup"}` and files nothing: setting the key up is `setup`, on the owner's yes. One that cannot be
read is `{"error"}`, never an empty account.

Every figure is worked out here as Butler's server worked it out, so the agent never multiplies
a per-unit price by a size itself.

Every answer carries `ok`. Exit 0: `ok: true` (it may carry `action: setup`). Exit 1: the account
could not be read, `{ok: false, error}` (the reason on stderr too). Exit 2: refused, nothing read.
"""

import argparse
import decimal
import json
import math
import os
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market  # noqa: E402
import rail  # noqa: E402
from rail import Refused, Unreadable  # noqa: E402

#: The server's "en-GB" short months, which write September as "Sept".
DAY_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sept", "Oct", "Nov", "Dec"]
NAME, SITE = "Paradex", "https://www.paradex.trade"
NEEDS_SETUP = {"action": "setup"}


def num(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def price(value):
    """An absent price is unknown, never zero: a mark of 0 means worthless."""
    if value is None or value == "":
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def js_round(n, places):
    """Math.round(n * 10^places) / 10^places: halves go up, as the server rounds."""
    scale = 10 ** places
    return math.floor(n * scale + 0.5) / scale


def plain(n):
    """A whole number as JavaScript prints it (2050, not 2050.0)."""
    return int(n) if float(n).is_integer() else n


def cents(n):
    return js_round(n, 2)


def down_to_cent(n):
    return math.floor(n * 100 + 1e-6) / 100


def js_str(n):
    """String(n) for a JavaScript number."""
    if isinstance(n, bool) or not isinstance(n, (int, float)):
        return str(n)
    n = float(n)
    if n == int(n) and abs(n) < 1e21:
        return str(int(n))
    text = repr(n)
    if "e" not in text:
        return text
    if 1e-6 <= abs(n) < 1e21:
        return format(decimal.Decimal(text), "f")
    mantissa, exp = text.split("e")
    return "%se%s%s" % (mantissa, "-" if exp.startswith("-") else "+", exp.lstrip("+-").lstrip("0") or "0")


def _locale(n, low, high, grouping=True):
    """toLocaleString("en-US") with low..high fraction digits: ICU rounds the shortest decimal half up."""
    d = decimal.Decimal(repr(float(n))).quantize(decimal.Decimal(1).scaleb(-high), decimal.ROUND_HALF_UP)
    text = format(d, "%s.%df" % ("," if grouping else "", high))
    whole, _, frac = text.partition(".")
    frac = frac.rstrip("0").ljust(low, "0")
    return whole + ("." + frac if frac else "")


def money(n, places=2):
    return "$" + _locale(n, places, places)


def usd(raw):
    """A dollar figure for a line: "?" when the venue sent none, never $0."""
    if raw is None or raw == "":
        return "?"
    n = price(raw)
    return "?" if n is None else "$" + _locale(n, 0, 2)


def dollars(n):
    return money(js_round(n, 0), 0) if n >= 100 else money(n)


def shown(raw):
    return "?" if raw is None or raw == "" else js_str(raw)


def general(n, grouping):
    """toLocaleString with at most 6 significant digits, as the Platforms row writes sizes and strikes."""
    d = decimal.Decimal(repr(float(n)))
    if d == 0:
        return "0"
    d = d.quantize(decimal.Decimal(1).scaleb(d.adjusted() - 5), decimal.ROUND_HALF_UP)
    text = format(d, ",f" if grouping else "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def usd2(n):
    return format(round(n, 2), ",.2f")


def day(expiry_sec):
    t = time.gmtime(expiry_sec)
    return "%d %s %d" % (t.tm_mday, DAY_MONTHS[t.tm_mon - 1], t.tm_year)


def expires_in(expiry_sec, now_ms=None):
    now_ms = time.time() * 1000 if now_ms is None else now_ms
    hours = (expiry_sec * 1000 - now_ms) / 3_600_000
    if hours <= 0:
        return "expired"
    if hours < 48:
        # As the server words it: under an hour reads "in 1 hours".
        whole = math.floor(hours)
        return "in %d hour%s" % (max(1, whole), "" if whole == 1 else "s")
    return "in %d days" % math.floor(hours / 24)


def describe_position(row, parts, now_ms=None):
    """One position (`instrument_name`, `amount`, `average_price`, `mark_price`) as the owner reads it."""
    size = num(row.get("amount"))
    units = abs(size)
    sold = size < 0
    mark, entry = price(row.get("mark_price")), price(row.get("average_price"))
    value = None if mark is None else cents(mark * units)
    cost = None if entry is None else cents(entry * units)
    pnl = None if value is None or cost is None else cents(cost - value if sold else value - cost)
    when = expires_in(parts["expirySec"], now_ms)
    what = "%s %s of the %s %s expiring %s (%s)" % (
        js_str(units), parts["underlying"], dollars(parts["strike"]), "call" if parts["type"] == "C" else "put",
        day(parts["expirySec"]), when)
    summary = ["%s %s" % ("Sold" if sold else "Bought", what)]
    if cost is not None:
        summary.append("%s %s" % ("received" if sold else "paid", money(cost)))
    if value is not None:
        summary.append("buying it back is about %s at mark" % money(value) if sold else "worth %s at mark" % money(value))
    if pnl is not None:
        summary.append("%s %s" % ("down" if pnl < 0 else "up", money(abs(pnl))))
    return {"instrument": row.get("instrument_name"), "size": size, "sizeUnit": parts["underlying"], "contractSize": 1,
            **parts, "markPerUnitUsd": mark, "entryPricePerUnitUsd": entry, "valueUsd": value, "costUsd": cost,
            "pnlUsd": pnl, "expiresIn": when, "summary": ", ".join(summary)}


def resting_reserve(orders, parse):
    """What resting orders hold back: a put sale strike x unfilled, a call sale that much asset, a buy
    price x unfilled (a reduce-only put buy-back is paid by what it frees; a reduce-only sale locks nothing)."""
    usd_held, calls = 0.0, {}
    for o in orders:
        if o["status"] != "open":
            continue
        left = max(0.0, o["size"] - o["filledSize"])
        parts = parse(o["instrument"])
        if not left > 0 or not parts:
            continue
        if o["side"] == "sell":
            if o["reduceOnly"]:
                continue
            if parts["type"] == "P":
                usd_held += parts["strike"] * left
            else:
                calls[parts["underlying"]] = calls.get(parts["underlying"], 0) + left
        elif not (o["reduceOnly"] and parts["type"] == "P"):
            usd_held += o["limitPricePerUnitUsd"] * left
    return js_round(usd_held, 6), calls


def platform_line(order, parse):
    """The line the order's Platforms row shows (as Butler's server wrote it), which the
    options-account duty copies word for word."""
    left = max(0.0, order["size"] - order["filledSize"])
    parts = parse(order["instrument"])
    if order["status"] != "open" or not left > 0 or not parts:
        return None
    title = " ".join([
        "Buying" if order["side"] == "buy" else "Selling", general(left, False), parts["underlying"],
        general(parts["strike"], True), "call" if parts["type"] == "C" else "put"])
    held, calls = resting_reserve([order], parse)
    held_back = "$" + usd2(held) if held > 0 else ", ".join("%s %s" % (general(u, False), a) for a, u in calls.items())
    details = [{"label": "Limit", "value": "$%s each" % usd2(order["limitPricePerUnitUsd"])}]
    if order["filledSize"] > 0:
        details.append({"label": "Filled", "value": "%s of %s" % (general(order["filledSize"], False),
                                                                  general(order["size"], False))})
    if held_back:
        details.append({"label": "Held back", "value": held_back})
    return {"title": title, "subtitle": order["instrument"], "valueUsd": round(held, 2) if held > 0 else None,
            "status": "Resting", "details": details}


def resting_order_lines(account):
    orders = account.get("openOrders") or []
    if not orders:
        return []
    return ["resting orders (%s held back until they fill or are cancelled):" % usd(account.get("reservedForOrdersUsd"))] + [
        "  %s: %s %s %s at %s %s, %s filled%s" % (
            o["orderId"], o["side"], js_str(o["size"]), o["instrument"], money(o["limitPricePerUnitUsd"]),
            "or more" if o["side"] == "sell" else "or less", js_str(o["filledSize"]), ", closing" if o["reduceOnly"] else "")
        for o in orders]


def with_lines(orders, parse):
    return [{**o, "platformLine": platform_line(o, parse)} for o in orders]


def position_lines(account, none):
    positions = account.get("positions") or []
    return [none if not positions else "positions:"] + [
        "  %s: %s" % (shown(p.get("instrument")), shown(p.get("summary"))) for p in positions]


def paradex_parts(name):
    return market.parse(str(name))


def paradex_order(row):
    """One Paradex order row in the account's terms. Paradex closes an order as CLOSED whatever ended
    it, so a closed order with nothing left is filled and one with some left was cancelled (or
    expired, when that is the reason)."""
    size = num(row.get("size"))
    remaining = num(row.get("remaining_size")) if row.get("remaining_size") not in (None, "") else size
    reason = str(row["cancel_reason"]) if row.get("cancel_reason") else None
    if row.get("status") != "CLOSED":
        status = "open"
    elif remaining <= 1e-9:
        status = "filled"
    else:
        status = "expired" if reason and "EXPIR" in reason else "cancelled"
    filled = round((size - remaining) * 1e9) / 1e9
    avg = price(row.get("avg_fill_price"))
    return {"orderId": str(row.get("id") or ""), "instrument": str(row.get("market") or ""),
            "side": "buy" if row.get("side") == "BUY" else "sell", "size": size, "filledSize": filled,
            "limitPricePerUnitUsd": num(row.get("price")),
            "reduceOnly": isinstance(row.get("flags"), list) and "REDUCE_ONLY" in row["flags"],
            "status": status, "grossUsd": None if avg is None else avg * filled,
            # On Paradex the fee is on the fills, not the order.
            "feeUsd": None, "cancelReason": reason, "accountId": None}


def paradex_cash(balance, positions, locked_for_puts, free_collateral):
    """Paradex books an option's premium into the balance only when the position closes: while it
    is open the balance still holds a bought option's cost (and lacks a sold one's premium). So
    `usdc` settles each open premium at its entry, and `free` is never more than Paradex's own
    `free_collateral` (read raw, a withdrawal of a bought call's margin reverted on Paraclear,
    mainnet 2026-10-22). `exact` is the same figure to USDC's 6 decimals, rounded down: what a
    withdrawal takes, so no sub-cent dust is left behind."""
    held = sum(p["size"] * (p["entryPricePerUnitUsd"] or 0) for p in positions)
    usdc = round((balance - held) * 1e6) / 1e6
    free = usdc - locked_for_puts
    free = free if free_collateral is None else min(free, free_collateral)
    return {"usdc": usdc, "free": down_to_cent(free), "exact": max(0.0, math.floor(free * 1e6 + 1e-6) / 1e6)}


def empty_view():
    return {"exists": False, "address": None, "usdc": 0, "lockedForPutsUsd": 0, "freeForNewPutsUsd": 0,
            "freeUsdc": 0, "positions": [], "freeCollateralUsd": None, "accountValueUsd": None, "otherPositions": 0,
            "worthUsd": None, "reservedForOrdersUsd": 0, "openOrders": []}


def read_cred(wallet, address):
    """The trading key for this account, or NEEDS_SETUP: a read never files a card."""
    cred = rail.load_cred(wallet)
    if not rail.ready(cred) or str(cred.get("account")).lower() != address.lower():
        return NEEDS_SETUP
    return cred


def public_one(path, name):
    body = rail.paradex_request("GET", path, query={"market": name})
    return next((r for r in body.get("results") or [] if r.get("symbol") == name), None)


#: Pages of option fills a settlement read takes at most; past it the fills are left unread.
FILL_PAGES = 10


def option_fills(get, since_ms):
    """The account's option fills since `since_ms`, newest first, as {market, side, size, price, fee,
    type}; None when they could not all be read inside FILL_PAGES."""
    out, cursor = [], None
    for _ in range(FILL_PAGES):
        query = {"asset_kind": "OPTION", "start_at": str(int(since_ms)), "page_size": "100"}
        if cursor:
            query["cursor"] = cursor
        page = get("/v1/fills", query)
        for f in page.get("results") or []:
            if isinstance(f, dict) and f.get("market"):
                out.append({"market": str(f["market"]), "side": str(f.get("side") or "").upper(),
                            "size": num(f.get("size")), "price": num(f.get("price")), "fee": num(f.get("fee")),
                            "type": str(f.get("fill_type") or "FILL").upper()})
        cursor = page.get("next")
        if not cursor:
            return out
    return None


def read_paradex(wallet, now_ms=None, fills_since_ms=None, jwt=None):
    """The account read. With `fills_since_ms`, `optionFills` also lists its option fills since then
    (None when they could not be read). `jwt`: the wallet's own sign-in, where this skill holds no key."""
    body = {"wallet": wallet}
    status = rail.onboarding(wallet)
    if not status["exists"]:
        body["account"] = empty_view()
        return body
    if jwt is None:
        cred = read_cred(wallet, status["address"])
        if cred is NEEDS_SETUP:
            return {**body, **NEEDS_SETUP}
        try:
            jwt = rail.subkey_jwt(cred)
        except rail.KeyRefused as exc:
            return {**body, **NEEDS_SETUP, "reason": str(exc)}
    get = lambda path, query=None: rail.paradex_request("GET", path, jwt=jwt, query=query)
    # Resting orders hold collateral back, so an unreadable list fails the read: never "none".
    balances, positions_body, summary, orders_body = rail.parallel(
        lambda: get("/v1/balance"), lambda: get("/v1/positions"), lambda: get("/v1/account"),
        lambda: get("/v1/orders"))
    # Paradex reports it unrounded (mainnet: "9.863252266134864"); USDC has 6 decimals.
    usdc = round(num(next((b.get("size") for b in balances.get("results") or [] if b.get("token") == "USDC"), 0))
                 * 1e6) / 1e6
    open_rows = [p for p in positions_body.get("results") or [] if p.get("status") != "CLOSED" and num(p.get("size"))]
    options = [(p, paradex_parts(p.get("market"))) for p in open_rows]
    options = [(p, parts) for p, parts in options if parts]

    def priced(item):
        name = item[0]["market"]
        s, m = rail.parallel(lambda: public_one("/v1/markets/summary", name),
                             lambda: public_one("/v1/markets", name))
        return (s or {}).get("mark_price"), market.market_expiry_sec(m)

    marks = rail.parallel(*[(lambda it=it: priced(it)) for it in options]) if options else []
    positions = []
    for (row, parts), (mark, expiry) in zip(options, marks):
        units = abs(num(row.get("size")))
        positions.append(describe_position(
            {"instrument_name": row["market"], "amount": -units if row.get("side") == "SHORT" else units,
             "average_price": row.get("average_entry_price"), "mark_price": mark},
            {**parts, "expirySec": expiry or parts["expirySec"]}, now_ms))
    locked = sum(p["strike"] * -p["size"] for p in positions if p["type"] == "P" and p["size"] < 0)
    orders = [o for o in (paradex_order(r) for r in orders_body.get("results") or [])
              if o["status"] == "open" and paradex_parts(o["instrument"])]
    reserve, _ = resting_reserve(orders, paradex_parts)
    free_collateral = price(summary.get("free_collateral"))
    cash = paradex_cash(usdc, positions, locked + reserve, free_collateral)
    body["account"] = {
        "exists": True, "address": status["address"], "usdc": cash["usdc"], "lockedForPutsUsd": locked,
        "freeForNewPutsUsd": cash["free"], "freeUsdc": cash["exact"], "positions": positions, "freeCollateralUsd": free_collateral,
        "accountValueUsd": price(summary.get("account_value")), "otherPositions": len(open_rows) - len(options),
        # Paradex's own account_value: the whole account at mark, cash included.
        "worthUsd": price(summary.get("account_value")), "reservedForOrdersUsd": reserve,
        "openOrders": with_lines(orders, paradex_parts)}
    if fills_since_ms is not None:
        try:
            body["optionFills"] = option_fills(get, fills_since_ms)
        except (rail.ParadexError, Unreadable, OSError, ValueError):
            body["optionFills"] = None
    return body


def paradex_lines(body):
    lines = ["wallet %s (Paradex)" % shown(body.get("wallet"))]
    a = body.get("account") or {}
    if a.get("exists") is not True:
        lines.append("No Paradex account yet: `setup` opens it, then the first deposit funds it.")
        return lines
    lines.append("Paradex account %s: %s USDC, %s free for new puts (%s locked for open puts)" % (
        shown(a.get("address")), shown(a.get("usdc")), usd(a.get("freeForNewPutsUsd")), usd(a.get("lockedForPutsUsd"))))
    lines += position_lines(a, "positions: none")
    lines += resting_order_lines(a)
    if num(a.get("otherPositions")) > 0:
        lines.append("%s non-option position(s) are open on this account and share its margin." % a["otherPositions"])
    return lines


def read(wallet):
    """The account, or why it is not here."""
    head = {"venue": "paradex", "name": NAME, "site": SITE}
    try:
        body = read_paradex(wallet)
    except (Unreadable, Refused, OSError, ValueError, KeyError, TypeError) as exc:
        why = " ".join(str(exc).split()) or type(exc).__name__
        return {**head, "available": False, "error": why,
                "lines": ["Paradex could not be read: %s. This is NOT an empty account." % why]}
    if body.get("action") == "setup":
        return {**head, "available": False, **body,
                "lines": ["Paradex holds an account for this wallet, but Butler has no trading key for it yet: "
                          "`setup` sets one up, on the owner's yes. Nothing was read."]}
    return {**head, "available": True, **body, "lines": paradex_lines(body)}


def compact(body):
    """`lines` retells the fields, so it stays only on an account that was not read, where it is the reason."""
    return {k: v for k, v in body.items() if not (k == "lines" and body.get("available"))}


def layout(value, indent=0, width=120):
    """JSON a reader can scan: an object or list that fits on a line stays on one, and a list of
    objects (positions, orders) gets one line per item, so no field is dropped and lines stay few."""
    flat = json.dumps(value)
    rows = isinstance(value, list) and any(isinstance(v, dict) for v in value)
    if not isinstance(value, (dict, list)) or not value or (len(flat) <= width and not rows):
        return flat
    pad = " " * (indent + 2)
    if isinstance(value, list):
        items = [json.dumps(v) if rows else layout(v, indent + 2, width) for v in value]
        return "[\n%s\n%s]" % (",\n".join(pad + i for i in items), " " * indent)
    items = ["%s%s: %s" % (pad, json.dumps(k), layout(v, indent + 2, width)) for k, v in value.items()]
    return "{\n%s\n%s}" % (",\n".join(items), " " * indent)


def main(argv=None):
    parser = rail.Parser(prog="paradex.py account", description=__doc__.split("\n")[0])
    parser.add_argument("--wallet", help="another Butler wallet the agent controls, such as a duty's own")
    parser.add_argument("--full", action="store_true", help="indented, with the lines")
    # A duty passes it on every command; a read signs nothing.
    parser.add_argument("--auto-execute", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.wallet:
            if not rail.ADDRESS.match(args.wallet):
                raise Refused("--wallet takes a 0x address")
            wallet = rail.checksummed(args.wallet)
        else:
            wallet = rail.wallet_of_owner()
        body = read(wallet)
        if body.get("available"):
            rail.note_expiries(wallet, body.get("account"))
    except Refused as exc:
        return rail.refuse(2, "refused: %s" % exc)
    except Unreadable as exc:
        return rail.refuse(1, "error: %s" % exc)
    if body.get("error"):
        # Read, but not the account: the reason stays in `lines`, and the answer is a failed read.
        print("error: %s" % body["error"], file=sys.stderr)
        body = {**rail.envelope(1, None, "error: %s" % body["error"]),
                **{k: v for k, v in body.items() if k != "error"}}
    else:
        body = rail.read_answer(body)
    print(json.dumps(body, indent=2) if args.full else layout(compact(body)))
    return 1 if not body["ok"] else 0


if __name__ == "__main__":
    sys.exit(main())
