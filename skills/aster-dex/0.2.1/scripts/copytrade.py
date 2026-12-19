#!/usr/bin/env python3
"""Copy trading on Aster DEX futures (`metadata.butler.copy`).

    copytrade.py copy-setup --idempotency-key <key> [--usd <amount>]   a copy duty: trading key and funding
    copytrade.py copy --action <json> --idempotency-key <key>          a copy duty: one copied order
    copytrade.py copy-watch [--cursor <cursor>]                        a duty or the verifier: read only
    copytrade.py copy-grant [--resume <pending>] [--signature <sig>]   the verifier: a read-only key

A copy leaves Aster through `venue.py withdraw` under its stop's key. Every answer is one JSON
line: `{"ok": true, ...}`, or `{"ok": false, "error": {"code", "message"}}` with exit 1 (a read
failed: run it again) or 2 (refused).

Nothing here files a card. A copy trades on its account's trading key; only `copy-setup` signs, as
the copy's own wallet, the approval of that key. The verifier's key is one the wallet approved with
spot trading, futures trading and withdrawals all off: it reads the account and can do nothing else
(probed live, 2026-12-16).
"""
import argparse
import base64
import hashlib
import json
import os
import re
import sys
import time
import zlib
from decimal import ROUND_FLOOR, Decimal

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aster  # noqa: E402
import aster_sign as s  # noqa: E402
from aster import D, ApiError, Refused  # noqa: E402

MARKET = "perps"
MIN_DEPOSIT_USD = aster.COPY_MIN_USD
# A copy is ready once this much is free at Aster: well under what any deposit of the minimum credits,
# and well over the withdrawal fee an exit leaves behind.
READY_FREE_USD = Decimal(5)
# How long a copy waits for its funding to reach its wallet before it gives up as below the minimum.
FUNDING_WAIT_S = 30 * 60
# Just after an exit emptied the account, what lands in the wallet is its withdrawal on its way home.
EXIT_HOLD_S = 600
DEPOSIT_TRIES = 3
# One copy-setup run goes on from step to step and waits out the swap and Aster's credit, starting no new
# step after this long: one step can take 300 s (a swap or a send), and the copy program kills a setup
# at 600 s. What is not done by then resumes on the next run under the same key.
SETUP_RUN_S = 240
SETUP_POLL_S = 5
# What `aster.ready` answers while a step is under way; any other answer ends the run.
SETUP_UNDER_WAY = ("waiting_funds", "bridging", "depositing", "crediting")
# An open fills within this much of the leader's price and of Aster's mid price, whichever guards more.
OPEN_BAND = Decimal("0.01")
# A close fills within this much of the mid price, wider for each time the server sends a missed close again.
CLOSE_BANDS = (Decimal("0.01"), Decimal("0.02"), Decimal("0.03"), Decimal("0.05"), Decimal("0.08"), Decimal("0.12"))
# What is kept back of the free margin, for Aster's rounding of fees and margin.
MARGIN_SLACK = Decimal("0.01")
CENT = Decimal("0.01")
# Aster takes a request for about a minute after it was signed: an order that got no answer may still land.
ORDER_LANDS_S = 70
KEY_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")

GRANT_DAYS = 90
GRANT_PURPOSE = {
    "key": "A read-only Aster key for copy trading (it cannot trade, move or withdraw)",
    "retire": "Remove the read-only Aster key this one replaces",
}
DEL_AGENT_FIELDS = (("AgentAddress", "string"), ("AsterChain", "string"), ("User", "string"), ("Nonce", "uint256"))

# copy-watch
WATCH_MAX_EVENTS = 60
WATCH_CURSOR_MAX = 4096
PAGE = 1000
# Aster answers orders and fills at most this far apart in one read.
WINDOW_MS = 7 * 86400 * 1000 - 1000
# Each read goes this far back past the cursor, for a fill Aster lists a moment late.
WATCH_OVERLAP_MS = 2000
# With nothing new the cursor still moves up, to this far behind now.
WATCH_TRAIL_MS = 60 * 1000
WATCH_FIRST_LOOKBACK_MS = 86400 * 1000
# A fill this recent may not show in the positions yet: a first read waits for it.
WATCH_QUIET_MS = 15000
# Positions that do not match the fills for this long are taken as they are, and read on from there.
WATCH_REBASE_S = 600
# The client order ids Aster gives the orders it places itself: a liquidation, an auto-deleveraging, a
# market's settlement.
FORCED_IDS = ("autoclose-", "adl_autoclose", "settlement_autoclose-")
MOVED_OK = ("SUCCESS", "COMPLETED", "COMPLETE", "CONFIRMED")
MOVED_BAD = ("FAILED", "FAILURE", "REJECTED", "CANCELLED", "CANCELED")


class Unreadable(Exception):
    code = "unreadable"


class NoCredential(Unreadable):
    code = "no_credential"


class RateLimited(Unreadable):
    code = "rate_limited"


def verifying():
    return os.environ.get("BEVO_VERIFY") == "1"


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def cents(d):
    return D(d).quantize(Decimal("0.01"), ROUND_FLOOR)


def num(value):
    try:
        return D(value if value not in (None, "") else 0)
    except Refused:
        return Decimal(0)


def label_of(key):
    """The order label a copy's key sanctions (the platform's short label): Aster's client order id."""
    return "cp-" + hashlib.sha256(key.encode()).hexdigest()[:20]


class State:
    """A command's progress under its key, so a rerun resumes it."""

    def __init__(self, kind, key):
        self.path = os.path.join(aster.HOME, "copy-%s-%s.json" % (kind, hashlib.sha256(key.encode()).hexdigest()[:32]))
        data = aster._read_json(self.path) or {}
        self.data = data if data.get("key") == key else {"key": key}

    def save(self):
        aster._write_private(self.path, self.data)


def exit_mark(owner):
    return os.path.join(aster.HOME, "copy-exited-%s.json" % owner.lower())


def exited_at(owner):
    """When an exit last emptied this wallet's account (`venue.py withdraw` under a key)."""
    return float((aster._read_json(exit_mark(owner)) or {}).get("at") or 0)


def copy_owner():
    """The copy duty's own wallet; refused outside a duty."""
    if not os.environ.get("BEVO_SERVICE_ID") or not aster.IN_DUTY:
        raise Refused("copy commands run only inside a duty that has its own wallet; nothing was done")
    owner = aster._owner(None)
    if aster.ON_MAIN:
        raise Refused("this duty signs with the owner's main wallet; a copy runs only on its own wallet")
    return owner


# ---- copy-setup ----------------------------------------------------------------------

SETTING_UP = {"ready": False, "reason": "setting_up"}


def copy_setup(key, usd):
    """The copy's trading key approved and its funding deposited, in one run where it can be: each step
    follows the last, and a swap or a deposit on its way is checked every few seconds for up to
    SETUP_RUN_S. A later run resumes under the same key. `--usd` caps what moves; the key keeps the
    budget of its first run. Ready once Aster credits the deposit, and ready from then on."""
    if not KEY_RE.match(key or ""):
        raise Refused("--idempotency-key: 1 to 128 letters, digits, `:`, `_`, `.` or `-`")
    budget = None if usd is None else cents(aster._positive(usd, "--usd")) if D(usd) > 0 else Decimal(0)
    aster.COPYING = True
    owner = copy_owner()
    st = State("setup", key)
    d = st.data
    if d.get("ready"):
        return {"ready": True}
    if "budget" not in d:
        d["budget"] = None if budget is None else str(budget)
        st.save()
    budget = None if d["budget"] is None else D(d["budget"])
    if budget is not None and budget < MIN_DEPOSIT_USD:
        return {"ready": False, "fatal": "below_minimum"}
    now = time.time()
    if now - exited_at(owner) < EXIT_HOLD_S:
        return SETTING_UP
    if not d.get("first_at"):
        d["first_at"] = now
        st.save()
    if "amount" not in d:
        wallet = aster._own_wallet(owner)
        if wallet is None:
            raise Refused("this duty's own wallet is not listed by `bevo-wallet list`; nothing was done")
        usdt = aster._usdt_on_bsc(owner)
        if usdt is None:
            return SETTING_UP
        cash = aster._usdc_on(wallet, 8453) + cents(usdt)
        waiting = now - d["first_at"] < FUNDING_WAIT_S
        if budget is not None and cash < budget - MIN_DEPOSIT_USD and waiting:
            return SETTING_UP  # the rest of the copy's funding may still be on its way
        amount = cents(cash if budget is None else min(cash, budget))
        if amount < MIN_DEPOSIT_USD:
            return SETTING_UP if waiting else {"ready": False, "fatal": "below_minimum"}
        d["amount"] = str(amount)
        st.save()
    started = time.time()
    while True:
        got = aster.ready(owner, str(READY_FREE_USD), d["amount"], key)
        status = got.get("status")
        if status not in SETUP_UNDER_WAY or time.time() + SETUP_POLL_S - started > SETUP_RUN_S:
            break
        time.sleep(SETUP_POLL_S)
    if status == "ready":
        d["ready"] = time.time()
        st.save()
        return {"ready": True}
    if status == "deposit_failed":
        d["failures"] = int(d.get("failures") or 0) + 1
        d["last_error"] = str(got.get("why") or "")[:200]
        st.save()
        if d["failures"] >= DEPOSIT_TRIES:
            return {"ready": False, "fatal": "deposit_failed"}
    return {**SETTING_UP, "stage": status}


# ---- copy: one copied order ---------------------------------------------------------

# Why a copied trade was skipped, as its copier reads it: the platform says which trade, then this, in the
# owner's app language. Nothing here for `nothing_held`, which the copier is not told of.
SKIP_WORDS = {
    "share_small": {
        "en": "Aster's smallest {coin} order is {least} {coin}, and your copy's share is under that. Following it "
              "takes about ${need}, and your copy has ${have}.",
        "ko": "Aster의 {coin} 최소 주문은 {least} {coin}인데, 복사 몫이 그보다 작아요. 따라 하려면 약 ${need}가 필요하고, "
              "복사에는 ${have}가 있어요.",
        "zh": "Aster 的 {coin} 最小下单量为 {least} {coin}，而你的跟单份额低于该数量。跟上这笔交易约需 ${need}，"
              "你的跟单现有 ${have}。"},
    "cash_short": {
        "en": "The smallest order takes about ${need} on Aster, and your copy has ${have} free there.",
        "ko": "최소 주문에 Aster에서 약 ${need}가 필요한데, 복사가 쓸 수 있는 금액은 ${have}예요.",
        "zh": "在 Aster 上最小一笔订单约需 ${need}，而你的跟单在那里可用 ${have}。"},
    "venue_cash_short": {
        "en": "Your copy doesn't have enough free money on Aster for this order.",
        "ko": "Aster에 이 주문을 낼 만큼 쓸 수 있는 돈이 없어요.",
        "zh": "你的跟单在 Aster 上的可用资金不足以下这笔订单。"},
    "close_small": {
        "en": "Aster's smallest {coin} order is {least} {coin}, and your copy's share of this close is under that.",
        "ko": "Aster의 {coin} 최소 주문은 {least} {coin}인데, 이번에 닫을 복사 몫이 그보다 작아요.",
        "zh": "Aster 的 {coin} 最小下单量为 {least} {coin}，而你的跟单此次应平仓的份额低于该数量。"},
    "not_filled": {
        "en": "Nobody on Aster took the order near the market price.",
        "ko": "Aster에서 시세 근처로 주문을 받아 준 사람이 없었어요.",
        "zh": "在 Aster 上，没有人在市价附近接单。"},
    "refused": {
        "en": "Aster didn't accept the order.",
        "ko": "Aster가 이 주문을 받지 않았어요.",
        "zh": "Aster 没有接受这笔订单。"},
    "expired": {
        "en": "The trade reached your copy too late to follow.",
        "ko": "거래가 복사에 너무 늦게 전달돼 따라 할 수 없었어요.",
        "zh": "这笔交易传到你的跟单时已太晚，无法跟上。"},
    "price_unknown": {
        "en": "There was no clear price to follow this trade at.",
        "ko": "이 거래를 따라 할 명확한 가격이 없었어요.",
        "zh": "没有明确的价格可用于跟上这笔交易。"},
    "market_limited": {
        "en": "{coin} trading is paused or limited on Aster right now.",
        "ko": "지금 Aster에서 {coin} 거래가 중단되었거나 제한되어 있어요.",
        "zh": "Aster 上的 {coin} 交易目前已暂停或受限。"},
    "price_off_mark": {
        "en": "The price had already moved more than {band}% past the leader's.",
        "ko": "가격이 이미 리더의 체결가에서 {band}% 넘게 움직였어요.",
        "zh": "价格已偏离领投者的成交价超过 {band}%。"},
    "fraction_unknown": {
        "en": "How much the leader traded isn't known.",
        "ko": "리더가 얼마나 거래했는지 알 수 없어요.",
        "zh": "无法得知领投者交易了多少。"},
    "opposite_held": {
        "en": "Your copy already holds a {coin} position the other way.",
        "ko": "복사가 이미 {coin} 반대 방향 포지션을 들고 있어요.",
        "zh": "你的跟单已持有 {coin} 的反向仓位。"},
    "unsupported": {
        "en": "Copies can't follow this kind of trade on Aster.",
        "ko": "Aster에서 이런 거래는 복사할 수 없어요.",
        "zh": "在 Aster 上，跟单无法跟随这类交易。"},
    "not_ready": {
        "en": "Your copy's Aster account wasn't ready to trade.",
        "ko": "복사의 Aster 계정이 거래할 준비가 되지 않았어요.",
        "zh": "你的跟单的 Aster 账户尚未准备好交易。"},
}


def skipped(reason, why=None, words=None, **values):
    """`message` is why in the copier's words (`words` in SKIP_WORDS, the reason itself by default); `why`, for
    the copy's records, is what Aster or this skill said, where `reason` is one word for many."""
    said = SKIP_WORDS.get(words or reason)
    return {"status": "skipped", "reason": reason,
            **({"message": said[aster._owner_lang()].format(**values)} if said else {}),
            **({"detail": str(why)[:200]} if why else {})}


def short_of(reason, need, have, **values):
    """A skip for want of money: about what the copy would need to follow the open, and what it has."""
    need, have = f"{aster._ceil(need, CENT):.2f}", f"{aster._floor(have, CENT):.2f}"
    return skipped(reason, f"needs ${need}, has ${have}",
                   "cash_short" if reason == "venue_cash_short" else "share_small", need=need, have=have, **values)


def expired(at):
    t = aster._fill_time(at) if isinstance(at, str) else None
    return t is not None and time.time() > t


def prices(name):
    """(mid, mark) now; None where Aster quotes none."""
    book = aster.public("/fapi/v3/ticker/bookTicker", [("symbol", name)]) or {}
    bid, ask = num(book.get("bidPrice")), num(book.get("askPrice"))
    mark = num((aster.public("/fapi/v3/premiumIndex", [("symbol", name)]) or {}).get("markPrice"))
    return ((bid + ask) / 2 if bid > 0 and ask > 0 else None), (mark if mark > 0 else None)


def executed(order):
    filled = num(order.get("executedQty"))
    cost = num(order.get("cumQuote")) or filled * num(order.get("avgPrice"))
    return {"status": "executed", "fill": {"quantity": float(filled), "amountUsd": float(round(cost, 6)),
                                           "price": float(round(cost / filled, 8)), "venueRef": str(order["orderId"])}}


def settle(owner, name, label, order):
    """An IOC can answer before it has matched: read it again."""
    for _ in range(3):
        if order.get("status") not in ("NEW", "PARTIALLY_FILLED"):
            break
        time.sleep(1)
        order = aster._order_by_client(owner, name, label) or order
    return order


def fit_leverage(brackets, lev, notional_at):
    """The leader's leverage, lowered to what Aster allows a position of the size it makes."""
    for bracket in brackets:
        most = min(lev, int(bracket["initialLeverage"]))
        if notional_at(most) < D(bracket["notionalCap"]):
            return most
    return min(lev, int(brackets[-1]["initialLeverage"]))


def plan_close(held, pair, action, side, fraction, mid, mark):
    step, tick = D(pair["step"]), D(pair["tick"])
    amt = D(held["positionAmt"]) if held else Decimal(0)
    if not amt or (amt > 0) != (side == "long"):
        return None, skipped("nothing_held")
    qty = abs(amt) if fraction >= Decimal("0.999") else aster._floor(abs(amt) * fraction, step)
    low = max(D(pair["minQty"]), step)
    if qty < low:
        return None, skipped("below_minimum", words="close_small", coin=aster._coin(pair["market"]),
                             least=aster._text(low))
    band = CLOSE_BANDS[min(max(0, int(num(action.get("retry")))), len(CLOSE_BANDS) - 1)]
    buy = side == "short"
    price = aster._ceil(mid * (1 + band), tick) if buy else aster._floor(mid * (1 - band), tick)
    return {"side": "BUY" if buy else "SELL", "qty": qty, "price": aster.within_bounds(price, mark, pair, buy),
            "reduceOnly": True}, None


def plan_open(owner, held, pair, action, side, fraction, mid, mark):
    inst = action.get("instrument")
    name, step, tick = pair["market"], D(pair["step"]), D(pair["tick"])
    buy = side == "long"
    if held and (D(held["positionAmt"]) > 0) != buy:
        return None, skipped("opposite_held", coin=aster._coin(name))  # it would net as a close nobody asked for
    leader = action.get("leaderFill") if isinstance(action.get("leaderFill"), dict) else {}
    lead = num(leader.get("priceUsd") if leader.get("priceUsd") is not None else leader.get("price"))
    if not lead > 0:
        return None, skipped("price_unknown")
    lev = int(num(inst.get("leverage")))
    if lev < 1:
        return None, skipped("unsupported")
    bound = min(lead, mid) * (1 + OPEN_BAND) if buy else max(lead, mid) * (1 - OPEN_BAND)
    if (buy and bound < mid) or (not buy and bound > mid):
        # The market has moved past the leader's price by more than the band.
        return None, skipped("price_off_mark", band=aster._text(OPEN_BAND * 100))
    bound = aster.within_bounds(aster._floor(bound, tick) if buy else aster._ceil(bound, tick), mark, pair, buy)
    margin = max(num(aster.signed(owner, "GET", "/fapi/v3/account").get("availableBalance")), Decimal(0))
    free = max(margin - MARGIN_SLACK, Decimal(0))
    book = action.get("book") if isinstance(action.get("book"), dict) else {}
    # The share is of the copy's whole cash: Aster's free margin plus the server's count of the copy
    # wallet's (and its other skills') cash. Only what is at Aster can be spent.
    wallet = max(num(book.get("cashUsd")), Decimal(0))
    spend = fraction * (wallet + free)
    taker, _ = aster._rates(owner, name)
    rate = taker if taker is not None else Decimal("0.0005")
    # Aster holds margin at the order's own price, and the loss that price would open with, until it fills.
    worst = max(bound, mark or bound)
    open_loss = max(Decimal(0), (bound - mark) if buy else (mark - bound)) if mark else Decimal(0)

    def unit_cost(lev):
        """What one unit takes of the share, and what Aster holds for it until the order fills."""
        return (1 / D(lev) + rate) * mid, worst / lev + open_loss + worst * rate

    def size(lev):
        share, hold = unit_cost(lev)
        return aster._floor(min(min(spend, free) / share, free / hold), step)

    if held:
        lev = int(D(held["leverage"]))  # Aster does not lower an isolated position's leverage while it is open
    else:
        brackets = aster._brackets(owner, name)
        if brackets:
            lev = fit_leverage(brackets, lev, lambda x: size(x) * mid)
    qty = size(lev)
    if D(pair["maxQty"]) > 0:
        qty = min(qty, D(pair["maxQty"]))
    low = max(D(pair["minQty"]), step)
    if qty < low or qty * mid < D(pair["minNotional"]):
        share, hold = unit_cost(lev)
        least = max(low, aster._ceil(D(pair["minNotional"]) / mid, step))
        smallest = {"coin": aster._coin(name), "least": aster._text(least)}
        if spend > free and aster._floor(spend / share, step) >= least:
            return None, short_of("venue_cash_short", least * max(share, hold) + MARGIN_SLACK, margin, **smallest)
        return None, short_of("below_minimum", least * max(share / fraction, hold) + MARGIN_SLACK, wallet + margin,
                              **smallest)
    return {"side": "BUY" if buy else "SELL", "qty": qty, "price": bound, "leverage": lev, "held": bool(held)}, None


def plan_order(owner, action):
    """((pair, plan), None) or (None, the skip) for this copy's share of the action."""
    verb, side = action.get("verb"), action.get("side")
    inst = action.get("instrument") if isinstance(action.get("instrument"), dict) else {}
    size = action.get("size") if isinstance(action.get("size"), dict) else {}
    if verb not in ("open", "close") or side not in ("long", "short") or action.get("market", MARKET) != MARKET:
        return None, skipped("unsupported")
    wanted = str(inst.get("positionKey") or inst.get("name") or "")
    pair = next((r for r in aster._symbols() if r["market"] == wanted), None)
    if pair is None:
        return None, skipped("unsupported")
    opening = verb == "open"
    fraction = num(size.get("cashFraction" if opening else "positionFraction"))
    if size.get("basis") not in (None, "cash" if opening else "position") or not 0 < fraction <= 1:
        return None, skipped("fraction_unknown")
    mid, mark = prices(wanted)
    if opening and pair["status"] != "TRADING":
        return None, skipped("price_unknown", words="market_limited", coin=aster._coin(wanted))
    if not mid:
        return None, skipped("price_unknown")
    held = next(iter(aster._positions(owner, wanted)), None)
    plan, skip = (plan_open(owner, held, pair, action, side, fraction, mid, mark) if opening
                  else plan_close(held, pair, action, side, fraction, mid, mark))
    return (None, skip) if skip else ((pair, plan), None)


def clear_refusal(e):
    """Whether Aster answered no to this request, rather than failing to answer it."""
    return isinstance(e, ApiError) and 400 <= e.status < 500 and e.status not in (408, 418, 429) \
        and e.code not in (-1000, -1001, -1003, -1006, -1007, -1021)


def copy(action_text, key):
    """One copied action, sized to this copy and sent at most once under its key: Aster's client order
    id is the key's label, so a rerun finds the order it sent rather than send another. An order nobody
    took is not sent again here; the server sends a missed close again as a new action."""
    aster.COPYING = True
    if not KEY_RE.match(key or ""):
        raise Refused("--idempotency-key: 1 to 128 letters, digits, `:`, `_`, `.` or `-`")
    owner = copy_owner()
    st = State("copy", key)
    d = st.data

    def answer(out):
        d["outcome"] = out
        st.save()
        return out

    def result(name, label, order):
        order = settle(owner, name, label, order)
        return answer(executed(order) if num(order.get("executedQty")) > 0
                      else skipped("not_filled", "nobody traded inside the price bound"))

    if d.get("outcome"):
        return d["outcome"]
    label = label_of(key)
    if d.get("sent_at"):
        found = aster._order_by_client(owner, d["market"], label)
        if found:
            return result(d["market"], label, found)
        if time.time() - d["sent_at"] < ORDER_LANDS_S:
            raise Unreadable("the order sent a moment ago may still reach Aster; the same key is run again")
    try:
        action = json.loads(action_text)
        if not isinstance(action, dict):
            raise ValueError
    except (TypeError, ValueError):
        return answer(skipped("unsupported"))
    if expired(action.get("expiresAt")):
        return answer(skipped("expired"))
    if not aster._creds(owner).get("approved"):
        return answer(skipped("not_ready"))
    planned, skip = plan_order(owner, action)
    if skip:
        return answer(skip)
    pair, plan = planned
    name = pair["market"]
    if plan.get("leverage") and not plan["held"]:
        try:
            mode, _ = aster._ensure_isolated(owner, name, plan["leverage"])
        except ApiError as e:
            if clear_refusal(e):
                return answer(skipped("unsupported", e))
            raise
        if mode != "isolated":
            return answer(skipped("unsupported", "the market would stay on cross margin"))
    d.update(sent_at=time.time(), market=name)
    st.save()
    params = [("symbol", name), ("side", plan["side"]), ("type", "LIMIT"), ("timeInForce", "IOC"),
              ("quantity", aster._text(plan["qty"])), ("price", aster._text(plan["price"])),
              ("reduceOnly", "true" if plan.get("reduceOnly") else None), ("newClientOrderId", label),
              ("newOrderRespType", "RESULT")]
    try:
        order = aster.signed(owner, "POST", "/fapi/v3/order", params)
    except ApiError as e:
        if not clear_refusal(e):
            raise Unreadable(f"Aster did not take the order clearly ({e}); the same key is run again")
        found = aster._order_by_client(owner, name, label)
        if found:
            return result(name, label, found)
        if e.code in (-2018, -2019):
            return answer(skipped("venue_cash_short", e))
        return answer(skipped("not_filled", e, words="refused"))
    except Refused as e:
        raise Unreadable(f"the order may not have reached Aster ({e}); the same key is run again")
    return result(name, label, order)


# ---- copy-watch: what Aster says the wallet holds and did --------------------------

def encode_cursor(body):
    text = "v1." + base64.urlsafe_b64encode(zlib.compress(json.dumps(body, separators=(",", ":")).encode())).decode()
    if len(text) > WATCH_CURSOR_MAX:
        raise Unreadable("the cursor would be longer than 4096 characters; nothing was read")
    return text


def decode_cursor(text):
    try:
        if not text.startswith("v1."):
            raise ValueError
        body = json.loads(zlib.decompress(base64.urlsafe_b64decode(text[3:])))
        if not isinstance(body, dict) or not isinstance(body.get("t"), int) or not isinstance(body.get("p"), dict):
            raise ValueError
        return body
    except (ValueError, zlib.error, TypeError):
        raise Refused("--cursor is not one copy-watch gave")


def reader():
    """(wallet, fetch) for the wallet read: the verifier's key, or the duty's own. No fetch when the
    duty has no approved key yet."""
    if verifying():
        wallet = os.environ.get("BEVO_VERIFY_WALLET") or ""
        if not re.fullmatch(r"0x[0-9a-fA-F]{40}", wallet):
            raise Refused("BEVO_VERIFY_WALLET must be a 0x address; nothing was read")
        cred = granted()
        if not cred:
            raise NoCredential("no usable read-only key in BEVO_VERIFY_CREDENTIAL; run copy-grant")
        owner = wallet.lower()
        aster._CREDS[owner] = {**cred, "approved": True}
    else:
        if not os.environ.get("BEVO_SERVICE_ID"):
            raise Refused("copy-watch runs only inside a duty or the verifier; nothing was read")
        owner = aster._owner(None)
        if not aster._creds(owner).get("approved"):
            return owner, None
    return owner, lambda path, params=(), method="GET": aster.signed(owner, method, path, params)


def granted():
    """The read-only key in BEVO_VERIFY_CREDENTIAL, or None."""
    try:
        cred = json.loads(os.environ.get("BEVO_VERIFY_CREDENTIAL") or "null")
        if isinstance(cred, dict) and s.address_of(cred["key"]).lower() == str(cred["address"]).lower():
            return {k: cred[k] for k in ("key", "address", "expiresMs")}
    except (ValueError, KeyError, TypeError):
        pass
    return None


def rows_between(fetch, path, params, start, end):
    """Every row of a list Aster pages by time, whichever end of the range a full page comes from: a
    full page is read again as two halves, never cut silently."""
    out = []
    while start <= end:
        stop = min(end, start + WINDOW_MS)
        page = fetch(path, [*params, ("startTime", start), ("endTime", stop), ("limit", PAGE)]) or []
        if not isinstance(page, list):
            raise Unreadable("Aster's answer is not a list")
        if len(page) >= PAGE:
            if stop <= start:
                raise Unreadable("Aster lists more rows in one millisecond than it gives")
            middle = (start + stop) // 2
            page = (rows_between(fetch, path, params, start, middle)
                    + rows_between(fetch, path, params, middle + 1, stop))
        out += page
        start = stop + 1
    return out


def trade_ref(row):
    return f"{row['symbol']}:{row['id']}"


def fills_since(fetch, symbols, start, end):
    """Every fill on `symbols` from `start` on. Aster lists fills only a market at a time."""
    seen = {}
    for name in sorted(symbols):
        for r in rows_between(fetch, "/fapi/v3/userTrades", [("symbol", name)], start, end):
            row = {**r, "symbol": r.get("symbol") or name}
            if int(row["time"]) >= start:
                seen[trade_ref(row)] = row
    return list(seen.values())


def held_now(positions):
    return {p["symbol"]: float(num(p["positionAmt"])) for p in positions}


def group(rows):
    """Aster's fills as events, oldest first: an order's taker fills as one, each fill of a resting
    order on its own."""
    events, by_order = [], {}
    for r in sorted(rows, key=lambda r: (int(r["time"]), int(r["id"]))):
        buy = str(r.get("side")).upper() == "BUY"
        signed = float(num(r.get("qty"))) * (1 if buy else -1)
        fill = str(r["id"]) if r.get("maker") else None
        gid = (r["symbol"], str(r["orderId"]), fill)
        e = by_order.get(gid)
        if e is None:
            e = {"market": r["symbol"], "order": str(r["orderId"]), "fill": fill, "buy": buy, "signed": 0.0,
                 "rows": [], "ts": 0}
            by_order[gid] = e
            events.append(e)
        e["rows"].append(r)
        e["signed"] = round(e["signed"] + signed, 12)
        e["ts"] = max(e["ts"], int(r["time"]))
    events.sort(key=lambda e: (e["ts"], e["order"], str(e["fill"])))
    return events


def moved(start, events, back=False):
    """The positions after `events` from `start`, or before them with `back`."""
    pos = dict(start)
    for e in events:
        pos[e["market"]] = round(pos.get(e["market"], 0.0) + (-e["signed"] if back else e["signed"]), 12)
    return {k: v for k, v in pos.items() if abs(v) > 1e-12}


def same(a, b):
    return all(abs(a.get(k, 0.0) - b.get(k, 0.0)) <= 1e-9 for k in set(a) | set(b))


def fee_of(row):
    # A fee taken in another asset leaves the USDT balance alone: it is not the trade's dollars.
    return num(row.get("commission")) if str(row.get("commissionAsset") or "USDT").upper() in ("USDT", "USDC", "USDF") \
        else Decimal(0)


def label_parts(events, start):
    """Each event as the position before it makes it: an open (or an add), a close, or, through zero,
    a close of the old side and an open of the new one."""
    pos = dict(start)
    for e in events:
        before = pos.get(e["market"], 0.0)
        pos[e["market"]] = round(before + e["signed"], 12)
        qty = abs(e["signed"])
        gross = float(sum(num(r.get("quoteQty")) or num(r.get("price")) * num(r.get("qty")) for r in e["rows"]))
        fee = float(sum(fee_of(r) for r in e["rows"]))
        pnl = float(sum(num(r.get("realizedPnl")) for r in e["rows"]))

        def part(verb, side, amount, suffix="", fraction=None, part_pnl=None):
            share = amount / qty if qty else 0.0
            return {"verb": verb, "side": side, "qty": amount, "gross": gross * share, "fee": fee * share,
                    "suffix": suffix, "fraction": fraction, "pnl": part_pnl}

        opening, old = ("long" if e["buy"] else "short"), ("short" if before < 0 else "long")
        if abs(before) <= 1e-12 or (before > 0) == e["buy"]:
            e["parts"] = [part("open", opening, qty)]
        elif qty <= abs(before) + 1e-9:
            e["parts"] = [part("close", old, qty, fraction=max(1e-6, min(1.0, round(qty / abs(before), 6))),
                               part_pnl=pnl)]
        else:
            e["parts"] = [part("close", old, abs(before), fraction=1.0, part_pnl=pnl),
                          part("open", opening, qty - abs(before), suffix=":flip")]


def cash_before(events, cash_now, leverage):
    """Free margin before each fill, worked back from what is free now: an open takes its margin and
    fee, a close gives its margin back with its result, less its fee."""
    cash = cash_now
    for e in reversed(events):
        lev = leverage(e["market"]) or 1
        for p in reversed(e["parts"]):
            if p["verb"] == "open":
                cash += p["gross"] / lev + p["fee"]
            else:
                entry = p["gross"] - p["pnl"] if p["side"] == "long" else p["gross"] + p["pnl"]
                cash -= entry / lev + p["pnl"] - p["fee"]
            p["cash_before"] = max(0.0, cash)


def instrument(name, lev):
    """Opaque to the server: what a copy needs to place the same trade, the leader's leverage with it."""
    return {"positionKey": name, "name": name, **({"leverage": int(lev)} if lev else {})}


def watch_fill(owner, e, part, leverage, client):
    qty = part["qty"]
    fill = {"price": round(part["gross"] / qty, 8) if qty else 0.0, "amountUsd": round(part["gross"], 6),
            "feeUsd": round(part["fee"], 6), "quantity": round(qty, 9), "venueRef": e["order"],
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(e["ts"] / 1000)), "realisedUsd": None}
    lev = leverage(e["market"])
    out = {"idempotencyKey": aster.fill_key(owner, e["market"], e["order"], e["fill"]) + part["suffix"],
           "market": MARKET, "verb": part["verb"], "side": part["side"], "instrument": instrument(e["market"], lev),
           "fill": fill, "route": "gtc" if e["fill"] else "ioc"}
    if client:
        out["clientRef"] = client
    if client.startswith(FORCED_IDS):
        out["forced"] = True
    if part["verb"] == "close":
        out["positionFraction"] = part["fraction"]
        fill["realisedUsd"] = round(part["pnl"] - part["fee"], 6)
    else:
        out["spendUsd"] = round(part["gross"] / (lev or 1) + part["fee"], 6)
        out["venueCashBeforeUsd"] = round(part["cash_before"], 6)
    return out


def move_state(row):
    state = str(row.get("state") or row.get("status") or "").upper()
    return "ok" if state in MOVED_OK else "bad" if state in MOVED_BAD else "moving"


def stable_moves(got):
    """The rows of Aster's deposit and withdrawal list that are in a stablecoin."""
    rows = got if isinstance(got, list) else (got or {}).get("data") or (got or {}).get("rows") or []
    return [r for r in rows if str(r.get("asset") or "").upper() in ("USDT", "USDC", "USDF")]


def flows_of(rows):
    out = {"depositedUsd": 0.0, "withdrawnUsd": 0.0, "transferredOutUsd": 0.0}
    for r in rows:
        kind, state = str(r.get("type") or "").upper(), move_state(r)
        if kind == "DEPOSIT" and state == "ok":
            out["depositedUsd"] += float(num(r.get("amount")))
        elif kind.startswith("WITHDRAW") and state != "bad":
            out["withdrawnUsd"] += float(abs(num(r.get("amount"))))
    return {k: round(v, 6) for k, v in out.items()}


def account_shape(account, positions, orders, rows, leverage):
    """`account`, in the shape every venue answers (venue.py precheck's)."""
    import venue
    free = venue._free(account)
    fee = aster._withdraw_fee() if free >= venue.CENT else Decimal(0)
    sendable = max(free - fee, Decimal(0))
    moving = sum((abs(num(r.get("amount"))) for r in rows if move_state(r) == "moving"), Decimal(0))
    out = {"freeUsd": float(cents(sendable)), "inTransitUsd": float(cents(moving)), "positions": [], "orders": []}
    for p in positions:
        title, value = venue._title(p)
        out["positions"].append({"key": str(p["symbol"]), "title": title, "valueUsd": value, "closable": True})
    for o in orders:
        row = aster._order_row(o)
        left = num(o.get("origQty")) - num(o.get("executedQty"))
        held = Decimal(0) if row["reduceOnly"] or row["trigger"] else left * num(o.get("price"))
        out["orders"].append({"key": row["orderId"], "title": row["what"],
                              "reservedUsd": float(cents(max(held, Decimal(0)) / (leverage(o["symbol"]) or 1)))})
    if venue.CENT <= free <= fee:
        out["held"] = [{"key": "dust", "title": venue.DUST_TITLE, "valueUsd": float(cents(free))}]
    return out


def watch(cursor_text):
    """Read only: the account at Aster and its fills since the cursor, oldest first. Signs nothing with
    the wallet, files no card and writes nothing."""
    as_of = now_iso()
    owner, fetch = reader()
    if fetch is None:
        return {"schema": 1, "asOf": as_of, "notUsed": True}
    state = decode_cursor(cursor_text) if cursor_text else None
    try:
        account = fetch("/fapi/v3/account") or {}
    except Refused as e:
        if str(e) == aster.NOT_DEPOSITED:
            return {"schema": 1, "asOf": as_of, "notUsed": True}
        raise
    now_ms = int(time.time() * 1000)
    risk = fetch("/fapi/v3/positionRisk") or []
    positions = [p for p in risk if num(p.get("positionAmt")) != 0]
    if any(str(p.get("positionSide") or "BOTH").upper() != "BOTH" for p in positions):
        raise Unreadable("the account holds both sides of a market at once, which cannot be copied")
    orders = fetch("/fapi/v3/openOrders") or []
    rows = stable_moves(fetch("/fapi/v3/aster/deposit-withdraw-history", method="POST"))
    levs = {p["symbol"]: int(num(p.get("leverage"))) or None for p in risk}

    def leverage(name):
        if name not in levs:
            row = next(iter(fetch("/fapi/v3/positionRisk", [("symbol", name)]) or []), {})
            levs[name] = int(num(row.get("leverage"))) or None
        return levs[name]

    now, resting = held_now(positions), sorted({o["symbol"] for o in orders})
    out = {"schema": 1, "asOf": as_of, "equityUsd": float(round(num(account.get("totalMarginBalance")), 2)),
           "cashUsd": float(cents(max(num(account.get("availableBalance")), Decimal(0)))),
           "subaccounts": {"total": 1, "readable": 1}, "flows": flows_of(rows),
           "positions": [{"positionKey": p["symbol"], "market": MARKET,
                          "side": "long" if num(p["positionAmt"]) > 0 else "short",
                          "quantity": float(abs(num(p["positionAmt"]))),
                          "instrument": instrument(p["symbol"], levs.get(p["symbol"]))} for p in positions],
           "fills": [], "account": account_shape(account, positions, orders, rows, leverage)}
    since = state["t"] if state else now_ms - WATCH_FIRST_LOOKBACK_MS
    start_ms = since - WATCH_OVERLAP_MS
    placed = rows_between(fetch, "/fapi/v3/allOrders", [], start_ms, now_ms)
    # A market fills only on an order it had resting at the cursor or one placed since.
    symbols = set(now) | set(resting) | {o["symbol"] for o in placed}
    if state:
        symbols |= set(state["p"]) | set(state.get("o") or [])
    trades = fills_since(fetch, symbols, start_ms, now_ms)

    def cursor(t, ids, pos, waiting):
        return encode_cursor({"t": t, "s": ids, "p": pos, "o": waiting})

    if state is None:
        if any(now_ms - int(r["time"]) < WATCH_QUIET_MS for r in trades):
            raise Unreadable("a fill a moment ago may not show in the positions yet; read again next tick")
        out["cursor"] = cursor(now_ms - WATCH_QUIET_MS, [], now, resting)
        return out
    seen, snap = set(state.get("s") or []), state["p"]
    fresh = [r for r in trades if trade_ref(r) not in seen]
    if not fresh:
        t = now_ms - WATCH_TRAIL_MS
        keep = t <= since or not same(snap, now)
        ids = [trade_ref(r) for r in trades if int(r["time"]) >= t - WATCH_OVERLAP_MS]
        out["cursor"] = cursor_text if keep else cursor(t, ids, now, resting)
        return out
    events = group(fresh)
    start = dict(snap)
    if not same(moved(start, events), now):
        if now_ms - events[-1]["ts"] < WATCH_REBASE_S * 1000:
            raise Unreadable("Aster's positions do not match its fills yet (a fill not shown in the positions, or "
                             "not listed); read again next tick")
        start = moved(now, events, back=True)  # a move with no fill: taken as it is
    label_parts(events, start)
    cash_before(events, float(max(num(account.get("availableBalance")), Decimal(0))), leverage)
    clients = {(o["symbol"], str(o["orderId"])): str(o.get("clientOrderId") or "") for o in placed + orders}

    def client_of(e):
        ref = (e["market"], e["order"])
        if ref not in clients:
            row = fetch("/fapi/v3/order", [("symbol", ref[0]), ("orderId", ref[1])]) or {}
            clients[ref] = str(row.get("clientOrderId") or "")
        return clients[ref]

    taken, last = [], since
    for e in events:
        if len(taken) >= WATCH_MAX_EVENTS and e["ts"] != last:
            break
        taken.append(e)
        last = max(last, e["ts"])
        for part in e["parts"]:
            out["fills"].append(watch_fill(owner, e, part, leverage, client_of(e)))
    done = {trade_ref(r) for e in taken for r in e["rows"]} | seen
    ids = sorted(trade_ref(r) for r in trades if trade_ref(r) in done and int(r["time"]) >= last - WATCH_OVERLAP_MS)
    # A market whose fills wait for the next read stays one to read.
    waiting = sorted(set(resting) | {e["market"] for e in events[len(taken):]})
    out["cursor"] = cursor(last, ids, moved(start, taken), waiting)
    return out


def copy_watch(cursor_text):
    try:
        if cursor_text:
            decode_cursor(cursor_text)
        return watch(cursor_text)
    except ApiError as e:
        if e.status in (418, 429) or e.code == -1003:
            raise RateLimited(f"Aster asked to slow down ({e}); read again shortly")
        raise Unreadable(f"Aster could not be read ({e})")
    except Refused as e:
        if str(e) in (aster.KEY_REFUSED, aster.NEEDS_SETUP):
            raise NoCredential("Aster no longer takes the key; run copy-grant again")
        if "cannot reach Aster" in str(e):
            raise Unreadable(str(e))
        raise
    except Unreadable:
        raise
    except Exception as e:  # noqa: BLE001 - one line saying so, never a traceback on stdout
        raise Unreadable(f"copy-watch failed ({type(e).__name__}: {e})")


# ---- copy-grant: a read-only key for the verifier -----------------------------------

def b64_json(value):
    return base64.urlsafe_b64encode(json.dumps(value, separators=(",", ":")).encode()).decode().rstrip("=")


def un_b64_json(text):
    try:
        return json.loads(base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)))
    except ValueError:
        raise Refused("the pending is not one copy-grant gave")


def grant_fields(wallet, p):
    return {"user": s.checksum(wallet), "nonce": p["nonce"], "agentName": p["name"], "agentAddress": p["address"],
            "expired": str(p["expiresMs"]), "signatureChainId": str(aster.REGISTER_CHAIN), "canSpotTrade": "false",
            "canPerpTrade": "false", "canWithdraw": "false"}


def retire_message(wallet, p):
    return {"AgentAddress": p["old"], "AsterChain": "Mainnet", "User": s.checksum(wallet), "Nonce": p["nonce"]}


def grant_ask(wallet, p):
    if p["step"] == "key":
        primary, fields = "Message", s.MESSAGE_FIELDS
        message = {"msg": aster._register_message(grant_fields(wallet, p))}
    else:
        primary, fields, message = "DelAgent", DEL_AGENT_FIELDS, retire_message(wallet, p)
    typed = {"domain": s.aster_domain(aster.REGISTER_CHAIN), "types": aster._types(primary, fields),
             "primaryType": primary, "message": message}
    return {"needsSignature": {"kind": "typedData", "payload": typed, "purpose": GRANT_PURPOSE[p["step"]]},
            "pending": b64_json(p)}


def grant_signed(digest, signature, wallet):
    try:
        signer = s.recover(digest, signature).lower()
    except (ValueError, TypeError):
        signer = ""
    if signer != wallet:
        raise Refused(f"the signature is not {wallet}'s over what was asked; nothing was done")


def copy_grant(resume, signature):
    """The wallet approves a key of the verifier's own with every permission off (it reads and can do
    nothing else), and removes the one it replaces. Nothing is kept here: the key travels in `pending`
    from step to step, the same secret the credential holds."""
    if not verifying():
        raise Refused("copy-grant runs only in the verifier (BEVO_VERIFY=1); nothing was done")
    wallet = (os.environ.get("BEVO_VERIFY_WALLET") or "").lower()
    if not re.fullmatch(r"0x[0-9a-f]{40}", wallet):
        raise Refused("BEVO_VERIFY_WALLET must be a 0x address; nothing was done")
    pending = os.environ.get("BEVO_VERIFY_PENDING") or resume or ""
    if not pending:
        key = s.new_key()
        address = s.address_of(key)
        p = {"v": 1, "wallet": wallet, "step": "key", "key": key, "address": address,
             "name": f"ButlerRO-{address[2:10].lower()}", "expiresMs": int((time.time() + GRANT_DAYS * 86400) * 1000),
             "nonce": str(aster._nonce(aster.NONCE_AHEAD_S)), "old": (granted() or {}).get("address")}
        return grant_ask(wallet, p)
    p = un_b64_json(pending)
    if not isinstance(p, dict) or p.get("v") != 1 or p.get("wallet") != wallet or p.get("step") not in GRANT_PURPOSE:
        raise Refused("the pending is not one copy-grant gave for this wallet")
    sig = signature or os.environ.get("BEVO_VERIFY_SIGNATURE") or ""
    if p["step"] == "key":
        fields = grant_fields(wallet, p)
        grant_signed(s.message_digest(aster._register_message(fields), aster.REGISTER_CHAIN), sig, wallet)
        try:
            aster._http("POST", aster.API + "/fapi/v3/registerAndApproveAgent",
                        s.query([*fields.items(), ("signature", sig)]))
        except Refused as e:
            raise Unreadable(f"Aster did not take the read-only key ({e}); run copy-grant again")
        if p.get("old"):
            p.update(step="retire", nonce=str(aster._nonce(aster.NONCE_AHEAD_S)))
            return grant_ask(wallet, p)
    else:
        message = retire_message(wallet, p)
        grant_signed(s.typed_digest(s.aster_domain(aster.REGISTER_CHAIN), "DelAgent", DEL_AGENT_FIELDS, message), sig,
                     wallet)
        try:
            aster._http("DELETE", aster.API + "/fapi/v3/agent", s.query([
                ("agentAddress", p["old"]), ("asterChain", "Mainnet"), ("user", message["User"]),
                ("nonce", p["nonce"]), ("signature", sig), ("signatureChainId", aster.REGISTER_CHAIN)]))
        except Refused:
            pass  # it can only read, and it expires by itself
    return {"credential": {k: p[k] for k in ("key", "address", "name", "expiresMs")},
            "expiresAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(p["expiresMs"] / 1000))}


# ---- command line ---------------------------------------------------------------

def run(argv):
    p = argparse.ArgumentParser(prog="copytrade.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("copy-setup")
    c.add_argument("--idempotency-key", required=True)
    c.add_argument("--usd", help="move at most this much of the wallet's cash to Aster")
    c = sub.add_parser("copy")
    c.add_argument("--action", required=True)
    c.add_argument("--idempotency-key", required=True)
    c = sub.add_parser("copy-watch")
    c.add_argument("--cursor")
    c = sub.add_parser("copy-grant")
    c.add_argument("--resume")
    c.add_argument("--signature")
    a = p.parse_args(argv)
    if verifying() and a.cmd not in ("copy-watch", "copy-grant"):
        raise Refused("the verifier runs only copy-watch and copy-grant; nothing was done")
    if a.cmd == "copy-setup":
        return copy_setup(a.idempotency_key, a.usd)
    if a.cmd == "copy":
        return copy(a.action, a.idempotency_key)
    if a.cmd == "copy-watch":
        return copy_watch(a.cursor)
    return copy_grant(a.resume, a.signature)


def cli(argv, write=print):
    try:
        out = run(argv)
    except Unreadable as e:
        retry = {"retry": True} if isinstance(e, RateLimited) else {}
        write(json.dumps({"ok": False, **retry, "error": {"code": e.code, "message": str(e)[:300]}}))
        sys.stderr.write(f"error: {e}\n")
        return 1
    except Refused as e:
        write(json.dumps({"ok": False, "error": {"code": "refused", "message": str(e)[:300]}}))
        sys.stderr.write(f"refused: {e}\n")
        return 2
    write(json.dumps({"ok": True, **out}))
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
