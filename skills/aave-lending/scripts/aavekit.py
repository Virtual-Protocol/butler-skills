"""Aave's own API, AaveKit: the hashes of a wallet's supplies and withdrawals, which help
`ledger.py` find their blocks, and the balance and rate when the chain cannot be read.

Its history lists no aUSDC sent or received directly, so what was put in is never added up
from it.
"""
import json
import urllib.error
import urllib.request
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

API = "https://api.v3.aave.com/graphql"
CHAIN = 8453
POOL = "0xA238Dd80C259a72e81d7e4664a9801593F98d1c5"
USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
TIMEOUT = 10
CENT = Decimal("0.01")

SUPPLIES = """query($r: UserSuppliesRequest!) { userSupplies(request: $r) {
  currency { address } balance { amount { value } } apy { value } } }"""
HISTORY = """query($r: UserTransactionHistoryRequest!) { userTransactionHistory(request: $r) {
  items { __typename
    ... on UserSupplyTransaction { txHash reserve { underlyingToken { address } } }
    ... on UserWithdrawTransaction { txHash reserve { underlyingToken { address } } } } } }"""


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


def hashes(user, post=None):
    """Transaction hashes of the wallet's latest 50 supplies and withdrawals of USDC, newest first."""
    request = {"market": POOL, "chainId": CHAIN, "user": user, "pageSize": "FIFTY",
               "filter": ["SUPPLY", "WITHDRAW"], "orderBy": {"date": "DESC"}}
    page = query(HISTORY, request, post).get("userTransactionHistory") or {}
    return [item["txHash"] for item in page.get("items") or [] if item.get("txHash") and _usdc(item.get("reserve"))]
