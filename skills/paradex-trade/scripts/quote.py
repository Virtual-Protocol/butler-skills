"""Screen and quote options on Paradex, from its public API.

Four sides:

  sell    a put sold short, fully collateralised in USDC, for income (cash_secured_put)
  buy     one call or put bought outright: the most it can lose is what it costs
  close   sell back an option the owner bought, before expiry
  buyback buy back a put the owner sold, before expiry

Paradex holds USDC only, so no covered call: a call is only ever bought.

Read-only. Prices come from Paradex's public API. Virtuals takes no platform fee on Paradex
(`platform_fee_usd` 0). Trading is paradex.py's own commands, never this file.

The model never picks an instrument, a strike or a price. It passes an
intent - side, product, underlying, money, tenor, strike rule - and gets back
a quote object with every number already fixed, including the bounds the
trade command takes.

Usage (through paradex.py):
    paradex.py screen [--tenor monthly] [--collateral 5000]
    paradex.py quote --product cash_secured_put --underlying ETH \
        --collateral 5000 [--tenor monthly] [--otm-pct 10 | --delta 0.20]
    paradex.py quote --side buy --product call --underlying ETH \
        --budget 200 [--tenor monthly] [--otm-pct 5 | --delta 0.30]
    paradex.py quote --side buy --product put --underlying ETH --size 1
    paradex.py quote --side close --instrument ETH-USD-25DEC26-3600-C --size 0.5
    paradex.py quote --side buyback --instrument ETH-USD-25DEC26-2300-P --size 2 \
        [--premium-received 61.40]
    paradex.py minimum --underlying ETH [--tenor monthly | --expiry 2026-12-25] [--strike 2100]
    paradex.py chain --underlying ETH [--tenor monthly | --expiry 2026-12-25] [--type P]
    paradex.py chain

A buy or sell quote and chain take --expiry YYYY-MM-DD for the day the owner named,
and a buy or sell quote --strike for the strike they named.
"""

import argparse
import concurrent.futures
import datetime
import json
import math
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rail  # noqa: E402

PARADEX = "https://api.prod.paradex.trade/v1"
UA = "butler-paradex-trade/0.1"

V = {"id": "paradex", "name": "Paradex"}
# The Virtuals platform fee: none on Paradex. Kept as a field so every quote says 0.
PLATFORM = {"rate": 0.0}

# Who else offers an open, for the one line a reply ends with: the owner named Paradex, so
# they hear the others exist and choose, never which is better.
OPENS = {"put_sale": ("Derive", "Paradex", "Rysk"), "buy": ("Derive", "Paradex")}


def others_line(venue, trade):
    others = [v for v in OPENS[trade] if v.lower() != venue]
    if not others:
        return None
    one = len(others) == 1
    names = others[0] if one else "%s and %s" % (", ".join(others[:-1]), others[-1])
    does = ("sells puts" if one else "sell puts") if trade == "put_sale" else ("offers options" if one else "offer options")
    return "%s %s too; want me to quote %s?" % (names, does, "it" if one else "them")


# A sell or a buy warns past the first figure and is held back past the second,
# a safeguard the owner may waive in chat. The spread is measured as the share
# of the option's value given away (bid under mark, ask over it), not in vol
# points: at the 75-120% vols of alts and stocks a 5-point gap is a small spread.
# Under SPREAD_MIN_USD given away, the share is left alone: on a cheap option one
# price tick is already a large share of it. See README.md, Measurements.
SPREAD_WARN_SHARE = 0.10
SPREAD_GUARD_SHARE = 0.20
SPREAD_MIN_USD = 1.00
FEE_WARN_SHARE = 0.15
FEE_GUARD_SHARE = 0.30
SAFEGUARDS = ("spread", "fees")
# A close or a buy-back only ever warns, past this many vol points.
MAX_VOL_GAP_PTS = 5.0
MAX_FEE_DRAG = FEE_WARN_SHARE
MIN_PREMIUM_USD = 1.00
QUOTE_TTL_SEC = 60
# --min-premium is set this far under the quoted net, so ordinary movement
# between quote and approval does not fail the fill.
MIN_PREMIUM_SHARE = 0.95
# --max-cost is set this far over the quoted total for a buy or a buy-back, and a buy is
# sized so that ceiling still fits the owner's budget.
MAX_COST_HEADROOM = 1.05
# A sold put's bad case is said as a dollar loss at this fall from spot, so the
# model never has to compute one; 25% sits well past the default 10% OTM strike.
BAD_CASE_FALL = 0.25
#: Where the loss is said when that fall stays above the strike, under the strike by this much.
BELOW_STRIKE_FALL = 0.10


# What each ticker is, since Paradex's API does not say (it tags its stocks,
# indices and commodities alike as "RWA"). Every underlying Derive or Paradex
# listed on 2026-10-26, from Paradex's instrument docs and the Pyth feed each
# one prices from. Never fill a gap by searching the ticker: Pyth's CL is
# Colgate-Palmolive, where Paradex's CL is crude oil. Unknown: name and kind null.
KNOWN = {
    "AAVE": ("Aave", "crypto"), "ADA": ("Cardano", "crypto"),
    "AERO": ("Aerodrome", "crypto"), "AVAX": ("Avalanche", "crypto"),
    "BNB": ("BNB", "crypto"), "BTC": ("Bitcoin", "crypto"),
    "CC": ("Canton", "crypto"), "DIME": ("DIME, Paradex's token", "crypto"),
    "DOGE": ("Dogecoin", "crypto"), "ENA": ("Ethena", "crypto"),
    "ETH": ("Ethereum", "crypto"), "ETHFI": ("ether.fi", "crypto"),
    "GRAM": ("Gram (formerly Toncoin)", "crypto"), "HYPE": ("Hyperliquid", "crypto"),
    "JTO": ("Jito", "crypto"), "JUP": ("Jupiter", "crypto"),
    "KAITO": ("Kaito", "crypto"), "LDO": ("Lido DAO", "crypto"),
    "LINK": ("Chainlink", "crypto"), "LIT": ("Lighter", "crypto"),
    "LTC": ("Litecoin", "crypto"), "MON": ("Monad", "crypto"),
    "MORPHO": ("Morpho", "crypto"), "NEAR": ("NEAR Protocol", "crypto"),
    "ONDO": ("Ondo", "crypto"), "PAXG": ("PAX Gold, a gold-backed token", "crypto"),
    "PENDLE": ("Pendle", "crypto"), "PUMP": ("Pump.fun", "crypto"),
    "PYTH": ("Pyth Network", "crypto"), "SOL": ("Solana", "crypto"),
    "STRK": ("Starknet", "crypto"), "SUI": ("Sui", "crypto"),
    "TAO": ("Bittensor", "crypto"), "TRUMP": ("Official Trump", "crypto"),
    "TRX": ("TRON", "crypto"), "UNI": ("Uniswap", "crypto"),
    "VVV": ("Venice", "crypto"), "WLFI": ("World Liberty Financial", "crypto"),
    "XAUT": ("Tether Gold, a gold-backed token", "crypto"), "XMR": ("Monero", "crypto"),
    "XPL": ("Plasma", "crypto"), "XRP": ("XRP", "crypto"), "ZEC": ("Zcash", "crypto"),
    "kPEPE": ("Pepe, per 1,000 PEPE", "crypto"), "kSHIB": ("Shiba Inu, per 1,000 SHIB", "crypto"),
    "CRCL": ("Circle Internet Group", "stock"), "GOOGL": ("Alphabet, class A", "stock"),
    "INTC": ("Intel", "stock"), "META": ("Meta Platforms", "stock"),
    "MRVL": ("Marvell Technology", "stock"), "MSFT": ("Microsoft", "stock"),
    "MSTR": ("Strategy (MicroStrategy)", "stock"), "MU": ("Micron Technology", "stock"),
    "NVDA": ("NVIDIA", "stock"), "SNDK": ("Sandisk", "stock"),
    "SPCX": ("SpaceX", "stock"), "TSLA": ("Tesla", "stock"),
    "DRAM": ("Roundhill Memory ETF", "etf"), "EWY": ("iShares MSCI South Korea ETF", "etf"),
    "US500": ("US 500, the S&P 500", "index"), "US100": ("US 100, the Nasdaq-100", "index"),
    "CL": ("WTI crude oil", "commodity"), "BZ": ("Brent crude oil", "commodity"),
    "NG": ("Henry Hub natural gas", "commodity"), "XAU": ("Gold", "commodity"),
    "XAG": ("Silver", "commodity"), "XPT": ("Platinum", "commodity"),
    "XCU": ("Copper", "commodity"),
}

TENOR_DAYS = {"weekly": 9, "monthly": 24, "quarterly": 80}


class VenueError(Exception):
    pass


class TransportError(Exception):
    pass


def get(path, query, tries=3):
    """GET one public Paradex path. A 4xx is Paradex's answer: asking again changes nothing."""
    last = None
    url = "%s%s?%s" % (PARADEX, path, urllib.parse.urlencode(query))
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            last = "HTTP %s" % exc.code
            if 400 <= exc.code < 500 and exc.code != 429:
                raise TransportError(last)
        except Exception as exc:  # noqa: BLE001 - retried, then surfaced
            last = exc
        if attempt < tries - 1:
            time.sleep(1.2 * (attempt + 1))
    raise TransportError("%s failed: %s" % (path, last))


def num(x):
    """Paradex sends numbers as strings, and nulls for an empty side."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) else 0.0


def bad_case(underlying, spot, strike, size, net):
    """A sold put at a BAD_CASE_FALL fall from spot, the premium counted, and the sentence that says it.
    A strike under that fall owes nothing there, so the sentence also gives the loss BELOW_STRIKE_FALL
    under the strike: never a fall with no loss as the whole bad case, nor a negative loss."""
    fall, low = int(BAD_CASE_FALL * 100), spot * (1 - BAD_CASE_FALL)
    loss = rnd(max(strike - low, 0.0) * size - net, 2)
    at, k, n = "${:,.2f}".format(low), "${:,.2f}".format(strike), ("%f" % size).rstrip("0").rstrip(".")
    if loss > 0:
        line = "If %s falls %d%% to %s, you still pay %s each for %s %s, and you are down about $%.2f, even after " \
               "the premium." % (underlying, fall, at, k, n, underlying, loss)
    else:
        line = "If %s falls %d%% to %s, %s." % (
            underlying, fall, at, "it is still above the %s strike and you keep the premium" % k if low >= strike
            else "the premium still covers what you owe")
        under = strike * (1 - BELOW_STRIKE_FALL)
        while (strike - under) * size <= net:
            under -= strike * BELOW_STRIKE_FALL
            if under <= 0:
                return {"fall_pct": fall, "price": rnd(low, 6), "loss_usd": loss, "line": line}
        line += " At $%s you would be down about $%.2f, even after the premium." % (
            "{:,.2f}".format(under), (strike - under) * size - net)
    return {"fall_pct": fall, "price": rnd(low, 6), "loss_usd": loss, "line": line}


def rnd(v, places):
    # Half-up, so the numbers match Butler's server's quote engine to the cent.
    f = 10 ** places
    return math.floor(v * f + 0.5) / f


def plain(v):
    """A number the way a person writes it: 0.1, 2.17, 82.8, 3."""
    return str(int(v)) if float(v).is_integer() else repr(float(v))


def iso(sec):
    return datetime.datetime.fromtimestamp(int(sec), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


#: Concurrent public reads, for the reads that are one per market.
READ_WORKERS = 6
_CACHE, _CACHE_LOCK = {}, threading.Lock()


def in_parallel(fn, items):
    """`fn` over `items` on READ_WORKERS threads, the answers in the items' order."""
    items = list(items)
    if len(items) < 2:
        return [fn(i) for i in items]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(READ_WORKERS, len(items))) as pool:
        return list(pool.map(fn, items))


def once(key, read):
    """One read a run, however many threads ask for it."""
    with _CACHE_LOCK:
        lock = _CACHE.setdefault(("lock",) + key, threading.Lock())
    with lock:
        if key not in _CACHE:
            _CACHE[key] = read()
    return _CACHE[key]


# Paradex answers are reshaped into the fields the quote functions read: an instrument
# (`option_details`, `amount_step`, `minimum_amount`, fees) and a ticker (b/B bid, a/A ask, M
# mark, I index, and option_pricing bi/ai/i IVs and d delta).

def summaries():
    """Every Paradex market's summary in one read, once per run."""
    def read():
        rows = get("/markets/summary", {"market": "ALL"}).get("results") or []
        return {r.get("symbol"): r for r in rows}
    return once(("summaries",), read)


def option_markets(base=None):
    """Every option market Paradex lists (on one underlying), read once per run."""
    query = {"asset_kind": "OPTION"}
    if base:
        query["base_asset"] = base
    return once(("markets", base), lambda: get("/markets", query).get("results") or [])


def inst_of(m):
    fees = m.get("fee_config") or {}
    # Butler's orders go out as Retail (Paradex's interactive flow), so the retail schedule applies.
    fee = ((fees.get("interactive_fee") or fees.get("api_fee") or {}).get("taker_fee")) or {}
    return {
        "instrument_name": m["symbol"],
        "is_active": True,
        "option_details": {
            "strike": m.get("strike_price"),
            "expiry": int(m["expiry_at"]) // 1000,
            "option_type": "C" if m.get("option_type") == "CALL" else "P",
        },
        "amount_step": m.get("order_size_increment"),
        "tick_size": m.get("price_tick_size"),
        # Raised to Paradex's minimum notional once the index is known (set_minimum).
        "minimum_amount": m.get("order_size_increment"),
        "min_notional": m.get("min_notional"),
        # Paradex charges no base fee; its taker fee is a rate on the underlying's notional,
        # capped at a share of the premium.
        "base_fee": "0",
        "taker_fee_rate": fee.get("fee"),
        "mark_price_fee_rate_cap": fee.get("fee_cap"),
        "price_band": m.get("price_bands_width"),
    }


def ticker_of(s, inst):
    """A side priced outside the market's price band cannot be taken (an order may pay at most
    mark x (1 + band), and sell at no less than mark x (1 - band)), so it is dropped, as if the
    book had none."""
    greeks = s.get("greeks") or {}
    bid, ask, mark, band = num(s.get("bid")), num(s.get("ask")), num(s.get("mark_price")), num(inst.get("price_band"))
    bid_ok = not (band > 0 and mark > 0 and bid < mark * (1 - band))
    ask_ok = not (band > 0 and mark > 0 and ask > mark * (1 + band))
    return {
        "b": s.get("bid") if bid_ok else None, "B": s.get("bid_size") if bid_ok else None,
        "a": s.get("ask") if ask_ok else None, "A": s.get("ask_size") if ask_ok else None,
        "M": s.get("mark_price"), "I": s.get("underlying_price"),
        "option_pricing": {"bi": s.get("bid_iv"), "ai": s.get("ask_iv"),
                           "i": s.get("mark_iv"), "d": greeks.get("delta", s.get("delta"))},
    }


def set_minimum(inst, index):
    """Paradex takes an order of at least `min_notional` dollars of the underlying."""
    step, floor = num(inst.get("amount_step")), num(inst.get("min_notional"))
    if step > 0 and index > 0:
        inst["minimum_amount"] = round(max(step, math.ceil(floor / index / step - 1e-9) * step), 8)


def active_options(currency, opt_type):
    """Order-book options only: an RFQ-only market cannot be traded at a book price."""
    now = time.time()
    return [inst_of(m) for m in option_markets(currency)
            if m.get("trading_mode") == "STANDARD" and m.get("expiry_at")
            and int(m["expiry_at"]) / 1000.0 > now
            and ("C" if m.get("option_type") == "CALL" else "P") == opt_type]


def listed():
    """Every underlying Paradex has order-book options on, and its expiries, by its own ticker,
    with what KNOWN says it is."""
    now = time.time()
    found = {}
    try:
        for m in option_markets():
            exp = int(m.get("expiry_at") or 0) // 1000
            if m.get("trading_mode") == "STANDARD" and exp > now:
                found.setdefault(m.get("base_currency"), set()).add(exp)
    except Exception as exc:  # noqa: BLE001 - transport or a malformed answer
        raise VenueError("could not list %s's options: %s" % (V["name"], exc))
    return [{"underlying": u, "name": KNOWN.get(u, (None, None))[0],
             "kind": KNOWN.get(u, (None, None))[1],
             "expiries": [iso(e) for e in sorted(es)]}
            for u, es in sorted(found.items()) if u]


def pick_expiry(insts, tenor, now, on=None):
    """The listed expiry nearest the tenor's target, never one inside 24 hours, or
    the one on the day the owner named (`on`, YYYY-MM-DD, UTC), never one inside the hour."""
    exps = sorted({i["option_details"]["expiry"] for i in insts})
    if on:
        day = lambda e: datetime.datetime.fromtimestamp(int(e), datetime.timezone.utc).strftime("%Y-%m-%d")
        hit = [e for e in exps if day(e) == on and e - now >= 3600]
        if hit:
            return hit[0]
        listed = sorted({day(e) for e in exps if e - now >= 3600})
        raise VenueError("%s lists no expiry on %s; it lists %s"
                         % (V["name"], on, ", ".join(listed) or "none"))
    want = TENOR_DAYS.get(tenor, TENOR_DAYS["monthly"])
    exps = [e for e in exps if (e - now) / 86400.0 >= 1.0]
    if not exps:
        raise VenueError("no expiry more than a day out")
    return min(exps, key=lambda e: abs((e - now) / 86400.0 - want))


def taker_fee(inst, index, size, mark):
    """base + min(taker rate x index notional, cap x premium). Matched a live fill to the cent."""
    return num(inst.get("base_fee")) + min(
        num(inst.get("taker_fee_rate")) * index * size,
        num(inst.get("mark_price_fee_rate_cap")) * mark * size)


def platform_rate():
    """Virtuals takes no platform fee on Paradex."""
    return 0.0


def platform_fee(premium):
    """The Virtuals platform fee on this premium: 0 on Paradex."""
    return max(0.0, math.ceil(premium * PLATFORM["rate"] * 1e6 - 1e-6) / 1e6)


def fee_fields(venue_fee, ours):
    """The fee the owner pays and its two parts, which add up to it to the cent
    (the venue's is the rest, as on the card)."""
    fee, mine = rnd(venue_fee + ours, 2), rnd(ours, 2)
    return {"fee_usd": fee, "venue_fee_usd": rnd(fee - mine, 2), "platform_fee_usd": mine}


def load_chain(underlying, opt_type, tenor, now, on=None):
    try:
        insts = active_options(underlying, opt_type)
        if not insts:
            raise VenueError("%s has no active %s options on %s"
                             % (underlying, "put" if opt_type == "P" else "call", V["name"]))
        expiry = pick_expiry(insts, tenor, now, on)
        sums = summaries()
        tickers = {i["instrument_name"]: ticker_of(sums[i["instrument_name"]], i) for i in insts
                   if i["option_details"]["expiry"] == expiry and i["instrument_name"] in sums}
    except VenueError:
        raise
    except Exception as exc:  # noqa: BLE001 - transport or a malformed answer
        raise VenueError("could not read %s's %s options: %s" % (V["name"], underlying, exc))
    chain = [i for i in insts
             if i["option_details"]["expiry"] == expiry and i["instrument_name"] in tickers]
    if not chain:
        raise VenueError("no %s prices published for that expiry" % underlying)
    for i in chain:
        set_minimum(i, num(tickers[i["instrument_name"]].get("I")))
    return expiry, chain, tickers


def pct(share):
    return int(math.floor(share * 100 + 0.5))


def check_spread(q, share, given_usd, text):
    """Warn past SPREAD_WARN_SHARE, hold back past SPREAD_GUARD_SHARE."""
    if given_usd < SPREAD_MIN_USD or share <= SPREAD_WARN_SHARE:
        return
    said = text % (pct(share), given_usd)
    if share > SPREAD_GUARD_SHARE:
        q["safeguards"].append({"id": "spread", "text": "%s (safeguard: %d%%)" % (said, pct(SPREAD_GUARD_SHARE))})
    else:
        q["warnings"].append(said)


def check_fees(q, drag):
    """Warn past FEE_WARN_SHARE of the premium, hold back past FEE_GUARD_SHARE."""
    if drag > FEE_GUARD_SHARE:
        q["safeguards"].append({"id": "fees", "text": "fees are %d%% of the premium (safeguard: %d%%)"
                                % (pct(drag), pct(FEE_GUARD_SHARE))})
    elif drag > FEE_WARN_SHARE:
        q["warnings"].append("fees are %d%% of the premium: a bigger ticket or a longer tenor "
                             "keeps more of it" % pct(drag))


def settle(q, waived):
    """Tradeable once nothing the venue refuses is left and every safeguard is
    waived. `waive` is what the open or buy passes on to `--waive`."""
    for sg in q["safeguards"]:
        sg["waived"] = sg["id"] in waived
    held = [sg for sg in q["safeguards"] if not sg["waived"]]
    q["tradeable"] = not q["reasons"] and not held
    q["waivable"] = not q["reasons"] and bool(held)
    passed = [sg["id"] for sg in q["safeguards"] if sg["waived"]]
    if passed and q["tradeable"]:
        q["waive"] = ",".join(passed)
    return q


RFQ_OFFER = ("I can also ask the market makers for a price instead of taking the order book "
             "(RFQ): they get 20 seconds to quote inside your limit, and if none does, nothing "
             "trades. Order book or RFQ?")


def offer_rfq(q):
    """Makers may beat a book that is wide or holds less than the size. They may not
    quote the smallest order at all, and a quote the venue refuses has no bound to
    quote inside, so neither gets the offer."""
    size = q.get("size") or 0
    if q.get("reasons") or size <= 0 or size == q.get("min_size"):
        return q
    said = q.get("warnings", []) + [sg["text"] for sg in q.get("safeguards", [])]
    if any(" wide" in s or "is only" in s and "contracts" in s for s in said):
        q["rfq_offer"] = RFQ_OFFER
    return q


def build_quote(product, underlying, collateral_usd, tenor="monthly",
                otm_pct=10.0, target_delta=None, on=None, strike=None, waived=(), max_delta=None):
    if product != "cash_secured_put":
        raise VenueError("Paradex holds USDC only: a sale is a cash_secured_put, not %r" % product)
    opt_type = "P" if product == "cash_secured_put" else "C"
    underlying = underlying.strip().upper()
    now = time.time()

    expiry, chain, tickers = load_chain(underlying, opt_type, tenor, now, on)
    spot = num(tickers[chain[0]["instrument_name"]].get("I"))

    inst = strike_for(chain, tickers, opt_type, spot, otm_pct, target_delta, strike, max_delta)

    t = tickers[inst["instrument_name"]]
    op = t.get("option_pricing") or {}
    strike = num(inst["option_details"]["strike"])
    step = num(inst.get("amount_step"))
    min_amt = num(inst.get("minimum_amount"))

    # Size is whatever the collateral FULLY covers, never more. Paradex is a
    # margin venue and will happily carry an uncollateralised short.
    per_unit = strike if opt_type == "P" else spot
    size = round(math.floor(collateral_usd / per_unit / step + 1e-9) * step, 8) if step > 0 else 0.0
    bid, bid_sz, mark = num(t.get("b")), num(t.get("B")), num(t.get("M"))
    bid_iv, mark_iv = num(op.get("bi")), num(op.get("i"))
    dte = (expiry - now) / 86400.0
    locked_usd = rnd(size * per_unit, 2)

    q = {
        "product": product,
        "venue": V["id"],
        "underlying": underlying,
        "instrument": inst["instrument_name"],
        "spot": rnd(spot, 6),
        "strike": strike,
        "pct_otm": rnd((strike / spot - 1) * 100, 2) if spot else 0.0,
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd(dte, 2),
        "size": size,
        "min_size": min_amt,
        "size_step": step,
        "delta": rnd(num(op.get("d")), 4),
        # amount is what `open --max-collateral` takes: USDC for a
        # put, units of the asset for a call. usd is its dollar value.
        "collateral": {
            "asset": "USDC" if opt_type == "P" else underlying,
            "amount": locked_usd if opt_type == "P" else size,
            "usd": locked_usd,
        },
        "tradeable": False,
        "reasons": [],
        "warnings": [],
        "safeguards": [],
        "waivable": False,
    }

    if size < min_amt or size <= 0:
        q["reasons"].append(
            "collateral too small: %s's minimum is %s contracts, which needs about $%s"
            % (V["name"], plain(min_amt), "{:,}".format(int(math.floor(min_amt * per_unit + 0.5)))))
        return q
    if bid <= 0 or bid_iv <= 0:
        q["reasons"].append("no live bid on %s - nobody is buying this option right now"
                            % inst["instrument_name"])
        return q

    gross = bid * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    net = gross - fee
    gap = (mark_iv - bid_iv) * 100 if mark_iv > 0 else 0.0
    net_r = rnd(net, 2)

    q.update({
        "premium_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "net_premium_usd": net_r,
        "min_premium_usd": math.floor(net_r * MIN_PREMIUM_SHARE * 100 + 1e-6) / 100,
        "fair_value_usd": rnd(mark * size, 2),
        "edge_vs_fair_vol_pts": rnd(-gap, 2),
        "fee_drag_pct": rnd(fee / gross * 100, 1),
        "bid_iv_pct": rnd(bid_iv * 100, 2),
        "mark_iv_pct": rnd(mark_iv * 100, 2),
        "bid_price": bid,
        "bid_depth": bid_sz,
        "breakeven": rnd(strike - bid if opt_type == "P" else strike + bid, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })
    if dte > 0 and locked_usd > 0:
        q["apr_pct"] = rnd(net / locked_usd * (365 / dte) * 100, 2)
    if opt_type == "P":
        q["bad_case"] = bad_case(underlying, spot, strike, size, net)

    if bid_sz < size:
        q["warnings"].append(
            "the best bid is only %s contracts and this note is %s - it may fill "
            "part-way" % (plain(bid_sz), plain(size)))
    if gross < MIN_PREMIUM_USD:
        q["warnings"].append("the premium is only $%.2f" % gross)
    share = 1 - bid / mark if mark > 0 else 0.0
    check_spread(q, share, (mark - bid) * size,
                 "the market is wide: selling here hands over %d%% of the option's value ($%.2f)")
    check_fees(q, fee / gross)
    return settle(q, waived)


def build_minimum(underlying, tenor="monthly", otm_pct=10.0, on=None, strike=None):
    """The smallest cash-secured put the venue takes, before the owner names an amount:
    the rule's strike (or theirs) and the day's lowest, each with the USDC it locks.
    No premium and no APR: nothing is priced for the owner until they name one."""
    underlying = underlying.strip().upper()
    expiry, chain, tickers = load_chain(underlying, "P", tenor, time.time(), on)
    spot = num(tickers[chain[0]["instrument_name"]].get("I"))
    inst = strike_for(chain, tickers, "P", spot, otm_pct, None, strike)

    def least(i):
        k, m = num(i["option_details"]["strike"]), num(i.get("minimum_amount"))
        return {"instrument": i["instrument_name"], "strike": k, "min_size": m,
                "min_collateral_usd": rnd(m * k, 2)}

    out = {"product": "cash_secured_put", "venue": V["id"], "settlement": "cash",
           "underlying": underlying, "spot": rnd(spot, 6)}
    out.update(least(inst))
    out.update({"expiry": iso(expiry), "expiry_sec": expiry,
                "days_to_expiry": rnd((expiry - time.time()) / 86400.0, 2),
                "size_step": num(inst.get("amount_step")), "lowest_strike": None})
    low = min(chain, key=lambda i: num(i["option_details"]["strike"]))
    if num(low["option_details"]["strike"]) < out["strike"]:
        out["lowest_strike"] = least(low)
    return out


def strike_for(chain, tickers, opt_type, spot, otm_pct, target_delta, strike=None, max_delta=None):
    """The strike the owner named, exactly, or the strike rule, applied: nearest
    the target delta, or nearest spot moved otm_pct out of the money (down for a
    put, up for a call). With max_delta (auto-roll's rule): the strike nearest spot
    that is at least otm_pct out of the money, has a delta no bigger than max_delta
    and a bid; none fits, a VenueError says so."""
    if max_delta is not None and strike is None and target_delta is None:
        sign = -1 if opt_type == "P" else 1
        edge = spot * (1 + sign * otm_pct / 100.0)

        def fits(i):
            t = tickers.get(i["instrument_name"]) or {}
            try:  # an unread delta is no delta: never read as 0, which would pass any cap
                d = float((t.get("option_pricing") or {}).get("d"))
            except (TypeError, ValueError):
                return False
            k = num(i["option_details"]["strike"])
            return (k <= edge if opt_type == "P" else k >= edge) and math.isfinite(d) \
                and abs(d) <= max_delta and num(t.get("b")) > 0
        ok = [i for i in chain if fits(i)]
        if not ok:
            raise VenueError("%s lists no strike for that expiry at least %s%% out of the money "
                             "with a delta of %s or less and a bid" % (V["name"], plain(otm_pct),
                                                                       plain(max_delta)))
        near = max if opt_type == "P" else min
        return near(ok, key=lambda i: num(i["option_details"]["strike"]))
    if strike is not None:
        hit = [i for i in chain if num(i["option_details"]["strike"]) == strike]
        if not hit:
            listed = sorted({num(i["option_details"]["strike"]) for i in chain})
            raise VenueError("%s lists no %s strike for that expiry; it lists %s"
                             % (V["name"], plain(strike), ", ".join(plain(k) for k in listed)))
        return hit[0]
    if target_delta is not None:
        want = abs(target_delta)
        return min(chain, key=lambda i: abs(abs(num(
            (tickers[i["instrument_name"]].get("option_pricing") or {}).get("d"))) - want))
    sign = -1 if opt_type == "P" else 1
    want = spot * (1 + sign * otm_pct / 100.0)
    return min(chain, key=lambda i: abs(num(i["option_details"]["strike"]) - want))


def cost_line(premium, fee, total, ceiling):
    """The buy's price as the owner hears it. The premium and fee add up to today's
    total, never to the ceiling, which carries the room for the price to move."""
    room = max(1, int(round((ceiling / total - 1) * 100))) if total > 0 else 0
    today = ("About $%.2f at today's price ($%.2f premium plus $%.2f in fees). "
             % (total, premium, fee))
    if ceiling <= total:
        return today + "The order allows nothing for the price moving, so it fills only at that or less."
    return today + ("The order allows %d%% for the price moving before it fills, so you pay "
                    "at most $%.2f; you can set a different ceiling." % (room, ceiling))


def build_buy_quote(product, underlying, budget_usd=None, tenor="monthly",
                    otm_pct=5.0, target_delta=None, want_size=None, on=None, strike=None,
                    waived=()):
    """Price buying one call or put. Sized from the budget (premium + fee, with
    room for the price to move), or exactly want_size contracts for a hedge."""
    if product not in ("call", "put"):
        raise VenueError("a buy is a call or a put, not %r" % product)
    opt_type = "C" if product == "call" else "P"
    underlying = underlying.strip().upper()
    now = time.time()

    expiry, chain, tickers = load_chain(underlying, opt_type, tenor, now, on)
    spot = num(tickers[chain[0]["instrument_name"]].get("I"))
    inst = strike_for(chain, tickers, opt_type, spot, otm_pct, target_delta, strike)

    t = tickers[inst["instrument_name"]]
    op = t.get("option_pricing") or {}
    strike = num(inst["option_details"]["strike"])
    step = num(inst.get("amount_step"))
    min_amt = num(inst.get("minimum_amount"))
    ask, ask_sz, mark = num(t.get("a")), num(t.get("A")), num(t.get("M"))
    ask_iv, mark_iv = num(op.get("ai")), num(op.get("i"))
    dte = (expiry - now) / 86400.0

    q = {
        "side": "buy",
        "product": product,
        "venue": V["id"],
        "underlying": underlying,
        "instrument": inst["instrument_name"],
        "spot": rnd(spot, 6),
        "strike": strike,
        "pct_otm": rnd((strike / spot - 1) * 100, 2) if spot else 0.0,
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd(dte, 2),
        "size": 0.0,
        "min_size": min_amt,
        "size_step": step,
        "delta": rnd(num(op.get("d")), 4),
        "tradeable": False,
        "reasons": [],
        "warnings": [],
        "safeguards": [],
        "waivable": False,
    }
    if budget_usd is not None:
        q["budget_usd"] = rnd(budget_usd, 2)

    if ask <= 0 or ask_iv <= 0:
        q["reasons"].append("no live ask on %s - nobody is selling this option right now"
                            % inst["instrument_name"])
        return q

    # The fee is base + size x min(rate x index, cap x mark), plus the platform
    # rate on the premium: linear in size once the base is paid, so the largest
    # affordable size has a closed form.
    base = num(inst.get("base_fee"))
    per_contract = ask * (1 + PLATFORM["rate"]) + min(
        num(inst.get("taker_fee_rate")) * spot,
        num(inst.get("mark_price_fee_rate_cap")) * mark)
    size = 0.0
    if want_size is not None:
        if step > 0:
            size = round(math.floor(want_size / step + 1e-9) * step, 8)
    else:
        spendable = budget_usd / MAX_COST_HEADROOM - base
        if step > 0 and spendable > 0:
            size = round(math.floor(spendable / per_contract / step + 1e-9) * step, 8)
    q["size"] = size

    if size < min_amt or size <= 0:
        need = (min_amt * per_contract + base) * MAX_COST_HEADROOM
        q["reasons"].append(
            "%s too small: %s's minimum is %s contracts, which costs about $%.2f "
            "with fees and room for the price to move"
            % ("size" if want_size is not None else "budget", V["name"], plain(min_amt),
               math.ceil(need * 100) / 100))
        return q

    gross = ask * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    # The total is the sum of the two lines the owner is shown, to the cent.
    total_r = rnd(rnd(gross, 2) + rnd(fee, 2), 2)
    per = total_r / size
    max_cost = math.ceil(total_r * MAX_COST_HEADROOM * 100 - 1e-6) / 100
    if budget_usd is not None:
        max_cost = min(max_cost, rnd(budget_usd, 2))
    gap = (ask_iv - mark_iv) * 100 if mark_iv > 0 else 0.0

    q.update({
        "ask_price": ask,
        "ask_depth": ask_sz,
        "premium_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "total_cost_usd": total_r,
        "max_cost_usd": max_cost,
        "cost_line": cost_line(rnd(gross, 2), rnd(fee, 2), total_r, max_cost),
        "breakeven": rnd(strike + per if opt_type == "C" else strike - per, 2),
        "fair_value_usd": rnd(mark * size, 2),
        "overpay_vs_fair_vol_pts": rnd(gap, 2),
        "fee_drag_pct": rnd(fee / gross * 100, 1),
        "ask_iv_pct": rnd(ask_iv * 100, 2),
        "mark_iv_pct": rnd(mark_iv * 100, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })

    if ask_sz < size:
        q["warnings"].append(
            "the best ask is only %s contracts and this buy is %s - it may fill "
            "part-way" % (plain(ask_sz), plain(size)))
    share = ask / mark - 1 if mark > 0 else 0.0
    check_spread(q, share, (ask - mark) * size,
                 "the market is wide: you would be paying %d%% over fair value ($%.2f)")
    check_fees(q, fee / gross)
    return settle(q, waived)


def held_option(instrument):
    """One named option and its ticker, for pricing a position already held."""
    name = instrument.strip().upper()
    parts = name.split("-")
    if len(parts) != 5 or parts[1] != "USD" or parts[4] not in ("C", "P"):
        raise VenueError("%r is not a Paradex option name like ETH-USD-25DEC26-2750-C" % instrument)
    try:
        m = next((x for x in get("/markets", {"market": name}).get("results") or []
                  if x.get("symbol") == name), None)
        if m is None or m.get("trading_mode") != "STANDARD":
            raise VenueError("%s is not an option Paradex's order book trades" % name)
        s = next((x for x in get("/markets/summary", {"market": name}).get("results") or []
                  if x.get("symbol") == name), None)
    except VenueError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise VenueError("could not read Paradex's %s options: %s" % (parts[0], exc))
    if not s:
        raise VenueError("no price published for %s" % name)
    inst = inst_of(m)
    t = ticker_of(s, inst)
    set_minimum(inst, num(t.get("I")))
    return name, inst, t


def build_close_quote(instrument, size):
    """What selling back `size` of a bought option fetches on the book now.
    Only a missing or thin bid, or nothing left after fees, stops a close: an
    owner cutting a loss may accept a wide market, so width is a warning."""
    name, inst, t = held_option(instrument)
    now = time.time()
    op = t.get("option_pricing") or {}
    bid, bid_sz, mark = num(t.get("b")), num(t.get("B")), num(t.get("M"))
    bid_iv, mark_iv = num(op.get("bi")), num(op.get("i"))
    spot = num(t.get("I"))
    expiry = inst["option_details"]["expiry"]
    q = {
        "side": "close",
        "venue": V["id"],
        "instrument": name,
        "strike": num(inst["option_details"]["strike"]),
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd((expiry - now) / 86400.0, 2),
        "size": size,
        "spot": rnd(spot, 6),
        "fair_value_usd": rnd(mark * size, 2),
        "tradeable": False,
        "reasons": [],
        "warnings": [],
    }
    if bid <= 0:
        q["reasons"].append("no live bid on %s - nobody is buying this option right now" % name)
        return q

    gross = bid * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    net = gross - fee
    net_r = rnd(net, 2)
    gap = (mark_iv - bid_iv) * 100 if mark_iv > 0 and bid_iv > 0 else 0.0
    q.update({
        "bid_price": bid,
        "bid_depth": bid_sz,
        "proceeds_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "net_proceeds_usd": net_r,
        "min_proceeds_usd": max(0.0, math.floor(net_r * MIN_PREMIUM_SHARE * 100 + 1e-6) / 100),
        "edge_vs_fair_vol_pts": rnd(-gap, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })
    if bid_sz < size:
        q["warnings"].append(
            "the best bid is only %s contracts and this close is %s - it may fill "
            "part-way" % (plain(bid_sz), plain(size)))
    if net <= 0:
        q["reasons"].append(
            "%s's fee ($%.2f) is more than the bid pays ($%.2f): closing gets nothing back"
            % (V["name"], fee, gross))
    if gap > MAX_VOL_GAP_PTS:
        q["warnings"].append(
            "the market is %.1f vol points wide: selling back here gets %d%% under fair value"
            % (gap, int(math.floor((1 - bid / mark) * 100 + 0.5)) if mark else 0))
    if gross > 0 and fee / gross > MAX_FEE_DRAG:
        q["warnings"].append("fees take %d%% of what the bid pays" % int(math.floor(fee / gross * 100 + 0.5)))
    q["tradeable"] = not q["reasons"]
    return q


def build_buyback_quote(instrument, size, premium_received=None):
    """What buying back `size` of a sold note costs on the book now. Only a
    missing or thin ask stops it: an owner getting out of a falling put may
    accept a wide market, so width - and a loss on the note - are warnings."""
    name, inst, t = held_option(instrument)
    now = time.time()
    op = t.get("option_pricing") or {}
    ask, ask_sz, mark = num(t.get("a")), num(t.get("A")), num(t.get("M"))
    ask_iv, mark_iv = num(op.get("ai")), num(op.get("i"))
    spot = num(t.get("I"))
    strike = num(inst["option_details"]["strike"])
    put = inst["option_details"]["option_type"] == "P"
    expiry = inst["option_details"]["expiry"]
    q = {
        "side": "buyback",
        "venue": V["id"],
        "instrument": name,
        "strike": strike,
        "expiry": iso(expiry),
        "expiry_sec": expiry,
        "days_to_expiry": rnd((expiry - now) / 86400.0, 2),
        "size": size,
        "spot": rnd(spot, 6),
        "frees": {"asset": "USDC", "amount": rnd(strike * size, 2)} if put
                 else {"asset": name.split("-")[0], "amount": size},
        "fair_value_usd": rnd(mark * size, 2),
        "tradeable": False,
        "reasons": [],
        "warnings": [],
    }
    if ask <= 0:
        q["reasons"].append("no live ask on %s - nobody is selling this option right now" % name)
        return q

    gross = ask * size
    venue_fee, ours = taker_fee(inst, spot, size, mark), platform_fee(gross)
    fee = venue_fee + ours
    total = rnd(gross + fee, 2)
    gap = (ask_iv - mark_iv) * 100 if mark_iv > 0 and ask_iv > 0 else 0.0
    q.update({
        "ask_price": ask,
        "ask_depth": ask_sz,
        "cost_usd": rnd(gross, 2),
        **fee_fields(venue_fee, ours),
        "total_cost_usd": total,
        "max_cost_usd": math.ceil(total * MAX_COST_HEADROOM * 100 - 1e-6) / 100,
        "overpay_vs_fair_vol_pts": rnd(gap, 2),
        "valid_until": iso(now + QUOTE_TTL_SEC),
    })
    if premium_received is not None:
        q["premium_received_usd"] = rnd(premium_received, 2)
        q["result_usd"] = rnd(premium_received - total, 2)
        if total > premium_received:
            q["warnings"].append(
                "buying back costs $%.2f, more than the $%.2f the note brought in: a $%.2f loss taken now"
                % (total, premium_received, total - premium_received))
    if ask_sz < size:
        q["warnings"].append(
            "the best ask is only %s contracts and this buy-back is %s - it may fill "
            "part-way" % (plain(ask_sz), plain(size)))
    if gap > MAX_VOL_GAP_PTS:
        q["warnings"].append(
            "the market is %.1f vol points wide: buying back here pays %d%% over fair value"
            % (gap, int(math.floor((ask / mark - 1) * 100 + 0.5)) if mark else 0))
    q["tradeable"] = not q["reasons"]
    return q


def screen(tenor="monthly", collateral_usd=5000.0, otm_pct=10.0):
    """Which underlyings can carry a note right now. The offerable set is an
    output of the gates, not an allowlist; one bad asset never stops the screen.
    The underlyings are Paradex's crypto ones: a note on idle USDC does not screen its stock,
    index or commodity options."""
    def one(row):
        cur = row["underlying"]
        try:
            return build_quote("cash_secured_put", cur, collateral_usd, tenor=tenor, otm_pct=otm_pct)
        except Exception as exc:  # noqa: BLE001
            return {"underlying": cur, "tradeable": False, "reasons": [str(exc)]}

    return in_parallel(one, [row for row in listed() if row["kind"] == "crypto"])


def shown(out):
    """What a command prints: a quote as indented JSON; a listing (`markets`, `chain`, `screen`) one
    row per line, so its 18 to 60 rows are that many lines and none is cut off the reader's screen.
    Layout only: every row keeps every field."""
    out = tidy(out)
    if isinstance(out, dict) and isinstance(out.get("rows"), list):
        head = json.dumps({k: v for k, v in out.items() if k != "rows"})[:-1]
        rows = ",\n".join("  " + json.dumps(row) for row in out["rows"])
        return '%s%s"rows": [\n%s\n]}' % (head, ", " if len(head) > 1 else "", rows)
    return json.dumps(out, indent=2)


def chain_rows(underlying, tenor, opt_type, on=None):
    """One expiry's strikes, each row naming it: never the venue's whole list of expiries."""
    expiry, chain, tickers = load_chain(underlying.strip().upper(), opt_type, tenor, time.time(), on)
    rows = []
    for i in sorted(chain, key=lambda x: num(x["option_details"]["strike"])):
        t = tickers[i["instrument_name"]]
        op = t.get("option_pricing") or {}
        rows.append({
            "instrument": i["instrument_name"],
            "expiry": iso(expiry),
            "strike": num(i["option_details"]["strike"]),
            "bid": num(t.get("b")), "bid_size": num(t.get("B")),
            "ask": num(t.get("a")), "ask_size": num(t.get("A")), "mark": num(t.get("M")),
            "bid_iv_pct": rnd(num(op.get("bi")) * 100, 2),
            "ask_iv_pct": rnd(num(op.get("ai")) * 100, 2),
            "mark_iv_pct": rnd(num(op.get("i")) * 100, 2),
            "delta": rnd(num(op.get("d")), 4),
        })
    return rows


def tidy(v):
    """2300.0 -> 2300, so a number reads back the way a person writes it."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: tidy(x) for k, x in v.items()}
    if isinstance(v, list):
        return [tidy(x) for x in v]
    return v


def utc_day(text):
    try:
        return datetime.datetime.strptime(text.strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a date like 2026-10-30" % text)


def safeguard_list(text):
    named = [s for s in text.lower().split(",") if s]
    unknown = [s for s in named if s not in SAFEGUARDS]
    if not named or unknown:
        raise argparse.ArgumentTypeError("--waive takes %s, comma-separated" % ", ".join(SAFEGUARDS))
    return tuple(named)


def run_quote(p, a):
    return offer_rfq(build_asked_quote(p, a))


def build_asked_quote(p, a):
    def need(*flags):
        missing = [f for f in flags if getattr(a, f) is None]
        if missing:
            p.error("quote --side %s needs %s" % (a.side, ", ".join(
                "--" + f.replace("_", "-") for f in missing)))

    if a.side == "close":
        need("instrument", "size")
        return build_close_quote(a.instrument, a.size)
    if a.side == "buyback":
        need("instrument", "size")
        return build_buyback_quote(a.instrument, a.size, a.premium_received)
    need("product", "underlying")
    if a.side == "buy":
        if (a.budget is None) == (a.size is None):
            p.error("quote --side buy takes one of --budget or --size")
        if a.product not in ("call", "put"):
            p.error("quote --side buy takes --product call or put")
        otm = 5.0 if a.otm_pct is None else a.otm_pct
        return build_buy_quote(a.product, a.underlying, a.budget, a.tenor, otm, a.delta, a.size, a.expiry,
                               a.strike, a.waive)
    need("collateral")
    if a.product != "cash_secured_put":
        p.error("quote --side sell takes --product cash_secured_put: Paradex holds USDC only")
    otm = 10.0 if a.otm_pct is None else a.otm_pct
    if a.max_delta is not None and (a.delta is not None or a.strike is not None):
        p.error("--max-delta goes with --otm-pct, never with --delta or --strike")
    return build_quote(a.product, a.underlying, a.collateral, a.tenor, otm, a.delta, a.expiry, a.strike,
                       a.waive, a.max_delta)


def main(argv=None):
    p = rail.Parser(prog="paradex.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd")
    sub.required = True

    s = sub.add_parser("screen", help="which underlyings can carry a note now")
    s.add_argument("--tenor", default="monthly", choices=sorted(TENOR_DAYS))
    s.add_argument("--collateral", type=float, default=5000.0)
    s.add_argument("--otm-pct", type=float, default=10.0)

    q = sub.add_parser("quote", help="price one sell, buy, close or buy-back")
    q.add_argument("--side", default="sell", choices=["sell", "buy", "close", "buyback"])
    q.add_argument("--product", choices=["cash_secured_put", "call", "put"])
    q.add_argument("--underlying")
    q.add_argument("--collateral", type=float, help="sell: USD to lock")
    q.add_argument("--budget", type=float, help="buy: the most to spend, fees included")
    q.add_argument("--instrument", help="close, buyback: the option held")
    q.add_argument("--size", type=float,
                   help="close, buyback: contracts; buy: exact contracts instead of --budget")
    q.add_argument("--premium-received", type=float,
                   help="buyback: what the note brought in, for the result")
    q.add_argument("--tenor", default="monthly", choices=sorted(TENOR_DAYS))
    q.add_argument("--waive", type=safeguard_list, default=(),
                   help="sell, buy: safeguards the owner chose to trade past (%s)" % ",".join(SAFEGUARDS))
    rule = q.add_mutually_exclusive_group()
    rule.add_argument("--otm-pct", type=float, default=None,
                      help="strike this far out of the money (sell 10, buy 5 by default)")
    rule.add_argument("--delta", type=float, default=None)
    rule.add_argument("--strike", type=float, default=None,
                      help="the strike the owner named, exactly; refused if the expiry does not list it")
    q.add_argument("--max-delta", type=float, default=None,
                   help="sell, with --otm-pct: the strike nearest spot at least that far out of the "
                        "money whose delta is at most this, with a bid (auto-roll, duty.md)")

    m = sub.add_parser("minimum", help="the smallest cash-secured put, before the owner names an amount")
    m.add_argument("--underlying", required=True)
    m.add_argument("--tenor", default="monthly", choices=sorted(TENOR_DAYS))
    m.add_argument("--strike", type=float, default=None,
                   help="the strike the owner named, exactly; refused if the expiry does not list it")

    c = sub.add_parser("chain", help="one expiry's strikes, with the book; "
                                     "without --underlying, every underlying listed")
    c.add_argument("--underlying")
    c.add_argument("--tenor", default="monthly", choices=sorted(TENOR_DAYS))
    c.add_argument("--type", default="P", choices=["P", "C"])
    for sp in (q, m, c):
        sp.add_argument("--expiry", type=utc_day, default=None,
                        help="YYYY-MM-DD (UTC): that day's expiry instead of the tenor's")

    for sp in (s, q, m, c):
        # options-trading's flag, still accepted from a duty filed before this skill.
        sp.add_argument("--venue", default="paradex", choices=["paradex"], help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    PLATFORM["rate"] = platform_rate() if a.cmd in ("quote", "screen") else 0.0

    if a.cmd == "screen":
        out = screen(a.tenor, a.collateral, a.otm_pct)
    elif a.cmd == "quote":
        out = run_quote(p, a)
    elif a.cmd == "minimum":
        out = build_minimum(a.underlying, a.tenor, on=a.expiry, strike=a.strike)
    elif a.underlying:
        out = chain_rows(a.underlying, a.tenor, a.type, a.expiry)
    else:
        out = listed()
    trade = ("put_sale" if a.cmd == "minimum" or (a.cmd == "quote" and a.side == "sell"
                                                  and a.product == "cash_secured_put")
             else "buy" if a.cmd == "quote" and a.side == "buy" else None)
    if trade and isinstance(out, dict):
        out["others_line"] = others_line("paradex", trade)
    print(shown(rail.read_answer(out)))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 - one line for the skill to read
        sys.exit(rail.refuse(1, "error: %s" % exc))
