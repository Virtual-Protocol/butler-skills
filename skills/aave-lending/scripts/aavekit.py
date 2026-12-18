"""The owner's USDC lent on Aave V3 (Base), read from Aave's own API, AaveKit.

`portfolio.py` (the Platforms row) and `aave.py status` (the chat) both split what is lent
here, so the row and the chat give the same figures.

AaveKit answers what is lent now (`userSupplies`) and every supply and withdrawal
(`userTransactionHistory`). Neither says how much of the balance is interest: that is the
balance less what went in and has not come out since the wallet last took everything out.
aUSDC sent to or from the wallet directly appears in neither list, and the history can
trail the chain by a little, so `split` refuses a figure that cannot be right rather than
show it.
"""
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

API = "https://api.v3.aave.com/graphql"
CHAIN = 8453
POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TIMEOUT = 10
PAGES = 20
CENT = Decimal("0.01")
# Far above anything USDC lending pays: interest past this is a supply the history has not caught up with.
MAX_YEARLY = Decimal("0.30")
YEAR = Decimal(365 * 24 * 3600)
DAY = Decimal(24 * 3600)

SUPPLIES = """query($r: UserSuppliesRequest!) { userSupplies(request: $r) {
  currency { address } balance { amount { value } } apy { value } } }"""
HISTORY = """query($r: UserTransactionHistoryRequest!) { userTransactionHistory(request: $r) {
  items { __typename
    ... on UserSupplyTransaction { amount { amount { value } } reserve { underlyingToken { address } } timestamp }
    ... on UserWithdrawTransaction { amount { amount { value } } reserve { underlyingToken { address } } timestamp } }
  pageInfo { next } } }"""


class Unavailable(Exception):
    def __init__(self, message, rate_limited=False):
        super().__init__(message)
        self.rate_limited = rate_limited


def _post(body):
    req = urllib.request.Request(API, json.dumps(body).encode(),
                                 {"Content-Type": "application/json", "User-Agent": "butler-aave-lending"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as f:
        return json.loads(f.read().decode())


def query(text, request, post=None):
    try:
        got = (post or _post)({"query": text, "variables": {"r": request}})
    except urllib.error.HTTPError as e:
        raise Unavailable("AaveKit answered %s" % e.code, rate_limited=e.code == 429)
    except Exception as e:
        raise Unavailable("AaveKit could not be read: %s" % e)
    if not isinstance(got, dict) or got.get("errors") or not isinstance(got.get("data"), dict):
        raise Unavailable("AaveKit refused the read: %s" % str(got.get("errors") if isinstance(got, dict) else got)[:200])
    return got["data"]


def _dec(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise Unavailable("AaveKit sent %r for an amount" % (value,))
    if not d.is_finite():
        raise Unavailable("AaveKit sent %r for an amount" % (value,))
    return d


def cents(x):
    """To the cent, as the row shows it; put in plus earned is then exactly the balance shown."""
    return x.quantize(CENT, ROUND_HALF_UP)


def _usdc(reserve):
    return str(((reserve or {}).get("underlyingToken") or {}).get("address") or (reserve or {}).get("address")).lower() == USDC


def lent(user, post=None):
    """(USDC lent now, interest included, APY in percent); (0, None) when nothing is."""
    rows = query(SUPPLIES, {"markets": [{"address": POOL, "chainId": CHAIN}], "user": user}, post).get("userSupplies")
    for row in rows or []:
        if _usdc(row.get("currency")):
            return _dec(row["balance"]["amount"]["value"]), round(float(_dec(row["apy"]["value"]) * 100), 2)
    return Decimal(0), None


def history(user, post=None):
    """The wallet's USDC supplies and withdrawals, oldest first, as (+amount | -amount, time)."""
    events, cursor = [], None
    for _ in range(PAGES):
        request = {"market": POOL, "chainId": CHAIN, "user": user, "pageSize": "FIFTY",
                   "filter": ["SUPPLY", "WITHDRAW"], "orderBy": {"date": "ASC"}}
        if cursor:
            request["cursor"] = cursor
        page = query(HISTORY, request, post).get("userTransactionHistory") or {}
        for item in page.get("items") or []:
            kind = item.get("__typename")
            if kind not in ("UserSupplyTransaction", "UserWithdrawTransaction") or not _usdc(item.get("reserve")):
                continue
            amount = _dec(item["amount"]["amount"]["value"])
            events.append((amount if kind == "UserSupplyTransaction" else -amount, item.get("timestamp")))
        cursor = (page.get("pageInfo") or {}).get("next")
        if not cursor:
            return events
    raise Unavailable("more than %d supplies and withdrawals to add up" % (PAGES * 50))


def _seconds_since(stamp, now):
    try:
        then = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    return Decimal(str(max(now - then.timestamp(), 0)))


def split(balance, events, now=None):
    """What of `balance` the owner put in and what is interest, as {put_in, earned}; None when
    the history cannot explain the balance.

    Put in is what went in and has not come out. Withdrawals carry interest, so once they
    catch up with what went in the wallet has taken everything out: the count starts again,
    and interest from a position already closed never counts as earned now.
    """
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    net, supplied, first = Decimal(0), Decimal(0), None
    for amount, stamp in events:
        if amount > 0 and net <= 0:
            net, supplied, first = Decimal(0), Decimal(0), stamp
        net += amount
        if amount > 0:
            supplied += amount
    # More went in than is there: aUSDC left by a transfer or a liquidation, or a withdrawal the history has not caught up with.
    if net > balance + CENT:
        return None
    put_in = min(max(net, Decimal(0)), balance)
    earned = balance - put_in
    if earned > CENT:
        age = _seconds_since(first, now) if first else None
        if age is None or earned > CENT + supplied * MAX_YEARLY * max(age, DAY) / YEAR:
            return None
    earned = cents(earned)
    return {"put_in": cents(balance) - earned, "earned": earned}
