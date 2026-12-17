"""The paradex-trade helper: every command the skill runs, on the owner's Paradex options account.

Read-only, keyless (quote.py, market.py):
    python3 paradex.py markets                                  every underlying Paradex lists, with expiries
    python3 paradex.py chain --underlying ETH [--tenor monthly | --expiry 2026-12-25] [--type P]
    python3 paradex.py screen [--tenor monthly] [--collateral 5000]
    python3 paradex.py minimum --underlying ETH [--tenor monthly | --expiry ...] [--strike 2100]
    python3 paradex.py quote ...                                 a sell, buy, close or buy-back (quote.py)
    python3 paradex.py ticker --instrument ETH-USD-25DEC26-3000-P
    python3 paradex.py settlement --instrument ETH-USD-25DEC26-3000-P

The account (account.py), under the trading key in Butler's vault:
    python3 paradex.py account [--wallet 0x...]
    python3 paradex.py orders

Money, each behind the owner's card:
    python3 paradex.py setup [--rfq]                              the trading key: two or three sign-in cards, once
    python3 paradex.py deposit --amount 25 --idempotency-key K    one send card (and a bridge card when short)
    python3 paradex.py open  --instrument ETH-USD-25DEC26-1350-P --size 0.1 --min-premium 1.2 --max-collateral 135 --idempotency-key K
    python3 paradex.py open  --instrument ... --size 0.1 --max-collateral 135 --order gtc --min-price 14 --idempotency-key K
    python3 paradex.py buy   --instrument ETH-USD-25DEC26-1600-C --size 0.1 --max-cost 5 [--order ioc|gtc|post-only|rfq] --idempotency-key K
    python3 paradex.py close --instrument ... --size 0.1 (--min-proceeds 1 | --max-cost 5) [--order ioc|rfq] --idempotency-key K
    python3 paradex.py close --instrument ... --size 0.1 --order gtc (--min-price 9 | --max-price 4) --idempotency-key K
    python3 paradex.py cancel --order-id <id> --idempotency-key K
    python3 paradex.py withdraw (--amount 25 | --all) --idempotency-key K

Every trade is two runs of the same command: the first reads the account, works out the exact
order and files the owner's approval card listing its terms; the second, once the owner has signed
that card, checks the signature is the owner's over exactly those terms and only then signs the
order with the trading key and sends it. A background run does the second the moment the owner
signs and tells them the outcome (rail.watch).

A duty trading from its own Butler wallet adds `--wallet 0x... --auto-execute` to every command:
that wallet's cards are signed hands-free, so run 2 follows run 1 at once.

Exit 0: done, or waiting for the owner (`waiting_for`), JSON on stdout. Exit 1: a read failed,
nothing done. Exit 2: refused, nothing done; the reason is on stderr. Exit 3: it traded, but the
fill is outside what was approved or its outcome is unknown: stop and investigate.
"""

import argparse
import hashlib
import json
import math
import os
import sys
import time

# Nothing written beside the scripts: the platforms sync reads an install only while it is unchanged.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import market  # noqa: E402
import rail  # noqa: E402
import stark  # noqa: E402
from rail import Refused, Unreadable, ParadexError  # noqa: E402

#: Slack on the fee for the underlying moving between pricing and the fill.
FEE_SLACK = 1.02
ORDER_POLL_SEC, ORDER_POLL_TIMEOUT_SEC = 0.4, 12
#: A resting order is read back only until Paradex has queued it (NEW -> OPEN or CLOSED).
RESTING_POLL_TIMEOUT_SEC = 4
FILL_READS = 10
#: How long past an option's expiry where its order was placed from is kept.
PLACED_FROM_GRACE_SEC = 4 * 86400
INSTRUCTIONS = {"ioc": "IOC", "gtc": "GTC", "post-only": "POST_ONLY"}


class NotFilled(Refused):
    """Nothing was traded."""


class Anomaly(RuntimeError):
    """Something traded outside what was approved, or may have: stop and investigate."""

    def __init__(self, message, out=None):
        super().__init__(message)
        self.out = out


def num(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if math.isfinite(n) else 0.0


def money(n):
    return "$%s" % format(n, ",.2f")


def cents(n):
    return math.floor(n * 100 + 0.5) / 100


# --- pricing, as Butler's server priced Paradex orders ---------------------------------------------

def decimals_of(step):
    text = str(step)
    return len(text.split(".")[1].rstrip("0")) if "." in text else 0


def ceil_to_tick(price, tick):
    """Up to the tick: a seller's floor rounded down would undercut what was approved."""
    t = num(tick)
    return "%.*f" % (decimals_of(tick), math.ceil(price / t - 1e-9) * t)


def floor_to_tick(price, tick):
    """Down to the tick: a buyer's ceiling rounded up would overspend what was approved."""
    t = num(tick)
    return "%.*f" % (decimals_of(tick), math.floor(price / t + 1e-9) * t)


def fee_usd(rate, cap, underlying, price, size):
    """Paradex's fee for a fill: a rate on the underlying's notional, capped at a share of the premium."""
    return min(rate * underlying * size, cap * price * size)


def sell_floor(min_net, size, underlying, rate, cap):
    """The lowest price per contract at which selling `size` still nets `min_net` after the fee:
    the fee is the rate or the cap, whichever is less, so the lower of the two floors is enough."""
    by_rate = (min_net + rate * underlying * size * FEE_SLACK) / size
    by_cap = min_net / (size * (1 - cap * FEE_SLACK)) if cap < 1 else math.inf
    return min(by_rate, by_cap)


def buy_ceiling(max_cost, size, underlying, rate, cap):
    """The highest price per contract at which buying `size` costs at most `max_cost`, fee included."""
    by_rate = (max_cost - rate * underlying * size * FEE_SLACK) / size
    by_cap = max_cost / (size * (1 + cap * FEE_SLACK)) if math.isfinite(cap) else -math.inf
    return max(by_rate, by_cap)


def public_one(path, name):
    body = rail.paradex_request("GET", path, query={"market": name})
    return next((r for r in body.get("results") or [] if r.get("symbol") == name), None)


def prepare(name, size, rfq=False):
    """The market, checked tradeable for `size`, with its live underlying and mark. An RFQ is checked
    against the RFQ venue's own grid instead, and may trade a market the book does not."""
    spec, summary = rail.parallel(lambda: public_one("/v1/markets", name),
                                  lambda: public_one("/v1/markets/summary", name))
    if not spec or spec.get("asset_kind") != "OPTION":
        raise NotFilled("%s is not a Paradex option; nothing was done" % name)
    if not rfq and spec.get("trading_mode") and spec["trading_mode"] != "STANDARD":
        raise NotFilled("%s trades only by RFQ on Paradex (--order rfq); nothing was done" % name)
    step = num(spec.get("order_size_increment"))
    if not rfq and (not step > 0 or abs(size / step - round(size / step)) > 1e-6):
        raise NotFilled("%s is not a multiple of Paradex's %s size step; nothing was done"
                        % (size, spec.get("order_size_increment")))
    underlying, mark = num((summary or {}).get("underlying_price")), (summary or {}).get("mark_price")
    if not underlying > 0 or mark in (None, ""):
        raise NotFilled("Paradex published no price for %s; nothing was done" % name)
    floor = num(spec.get("min_notional"))
    if not rfq and size * underlying + 1e-9 < floor:
        raise NotFilled("Paradex's smallest %s order is $%s of the underlying; %s is $%.2f. Nothing was done"
                        % (name, spec.get("min_notional"), size, size * underlying))
    fees = spec.get("fee_config") or {}
    taker = ((fees.get("interactive_fee") or fees.get("api_fee") or {}).get("taker_fee")) or {}
    cap = num(taker.get("fee_cap")) if taker.get("fee_cap") not in (None, "") else math.inf
    band = num(spec.get("price_bands_width")) if spec.get("price_bands_width") not in (None, "") else None
    return {"spec": spec, "underlying": underlying, "mark": num(mark), "rate": num(taker.get("fee")), "cap": cap,
            "band": band, "size_text": "%.*f" % (decimals_of(spec.get("order_size_increment")), size),
            "tick": spec.get("price_tick_size"), "expiry_sec": market.market_expiry_sec(spec)}


# --- the trading key and the account ---------------------------------------------------------------

class Trader:
    """The owner's account as the trading key reaches it: reads, and the orders it signs."""

    def __init__(self, wallet, cred):
        self.wallet = rail.checksummed(wallet)
        self.cred = cred
        self.account = cred["account"]
        self._jwt = None

    @property
    def jwt(self):
        if self._jwt is None:
            self._jwt = self.cred.get("owner_jwt") or rail.subkey_jwt(self.cred, rail.INTERACTIVE)
        return self._jwt

    def get(self, path, query=None):
        return rail.paradex_request("GET", path, jwt=self.jwt, query=query)

    def post(self, path, body):
        return rail.paradex_request("POST", path, jwt=self.jwt, body=body)

    def delete(self, path):
        return rail.paradex_request("DELETE", path, jwt=self.jwt)

    def sign_order(self, name, side, size_text, price_text, timestamp_ms):
        if not self.cred.get("key"):
            raise Refused("this butler holds no trading key for the wallet, so it places no order on it; "
                          "nothing was sent")
        chain = rail.paradex_config()["starknet_chain_id"]
        digest = stark.order_hash(chain, timestamp_ms, name, side, size_text, price_text, self.account)
        r, s = stark.sign(digest, int(self.cred["key"], 16))
        if not stark.verify(digest, r, s, int(self.cred["publicKey"], 16)):
            raise Unreadable("the trading key's signature did not verify; nothing was sent")
        return stark.signature_string(r, s)


def trade_login(wallet):
    """The trading key: ready, or the owner's sign-in cards to approve. In a run the Butler pinned to the
    wallet (a teardown), whose vault keeps no new key, a key it holds is used, and with none (an account
    opened before this skill, under a key the server held) the wallet's own sign-in reads and cancels."""
    if rail.pinned_to(wallet):
        cred = rail.load_cred(wallet)
        if rail.ready(cred):
            try:
                rail.subkey_jwt(cred, rail.INTERACTIVE)
                return cred
            except rail.KeyRefused:
                pass
        account, jwt = rail.owner_sign_in(wallet)
        return {"account": account, "owner_jwt": jwt}
    return rail.paradex_setup(wallet)


def trader_of(wallet):
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return None, cred
    return Trader(wallet, cred), None


def read_account(trader):
    import account
    body = account.read_paradex(trader.wallet, jwt=trader.cred.get("owner_jwt"))
    if body.get("action") == "setup":
        rail.forget_key(trader.wallet)
        raise Refused("Paradex no longer accepts this butler's trading key; run `setup` again, on the owner's "
                      "yes. Nothing was done")
    return body["account"]


def holding(account, name):
    return next((p for p in account["positions"] if p["instrument"] == name), None)


def short_account(address):
    return rail.say("account", short="%s...%s" % (address[:6], address[-4:]))


# --- the trade commands ------------------------------------------------------------------------------

def order_label(key):
    return "bs-" + hashlib.sha256(key.encode()).hexdigest()[:20]


def describe_order(plan, route):
    if route == "rfq":
        return rail.say("order_rfq")
    kind = {"IOC": "IOC", "GTC": "GTC", "POST_ONLY": "Post-only"}[plan["instruction"]]
    return rail.say("order_sell" if plan["side"] == "SELL" else "order_buy", kind=kind, amount=plan["size"],
                    price=plan["price"], ro=rail.say("reduce_only") if plan["reduce_only"] else "")


def trade_intent(args):
    """What the command asks, checked before anything is read; the approval payload's key."""
    name = args.instrument.strip().upper()
    parts = market.parse(name)
    if not parts:
        raise Refused("--instrument must be a Paradex option name like ETH-USD-25DEC26-2300-P")
    if not args.size > 0:
        raise Refused("--size must be a positive number of contracts")
    resting = args.order in ("gtc", "post-only")
    min_price, max_price = getattr(args, "min_price", None), getattr(args, "max_price", None)
    if not resting and (min_price is not None or max_price is not None):
        raise Refused("--min-price and --max-price price a resting order; add --order gtc or --order post-only")
    intent = {"op": args.op, "instrument": name, "size": args.size, "order": args.order}
    if args.op == "open":
        if parts["type"] != "P":
            raise Refused("Paradex holds USDC only, so a call is only ever bought: open sells puts")
        if resting and min_price is None:
            raise Refused("a %s sale needs --min-price: the price per contract, before fees" % args.order)
        if not resting and args.min_premium is None:
            raise Refused("open takes --min-premium: the least you receive after fees")
        intent.update(max_collateral=args.max_collateral, min_premium=None if resting else args.min_premium,
                      price=min_price)
    elif args.op == "buy":
        if resting and max_price is None:
            raise Refused("a %s buy needs --max-price: the price per contract, before fees" % args.order)
        if not resting and args.max_cost is None:
            raise Refused("buy takes --max-cost: the most you pay, fees included")
        intent.update(max_cost=None if resting else args.max_cost, price=max_price)
    else:
        if resting:
            if (min_price is None) == (max_price is None):
                raise Refused("a resting close takes one price: --min-price to sell back a bought option, or "
                              "--max-price to buy back a sold put")
            intent.update(min_proceeds=None, max_cost=None, price=min_price if min_price is not None else max_price,
                          sell=min_price is not None)
        else:
            if (args.min_proceeds is None) == (args.max_cost is None):
                raise Refused("close takes one bound: --min-proceeds to sell back a bought option, or --max-cost "
                              "to buy back a sold put")
            intent.update(min_proceeds=args.min_proceeds, max_cost=args.max_cost, price=None,
                          sell=args.min_proceeds is not None)
    return intent, parts


def banded(price, side, prep, own):
    """The price clamped into Paradex's band (mark +/- band): a sale may only be raised into it, a buy
    only lowered. A bound the band cannot reach is refused before an order exists."""
    band, mark = prep["band"], prep["mark"]
    if band is None or not mark > 0:
        return price, False
    if side == "SELL":
        if price > mark * (1 + band):
            raise NotFilled("%s per contract is above Paradex's price band (%.2f), which refuses it; nothing was "
                            "sold" % ("%.2f" % price if own else "the approved minimum needs %.2f" % price,
                                      mark * (1 + band)))
        if price < mark * (1 - band) and not own:
            return mark * (1 - band), True
        return price, False
    if price < mark * (1 - band):
        raise NotFilled("%s per contract is under Paradex's price band (%.2f), which refuses it; nothing was "
                        "bought" % ("%.2f" % price if own else "the approved cost allows %.2f" % price,
                                    mark * (1 - band)))
    if price > mark * (1 + band) and not own:
        return mark * (1 + band), True
    return price, False


def plan_order(prep, side, intent, reduce_only):
    """The limit order run 2 places: at the owner's own price when it rests, else at the floor that nets
    the approved minimum (a sale) or the ceiling inside the approved total (a buy), fee included."""
    size = intent["size"]
    own = intent.get("price") is not None
    if side == "SELL":
        bound = intent.get("min_premium") if intent["op"] == "open" else intent.get("min_proceeds")
        raw = intent["price"] if own else sell_floor(bound, size, prep["underlying"], prep["rate"], prep["cap"])
        raw, clamped = banded(raw, side, prep, own)
        price = ceil_to_tick(raw, prep["tick"])
    else:
        raw = intent["price"] if own else buy_ceiling(intent["max_cost"], size, prep["underlying"], prep["rate"],
                                                     prep["cap"])
        raw, clamped = banded(raw, side, prep, own)
        price = floor_to_tick(raw, prep["tick"])
        if not num(price) > 0:
            raise NotFilled("%s per contract rounds to nothing on Paradex's %s tick; nothing was bought"
                            % (intent.get("price"), prep["tick"]) if own else
                            "the approved $%.2f does not cover Paradex's fee; nothing was bought" % intent["max_cost"])
    route = intent["order"]
    return {"side": side, "size": prep["size_text"], "price": price, "banded": clamped,
            "instruction": INSTRUCTIONS.get(route, "IOC"), "reduce_only": reduce_only}


def resting_cost(prep, price, size):
    return math.ceil((price * size + fee_usd(prep["rate"], prep["cap"], prep["underlying"], price, size) * FEE_SLACK)
                     * 100) / 100


def plan_trade(trader, intent, parts, label):
    """Run 1: read the account and work out exactly what run 2 will do. The approval rows and the payload."""
    name, size, route = intent["instrument"], intent["size"], intent["order"]
    account, prep = rail.parallel(lambda: read_account(trader), lambda: prepare(name, size, route == "rfq"))
    if not account["exists"]:
        raise NotFilled("there is no Paradex account yet; deposit USDC first")
    resting = route in ("gtc", "post-only")
    expiry = prep["expiry_sec"] or parts["expirySec"]
    if resting and expiry - time.time() < 600:
        raise NotFilled("the option expires within 10 minutes; nothing was done")
    free = account["freeForNewPutsUsd"]
    if intent["op"] == "open":
        side, lock = "SELL", parts["strike"] * size
        if lock > intent["max_collateral"] + 1e-6:
            raise NotFilled("the put locks %s, above the approved %s; nothing was sold"
                            % (money(lock), money(intent["max_collateral"])))
        if lock > free + 1e-6:
            raise NotFilled("this put needs %s of USDC fully set aside, but only %s is free after the notes already "
                            "open. Nothing was sold." % (money(lock), money(max(0, free))))
        plan = plan_order(prep, side, intent, False)
        bound = (rail.say("recv_min", usd=money(intent["min_premium"])) if not resting
                 else rail.say("recv_price", price=plan["price"]))
        rows = [("Action", rail.say("act_open", amount=plan["size"], name=name)), ("Venue", "Paradex"),
                ("Order", describe_order(plan, route)), ("You receive", bound),
                ("Collateral", rail.say("coll_usdc", usd=money(lock)))]
    elif intent["op"] == "buy":
        side = "BUY"
        plan = plan_order(prep, side, intent, False)
        cost = resting_cost(prep, num(plan["price"]), size) if resting else intent["max_cost"]
        if cost > free + 1e-6:
            raise NotFilled("buying costs up to %s but only %s of USDC is free. Nothing was bought."
                            % (money(cost), money(max(0, free))))
        bound = (rail.say("pay_max", usd=money(intent["max_cost"])) if not resting
                 else rail.say("pay_price", price=plan["price"], usd=money(cost)))
        rows = [("Action", rail.say("act_buy", amount=plan["size"], name=name)), ("Venue", "Paradex"),
                ("Order", describe_order(plan, route)), ("You pay", bound)]
    else:
        held = holding(account, name)
        if not held or held["size"] == 0:
            raise NotFilled("there is no %s position to close; nothing was done" % name)
        if intent["sell"]:
            side = "SELL"
            if held["size"] < 0:
                raise NotFilled("%s is a put you sold; closing it means buying it back with --max-cost. Nothing "
                                "was done." % name)
            if size > held["size"] + 1e-9:
                raise NotFilled("only %s %s is held; nothing was sold" % (held["size"], name))
            plan = plan_order(prep, side, intent, True)
            bound = (rail.say("recv_min", usd=money(intent["min_proceeds"])) if not resting
                     else rail.say("recv_price", price=plan["price"]))
            rows = [("Action", rail.say("act_sellback", amount=plan["size"], name=name)), ("Venue", "Paradex"),
                    ("Order", describe_order(plan, route)), ("You receive", bound)]
        else:
            side = "BUY"
            if held["size"] > 0:
                raise NotFilled("%s is an option you bought; closing it means selling it back with --min-proceeds. "
                                "Nothing was done." % name)
            if size > -held["size"] + 1e-9:
                raise NotFilled("only %s %s is sold; nothing was bought back" % (-held["size"], name))
            plan = plan_order(prep, side, intent, True)
            # A put's own collateral is freed as it fills, so it may pay.
            frees = parts["strike"] * size if parts["type"] == "P" else 0
            cost = resting_cost(prep, num(plan["price"]), size) if resting else intent["max_cost"]
            if cost > free + frees + 1e-6:
                raise NotFilled("buying back costs up to %s but only %s of USDC can pay for it. Nothing was bought "
                                "back." % (money(cost), money(max(0, free + frees))))
            bound = (rail.say("pay_max", usd=money(intent["max_cost"])) if not resting
                     else rail.say("pay_price", price=plan["price"], usd=money(cost)))
            rows = [("Action", rail.say("act_buyback", amount=plan["size"], name=name)), ("Venue", "Paradex"),
                    ("Order", describe_order(plan, route)), ("You pay", bound)]
    rows.append(("Platform fee", rail.say("platform_fee")))
    rows.append(("Account", short_account(account["address"])))
    payload = {"intent": intent, "plan": plan, "route": route, "side": side, "label": label, "expiry_sec": expiry}
    return rows, payload


def nothing_done(intent, side):
    if intent["op"] == "close":
        return "Nothing was sold; you still hold it." if side == "SELL" else "Nothing was spent; the put is still open."
    return "Nothing was sold and no collateral is locked." if side == "SELL" else "Nothing was bought or spent."


def not_filled(reason, nobody, none, side):
    """Why an order filled nothing: a post-only price that would fill at once, a margin refusal, or
    nobody at the price, Paradex's reason passed on as given."""
    if reason and "POST_ONLY" in reason:
        return NotFilled("your price would %s right away, so post-only refused it. %s" % (side.lower(), none))
    if reason and "MARGIN" in reason:
        return NotFilled("Paradex refused the order: the account lacks the margin for it (%s). %s" % (reason, none))
    return NotFilled("%s%s. %s" % (nobody, " (Paradex: %s)" % reason if reason else "", none))


def read_back(trader, order_id, name, settled, timeout):
    """The order Paradex holds under `order_id`, read until `settled(order)` or the time runs out.
    `GET /v1/orders/{id}` does not reliably answer for a closed order (mainnet 2026-10-23: an IOC
    closed 21 ms after it was made answered ORDER_ID_NOT_FOUND then and hours later), so a
    not-found is looked up in the history; a failed read is retried, never reported as a failure."""
    order, last = None, None
    deadline = time.time() + timeout
    while True:
        try:
            order = trader.get("/v1/orders/%s" % order_id)
        except ParadexError as exc:
            if exc.code == "ORDER_ID_NOT_FOUND":
                try:
                    hist = trader.get("/v1/orders-history", {"market": name, "page_size": "100"})
                    hit = next((o for o in hist.get("results") or [] if str(o.get("id")) == order_id), None)
                    if hit:
                        order = hit
                    else:
                        last = "not in Paradex's order history yet"
                except Unreadable as exc2:
                    last = str(exc2)
            else:
                last = str(exc)
        if order and settled(order):
            return order, None
        if time.time() >= deadline:
            return order, last
        time.sleep(ORDER_POLL_SEC)


def fills_of(trader, order_id, name, filled, avg_price):
    """What `filled` contracts of the order grossed and were charged, from its fills (they can trail
    the order by a moment). The order filled, so a failed read is retried, never a failure."""
    gross, fee = filled * avg_price, 0.0
    if not filled > 0:
        return gross, fee
    for i in range(FILL_READS):
        try:
            rows = trader.get("/v1/fills", {"market": name, "page_size": "100"}).get("results") or []
        except Unreadable:
            rows = []
        mine = [f for f in rows if f.get("order_id") == order_id]
        if sum(num(f.get("size")) for f in mine) + 1e-9 >= filled:
            return (sum(num(f.get("size")) * num(f.get("price")) for f in mine), sum(num(f.get("fee")) for f in mine))
        if i == FILL_READS - 1:
            raise Anomaly("Paradex filled %s of order %s but listed no fee for it. Stop and investigate."
                          % (filled, order_id))
        time.sleep(ORDER_POLL_SEC)


def place(trader, name, plan, label):
    """Send one signed limit order and read back what it did: (fill, resting or None)."""
    stamp = int(time.time() * 1000)
    body = {"market": name, "side": plan["side"], "type": "LIMIT", "size": plan["size"], "price": plan["price"],
            "instruction": plan["instruction"], "client_id": label,
            "signature": trader.sign_order(name, plan["side"], plan["size"], plan["price"], stamp),
            "signature_timestamp": stamp}
    if plan["reduce_only"]:
        body["flags"] = ["REDUCE_ONLY"]
    try:
        placed = trader.post("/v1/orders", body)
    except ParadexError as exc:
        if not exc.answered:
            raise Anomaly("Paradex may have received the order (%s); it was not sent again. Check the account's "
                          "positions before retrying." % exc)
        raise
    order_id = str(placed.get("id") or "")
    if not order_id:
        raise Anomaly("Paradex accepted the order without an id. Stop and investigate.")
    parts = market.parse(name)
    if parts:
        rail.remember_placed_from(trader.wallet, name, parts["expirySec"] + PLACED_FROM_GRACE_SEC)
    size = num(plan["size"])
    if plan["instruction"] != "IOC":
        order, _ = read_back(trader, order_id, name, lambda o: o.get("status") in ("OPEN", "CLOSED"),
                             RESTING_POLL_TIMEOUT_SEC)
        if not order or order.get("status") != "CLOSED":
            filled = round((size - num((order or {}).get("remaining_size", size))) * 1e9) / 1e9 if order else 0.0
            gross, fee = fills_of(trader, order_id, name, filled, num(plan["price"]))
            return ({"order_id": order_id, "filled": filled, "gross": gross, "fee": fee, "cancel_reason": None},
                    {"remaining_size": round((size - filled) * 1e9) / 1e9, "order_id": order_id})
    else:
        order, last = read_back(trader, order_id, name, lambda o: o.get("status") == "CLOSED", ORDER_POLL_TIMEOUT_SEC)
        if not order or order.get("status") != "CLOSED":
            try:
                trader.delete("/v1/orders/%s" % order_id)
            except Unreadable:
                pass
            raise Anomaly("Paradex took order %s but %s; a cancel was sent. It may have filled: check the account's "
                          "positions before retrying." % (order_id, "it had not closed after %ds" % ORDER_POLL_TIMEOUT_SEC
                                                          if order else "it could not be read back (%s)" % last))
    filled = round((size - num(order.get("remaining_size", size))) * 1e9) / 1e9
    if filled > size + 1e-9:
        raise Anomaly("Paradex reported %s filled against %s ordered. Stop and investigate." % (filled, size))
    avg = num(order.get("avg_fill_price")) or num(plan["price"])
    gross, fee = fills_of(trader, order_id, name, filled, avg)
    return {"order_id": order_id, "filled": filled, "gross": gross, "fee": fee,
            "cancel_reason": order.get("cancel_reason")}, None


def execute_trade(trader, state):
    """Run 2, after the approval verified: re-check the account, sign and send the approved order."""
    p = state["payload"]
    intent, plan, side, route = p["intent"], p["plan"], p["side"], p["route"]
    name, size = intent["instrument"], intent["size"]
    parts = market.parse(name)
    none = nothing_done(intent, side)
    account = read_account(trader)
    free = account["freeForNewPutsUsd"]
    if intent["op"] == "open" and parts["strike"] * size > free + 1e-6:
        raise NotFilled("this put now needs %s free, but only %s is. %s"
                        % (money(parts["strike"] * size), money(max(0, free)), none))
    if intent["op"] == "close":
        held = holding(account, name)
        if not held or (held["size"] < 0) != (side == "BUY") or size > abs(held["size"]) + 1e-9:
            raise NotFilled("the %s position changed since you approved; %s" % (name, none))
    if time.time() >= state["expires_sec"]:
        raise NotFilled("the approval expired before the order could be sent. %s" % none)
    rail.mark_approval(state, "executing")
    out = {"venue": "paradex", "op": intent["op"], "instrument": name, "side": side.lower(), "route": route,
           "approved": ["%s: %s" % (label, value) for label, value in state["rows"]]}
    resting = None
    if route == "rfq":
        import rfq
        bound = intent.get("min_premium") or intent.get("min_proceeds") or intent.get("max_cost")
        fill = rfq.trade(trader, name, size, side, bound, p["label"], none)
        limit_price = str(fill["price"])
    else:
        try:
            fill, resting = place(trader, name, plan, p["label"])
        except ParadexError as exc:
            raise NotFilled("Paradex refused the order (%s). %s" % (exc.detail or exc, none))
        limit_price = plan["price"]
        if not resting and not fill["filled"] > 0:
            nobody = ("Paradex did not keep the order" if plan["instruction"] != "IOC" else
                      "nobody %s at %s per contract, the %s Paradex's price band allows now" % (
                          "bought at or above" if side == "SELL" else "sold at or under", plan["price"],
                          "lowest" if side == "SELL" else "most") if plan.get("banded") else
                      "nobody took it inside the approved bound")
            raise not_filled(fill["cancel_reason"], nobody, none, side)
    filled, gross, fee = fill["filled"], fill["gross"], fill["fee"]
    out.update(order_id=fill["order_id"], filled_size=filled, limit_price=limit_price,
               avg_price=round(gross / filled, 6) if filled else None, premium_usd=cents(gross),
               fee_usd=round(fee, 6), venue_fee_usd=cents(fee), platform_fee_usd=0.0)
    if resting:
        out["resting"] = resting
        rail.watch_balance(trader.wallet, order=resting["order_id"], until=p["expiry_sec"])
    problem = None
    own = intent.get("price") is not None
    if side == "SELL":
        out["net_usd"] = cents(gross - fee)
        if own:
            if filled > 0 and gross / filled + 1e-6 < num(plan["price"]):
                problem = "sold at $%.4f per contract, under the approved %s" % (gross / filled, plan["price"])
        else:
            floor = intent.get("min_premium") if intent["op"] == "open" else intent.get("min_proceeds")
            if gross - fee + 0.01 < floor * (filled / size):
                problem = "sold for $%.2f net, under the approved minimum" % (gross - fee)
        if intent["op"] == "open":
            out["collateral"] = "%s USDC" % money(parts["strike"] * filled)
    else:
        out["total_cost_usd"] = cents(gross + fee)
        if own:
            if filled > 0 and gross / filled > num(plan["price"]) + 1e-6:
                problem = "bought at $%.4f per contract, over the approved %s" % (gross / filled, plan["price"])
        elif gross + fee > intent["max_cost"] * (filled / size) + 0.01:
            problem = "bought for $%.2f including fees, over the approved maximum" % (gross + fee)
    rail.mark_approval(state, "done", outcome=out)
    if intent["op"] in ("open", "buy") and filled > 0:
        rail.watch_balance(trader.wallet, expiries=[p["expiry_sec"]])
    if problem:
        raise Anomaly("%s. Stop and investigate." % problem, out)
    return out


def trade(args):
    intent, parts = trade_intent(args)
    wallet = rail.wallet_of_owner()
    state = rail.load_approval(args.idempotency_key)
    if state and state.get("payload", {}).get("intent") != intent:
        raise Refused("--idempotency-key %s was used for another trade; use a new key" % args.idempotency_key)
    trader, waiting = trader_of(wallet)
    if waiting:
        return waiting
    if state is None and intent["order"] == "rfq":
        cred = rail.enable_rfq(wallet, trader.cred)
        if cred.get("waiting_for"):
            return cred
    if state is None:
        rows, payload = plan_trade(trader, intent, parts, order_label(args.idempotency_key))
    else:
        rows, payload = None, None
    status, value = rail.approve(rows, args.idempotency_key, wallet, payload,
                                  purpose=rail.say("purpose_" + intent["op"]))
    if status == "waiting":
        return {"venue": "paradex", **value}
    if status == "done":
        return {**value["outcome"], "already_done": True}
    if status == "executing":
        raise Anomaly("this approved trade was already sent once and its outcome was not recorded; it is never "
                      "sent twice. Check `paradex.py orders` and the account.")
    try:
        return execute_trade(trader, value)
    except Refused as exc:
        rail.end_approval(args.idempotency_key, exc)
        raise


# --- cancel and orders -----------------------------------------------------------------------------

def orders(args):
    wallet = rail.wallet_of_owner()
    trader, waiting = trader_of(wallet)
    if waiting:
        return waiting
    account = read_account(trader)
    return {"venue": "paradex", "orders": account["openOrders"], "reserved_usd": account["reservedForOrdersUsd"]}


def cancel(args):
    import account as account_mod
    wallet = rail.wallet_of_owner()
    trader, waiting = trader_of(wallet)
    if waiting:
        return waiting
    key = args.idempotency_key
    state = rail.load_approval(key)
    if state and state["payload"].get("order_id") != args.order_id:
        raise Refused("--idempotency-key %s was used for another action; use a new key" % key)
    rows = payload = None
    if state is None:
        try:
            order = account_mod.paradex_order(trader.get("/v1/orders/%s" % args.order_id))
        except ParadexError as exc:
            if exc.answered:
                raise Refused("no resting order %s on the Paradex account; nothing to cancel" % args.order_id)
            raise
        if order["status"] != "open":
            raise Refused("order %s is %s, not resting; nothing to cancel" % (args.order_id, order["status"]))
        side = str(order["side"]).upper()
        rows = [("Action", rail.say("act_cancel", id=args.order_id[:50])), ("Venue", "Paradex"),
                ("Order", rail.say("cancel_order", side=rail.say("side_" + side) if side in ("BUY", "SELL") else side,
                                   size=order["size"], instrument=order["instrument"],
                                   price=order["limitPricePerUnitUsd"], filled=order["filledSize"])),
                ("Account", short_account(trader.account))]
        payload = {"order_id": args.order_id, "instrument": order["instrument"]}
    status, value = rail.approve(rows, key, wallet, payload, purpose=rail.say("purpose_cancel"))
    if status == "waiting":
        return {"venue": "paradex", **value}
    if status == "done":
        return {**value["outcome"], "already_done": True}
    if status == "executing":
        raise Anomaly("this cancel was already sent once and its outcome was not recorded; check `paradex.py orders`")
    p = value["payload"]
    rail.mark_approval(value, "executing")
    try:
        trader.delete("/v1/orders/%s" % p["order_id"])
    except ParadexError as exc:
        if exc.answered:
            why = "Paradex refused the cancel (%s)" % (exc.detail or exc)
            rail.end_approval(key, why)
            raise Refused(why)
        raise
    out = {"venue": "paradex", "cancelled": p["order_id"], "instrument": p["instrument"]}
    rail.mark_approval(value, "done", outcome=out)
    return out


def setup(args):
    wallet = rail.wallet_of_owner()
    cred = trade_login(wallet)
    if cred.get("waiting_for"):
        return cred
    if not cred.get("key"):
        raise Refused("a teardown sets up no trading key; nothing was done")
    if args.rfq:
        cred = rail.enable_rfq(wallet, cred)
        if cred.get("waiting_for"):
            return cred
    return {"venue": "paradex", "ready": True, "wallet": wallet, "account": cred["account"],
            "trading_key": cred["publicKey"], "rfq": bool(cred.get("rfq"))}


def deposit(args):
    import funding
    return funding.deposit(args)


def withdraw(args):
    import funding
    return funding.withdraw(args)


#: Read-only commands that live in their own modules; each takes the rest of the command line.
READS = {"markets": ("quote", ["chain"]), "chain": ("quote", ["chain"]), "screen": ("quote", ["screen"]),
         "minimum": ("quote", ["minimum"]), "quote": ("quote", ["quote"]), "ticker": ("market", ["ticker"]),
         "settlement": ("market", ["settlement"]), "account": ("account", [])}


def read_command(name, rest):
    module, head = READS[name]
    if name == "markets" and "--underlying" in rest:
        return rail.refuse(2, "refused: markets lists every underlying; one underlying's strikes are "
                              "`chain --underlying`")
    mod = __import__(module)
    try:
        return mod.main(head + rest) or 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    except Exception as exc:  # noqa: BLE001 - one line for the skill to read
        return rail.refuse(1, "error: %s" % exc)


BOUND_WALLET_REFUSAL = (
    "refused: that Butler wallet belongs to a duty (%s), so a chat does not act for it and nothing was filed. "
    "Delete or stop that duty; its teardown brings the money home. Reading it is `account --wallet <address>`")
#: What a chat may do for a free Butler wallet: take its money out, never put any in.
FREE_WALLET_OPS = ("orders", "setup", "cancel", "close", "withdraw")
FREE_WALLET_ONLY_OUT = ("refused: for another Butler wallet a chat only brings money out of Paradex (cancel, close, "
                        "withdraw); nothing was filed")


DUTY_ON_MAIN = ("refused: this duty signs with the owner's main wallet, and Paradex runs in a duty only from the "
                "duty's own wallet; nothing was done. File it with its own wallet")
DUTY_OTHER_WALLET = "refused: this duty signs with its own wallet %s, not %s; leave --wallet out. Nothing was done"


def own_wallet(args):
    """In a duty's run, act as the wallet Butler says signs there, hands-free: the refusal, or None. Its
    teardown is left alone: the Butler pinned that run to the wallet it empties."""
    if args.wallet and rail.pinned_to(args.wallet):
        return None
    signer = rail.duty_signer()
    if signer is None:
        return None
    address, scope = signer
    if scope == "main":
        return DUTY_ON_MAIN
    if args.wallet and args.wallet.lower() != address.lower():
        return DUTY_OTHER_WALLET % (address, args.wallet)
    args.wallet, args.auto_execute = address, True
    return None


def other_wallet(op, ref):
    """For `--wallet` in a chat: (its address, its id) for a free Butler wallet, or the refusal."""
    if not ref:
        return None, None, None
    try:
        row = rail.butler_wallet(ref)
    except Unreadable as exc:
        return None, None, "error: %s" % exc
    if row is None:
        return None, None, "refused: no Butler EVM wallet is named %s (`bevo-wallet list`); nothing was filed" % ref
    if row.get("boundDutyId"):
        return None, None, BOUND_WALLET_REFUSAL % row["boundDutyId"]
    if op not in FREE_WALLET_OPS:
        return None, None, FREE_WALLET_ONLY_OUT
    return rail.checksummed(row["address"]), row.get("walletId"), None


def watch_balance(argv):
    """The background run that follows a deposit or a resting order (rail.watch_balance)."""
    import account
    wallet = rail.checksummed(argv[argv.index("--wallet") + 1])
    rail.WALLET["override"] = wallet

    def read():
        body = account.read_paradex(wallet)
        if body.get("action") == "setup":
            raise Refused("no trading key")
        return body["account"]

    rail.balance_watch_loop(wallet, read)
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["watch-balance"]:
        return watch_balance(argv)
    if argv and argv[0] in READS:
        return read_command(argv[0], argv[1:])
    parser = rail.Parser(prog="paradex.py", description=__doc__.split("\n")[0],
                                     epilog="Also: %s (read-only)." % ", ".join(sorted(READS)))
    sub = parser.add_subparsers(dest="op", required=True)
    # A duty needs neither: it acts as the wallet Butler says signs there (`own_wallet`).
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--wallet", help="a Butler wallet other than the main one: a duty's own (with --auto-execute), "
                        "or in a chat a free one, by its label, id or address")
    common.add_argument("--auto-execute", action="store_true", help="sign hands-free (a duty's own wallet)")
    p = sub.add_parser("setup", aliases=["login"], parents=[common], help="set up the trading key (sign-in cards, once)")
    p.add_argument("--rfq", action="store_true", help="also turn RFQ on for the account (one more card, once)")
    sub.add_parser("orders", parents=[common], help="list resting orders")
    p = sub.add_parser("deposit", parents=[common], help="move the owner's USDC into Paradex through Layerswap")
    p.add_argument("--amount", type=float, required=True, help="USDC to deposit")
    p.add_argument("--idempotency-key", required=True, help="the deposit's key, ending :deposit")
    p.add_argument("--dry-run", action="store_true", help="read and plan; file nothing")
    for op in ("open", "buy", "close"):
        p = sub.add_parser(op, parents=[common])
        p.add_argument("--instrument", required=True)
        p.add_argument("--size", type=float, required=True)
        p.add_argument("--order", choices=["ioc", "gtc", "post-only", "rfq"], default="ioc")
        p.add_argument("--idempotency-key", required=True)
        if op == "open":
            p.add_argument("--min-premium", type=float, help="IOC/RFQ: the least received, after fees")
            p.add_argument("--max-collateral", type=float, required=True)
            p.add_argument("--min-price", type=float, help="GTC/post-only: the price per contract, before fees")
        if op == "buy":
            p.add_argument("--max-cost", type=float, help="IOC/RFQ: the most paid, fees included")
            p.add_argument("--max-price", type=float, help="GTC/post-only: the price per contract, before fees")
        if op == "close":
            p.add_argument("--min-proceeds", type=float, help="sell back a bought option for at least this")
            p.add_argument("--max-cost", type=float, help="buy back a sold put for at most this")
            p.add_argument("--min-price", type=float, help="GTC/post-only sell-back: the price per contract")
            p.add_argument("--max-price", type=float, help="GTC/post-only buy-back: the price per contract")
    p = sub.add_parser("cancel", parents=[common], help="take one resting order off the book")
    p.add_argument("--order", "--order-id", dest="order_id", required=True)
    p.add_argument("--idempotency-key", required=True)
    p = sub.add_parser("withdraw", parents=[common], help="withdraw free USDC to the owner's wallet on Base")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--amount", type=str, help="USDC to withdraw, to at most 6 decimals")
    how.add_argument("--all", action="store_true", help="every free USDC, to the last unit")
    p.add_argument("--idempotency-key", required=True)
    args = parser.parse_args(argv)
    try:
        why = own_wallet(args)
    except (Refused, Unreadable) as exc:
        return rail.refuse(1, "error: %s" % exc)
    if why:
        return rail.refuse(2, why)
    rail.AUTO_EXECUTE = args.auto_execute
    rail.IN_DUTY = args.auto_execute
    op = "setup" if args.op == "login" else args.op
    rail.FREE_WALLET["id"] = None
    if args.wallet and args.auto_execute:
        if not rail.ADDRESS.match(args.wallet):
            return rail.refuse(2, "refused: --wallet must be a 0x address")
        rail.WALLET["override"] = args.wallet
    elif args.wallet:
        # A chat acts for another Butler wallet only when it is free, every card filed for that wallet by
        # its id; a duty's wallet is that duty's, and its teardown empties it.
        address, wallet_id, why = other_wallet(op, args.wallet)
        if why:
            return rail.refuse(1 if why.startswith("error") else 2, why)
        rail.WALLET["override"] = address
        rail.FREE_WALLET["id"] = wallet_id or address
    args.op = op
    run = {"setup": setup, "orders": orders, "cancel": cancel, "withdraw": withdraw,
           "deposit": deposit}.get(op, trade)
    return rail.serve(run, args, Anomaly)


if __name__ == "__main__":
    sys.exit(main())
