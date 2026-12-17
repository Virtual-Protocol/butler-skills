#!/usr/bin/env python3
"""Closing a duty wallet out of Aster futures, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) [--idempotency-key <key>] --json

`precheck` says what the wallet's Aster futures account still holds and changes nothing.
`withdraw` cancels every order (stops too), with `--all` closes every position at the market,
and sends the free USDT to that same wallet on BNB Chain, never anywhere else. It is safe to run
again: each run starts from what Aster holds now.

A copy's Stop runs `withdraw --all --idempotency-key copyexit:<stopId>` until it answers `empty`.
Under a key every close is labelled with it, the money leaves once every position is closed, and
the answer adds `empty` and `withdrawalSent` (what every run under the key sent, less Aster's fee).

Aster shows an account only to a key the wallet approved, so both read under the trading key
aster.py keeps in the vault for the wallet. A withdrawal takes two signatures from the wallet
itself; `withdraw` has the duty's wallet give both, hands-free, and only as the one the Butler
pinned.
"""
import hashlib
import json
import os
import re
import sys
import time
from decimal import Decimal

# A `__pycache__` beside the scripts would read as a changed install, which the Butler refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aster  # noqa: E402
import portfolio  # noqa: E402

VENUE = "aster-dex"
ROWS_MAX = 200
CENT = Decimal("0.01")
# The Butler kills a venue command at 120 s; what is not done by then is done on the next run.
BUDGET = 90
CASH_TITLE = "USDT to this wallet on BNB Chain"
DUST_TITLE = "Aster balance no larger than Aster's withdrawal fee"
CASH_ONCE_TITLE = "USDT to this wallet on BNB Chain, once every position is closed"
ARRIVING_TITLE = "USDT on its way into Aster"
KEY_RE = re.compile(r"[A-Za-z0-9:_-]{1,96}")
ATTEMPTS_MAX = 20
LANDS_WITHIN_S = 3600


def _usd(value):
    return float(max(aster.D(value or 0), Decimal(0)).quantize(CENT))


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _free(account):
    """The USDT a withdrawal can take out now, exactly as Aster gives it: rounding it down to the
    cent would leave the rest at Aster for good."""
    usdt = next((a for a in account.get("assets") or [] if a.get("asset") == "USDT"), {})
    most = aster.D(usdt.get("maxWithdrawAmount") or account.get("maxWithdrawAmount") or 0)
    return max(most, Decimal(0))


def _title(p):
    row = aster._position_row(p)
    return f"{row['market']} {row['side']} {row['size']}", _usd(aster._position_worth(row))


def first_deposit(address):
    """Dollars of a first deposit still on its way: Aster knows no account until it lands."""
    return _usd(sum((aster.D(str(r["amount"])) for r in _sent_in(address)
                     if time.time() - float(r["at"]) < aster.READY_CREDIT_WAIT_S), Decimal(0)))


def close_out(address, rows=None):
    """What `precheck` prints, as the `closeOut` portfolio.py sends with its own read (`rows`: the
    account, positions and orders it just read; None before Aster knows the account). None when some
    of it could not be read: the Butler then runs `precheck` itself."""
    got = {**_empty(), "inTransitUsd": first_deposit(address)} if rows is None else precheck(address, rows=rows)
    if not got["readable"]:
        return None
    return {**{k: got[k] for k in ("freeUsd", "inTransitUsd", "orders")},
            "positions": [{"size": None, "fairPrice": None, "fairSource": None, "closePrice": None,
                           "entryPrice": None, "expiresAt": None, **p} for p in got["positions"]],
            "held": got.get("held", []), "holdUntil": None}


def precheck(address, fetch=None, rows=None):
    """`freeUsd` is what would reach the wallet: Aster takes its fee out of the amount withdrawn."""
    try:
        if rows is None:
            fetch = fetch or portfolio.session_fetch(address)
            if fetch is None:
                return _empty()
            rows = portfolio.get_account(fetch), portfolio.get_positions(fetch), portfolio.get_open_orders(fetch)
        account, positions, orders = rows
        free = _free(account)
        fee = portfolio.guarded(aster._withdraw_fee) if free >= CENT else Decimal(0)
        moving = portfolio.guarded(lambda: in_transit(address))
    except portfolio.Failure as e:
        if e.code == "NOT_DEPOSITED":
            return {**_empty(), "inTransitUsd": first_deposit(address)}
        return _unreadable(f"Aster could not be read for this wallet ({e.code}): {e}")
    if len(positions) > ROWS_MAX or len(orders) > ROWS_MAX:
        return _unreadable("too many positions or orders to list")
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": float(max(free - fee, Decimal(0))),
           "inTransitUsd": _usd(moving), "positions": [], "orders": []}
    for p in positions:
        title, value = _title(p)
        entry, mark = portfolio._num(p.get("entryPrice"), 0), portfolio._num(p.get("markPrice"), 0)
        out["positions"].append({"key": str(p["symbol"]), "title": title, "valueUsd": value, "closable": True,
                                 # Negative for a short, as the registry's close-out standard has it.
                                 "size": portfolio._num(p.get("positionAmt")),
                                 **({"entryPrice": entry} if entry else {}),
                                 **({"fairPrice": mark, "fairSource": "mark"} if mark else {})})
    out["orders"] = [{"key": r["orderId"], "title": r["what"], "reservedUsd": None}
                     for r in map(aster._order_row, orders)]
    # No more than Aster's own fee can never be withdrawn; it is shown, and never holds a delete up.
    if free >= CENT and free <= fee:
        out["held"] = [{"key": "dust", "title": DUST_TITLE, "valueUsd": _usd(free)}]
    return out


def _at_once(sign_now):
    """A signature the duty's wallet did not give by itself is a card for the owner; a teardown
    never waits for one (aster.py would wait 100 s, past the Butler's limit)."""
    def sign(*args, **kwargs):
        return sign_now(*args, **{**kwargs, "wait_s": 0})
    return sign


def _label(key):
    """A keyed run's order labels start with the label the platform sanctions the key by."""
    return "cp-" + hashlib.sha256(key.encode()).hexdigest()[:20]


def _close_key(address, key, stamp, name):
    """The client order id of this market's next close, or None when the key has used them all. Each
    close asks for what is held then, so one that filled in part is followed by another."""
    if key is None:
        return f"teardown-{stamp}-{name}"
    for n in range(1, ATTEMPTS_MAX + 1):
        label = f"{_label(key)}-{n}"
        if aster._order_by_client(address, name, label) is None:
            return label
    return None


class Sent:
    """What the runs under one key sent home. A withdrawal whose answer was lost is kept as unsure, and
    counted on the next run only if Aster no longer holds that money."""

    def __init__(self, address, key):
        self.path = None
        self.rows = []
        if key is not None:
            digest = hashlib.sha256(f"{address}:{key}".encode()).hexdigest()[:32]
            self.path = os.path.join(aster.HOME, f"copy-exit-{digest}.json")
            self.rows = (aster._read_json(self.path) or {}).get("rows") or []

    def save(self):
        if self.path:
            aster._write_private(self.path, {"rows": self.rows})

    def settle(self, free):
        if self.rows and self.rows[-1].get("unsure"):
            if free < aster.D(self.rows[-1]["amount"]):
                self.rows[-1]["unsure"] = False
            else:
                self.rows.pop()
            self.save()

    def total(self):
        return round(sum(float(r["receive"]) for r in self.rows if not r.get("unsure")), 6)


def _sent_in(address):
    """The deposits `ready` sent to Aster from this wallet."""
    return [r["sent"] for slot, r in (aster._read_json(aster.READY_FILE) or {}).items()
            if slot.startswith(address + ":") and isinstance(r, dict) and r.get("sent") and not r.get("refreshed")]


def _history(address):
    import copytrade
    try:
        return copytrade.stable_moves(aster.signed(address, "POST", "/fapi/v3/aster/deposit-withdraw-history"))
    except aster.Refused as e:
        if str(e) != aster.NOT_DEPOSITED:
            raise
        return []


def _arriving(address, stamp, rows=None):
    """Dollars `ready` sent to Aster that it has not credited yet: an account is not empty while its
    deposit is still on the way. A send Aster has not credited after half an hour is not waited for."""
    sent = _sent_in(address)
    if not any(stamp - float(r["at"]) < aster.READY_CREDIT_WAIT_S for r in sent):
        return Decimal(0)
    import copytrade
    credited = aster.D(str(copytrade.flows_of(_history(address) if rows is None else rows)["depositedUsd"]))
    owed = sum((aster.D(str(r["amount"])) for r in sent), Decimal(0)) - credited
    return owed if owed > CENT else Decimal(0)


def _leaving(address, stamp, rows):
    """Dollars Aster took out for this wallet and has not paid yet, less its fee. Aster's list says
    SUCCESS once the payment is on BNB Chain, and may not name a withdrawal for a few seconds."""
    import copytrade
    rows = {str(r.get("id")): r for r in rows if str(r.get("type") or "").upper().startswith("WITHDRAW")}
    owed, late = Decimal(0), None
    for r in aster._read_json(aster.WITHDRAWN_FILE) or []:
        if r["owner"] != address or stamp - float(r["at"]) > 86400:
            continue
        listed = rows.pop(next((i for i, h in rows.items() if i == r["id"] or (r["hash"] and h.get("txHash") == r["hash"])),
                               None), None)
        if listed and copytrade.move_state(listed) != "moving":
            continue
        owed += aster.D(r["receive"])
        if stamp - float(r["at"]) > LANDS_WITHIN_S:
            late = r
    if late:
        raise aster.Refused(f"a withdrawal of {late['amount']} USDT sent "
                            f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(float(late['at'])))} has not been paid yet")
    return owed + sum((aster.D(str(r["amount"])) for r in rows.values() if copytrade.move_state(r) == "moving"), Decimal(0))


def in_transit(address):
    """Dollars on their way into or out of Aster: what this butler sent, and what Aster's list says."""
    import copytrade
    stamp, rows = int(time.time()), _history(address)
    coming = sum((aster.D(str(r["amount"])) for r in rows
                  if str(r.get("type") or "").upper() == "DEPOSIT" and copytrade.move_state(r) == "moving"), Decimal(0))
    return max(coming, _arriving(address, stamp, rows)) + _leaving(address, stamp, rows)


def withdraw(address, everything, now=time.time, key=None):
    out = _withdraw(address, everything, now, key)
    if key is not None:
        out["empty"] = not out["pending"] and all(k["reason"] == "below_minimum" for k in out["kept"])
        out["withdrawalSent"] = Sent(address, key).total()
    return out


def _withdraw(address, everything, now, key):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stamp = int(started)
    # Teardown runs outside the duty's own session: the wallet still signs as the duty, by itself.
    aster.IN_DUTY = True
    aster._sign_now = _at_once(aster._sign_now)
    if portfolio.agent(address) is None:
        return out

    arriving = _arriving(address, stamp) if key is not None else Decimal(0)
    if arriving:
        out["pending"].append({"key": "arriving", "title": ARRIVING_TITLE, "valueUsd": _usd(arriving),
                               "approvalId": None})
    try:
        live = aster._open_orders(address)
    except aster.Refused as e:
        if str(e) == aster.NOT_DEPOSITED:
            return out
        raise
    for o in live:
        try:
            aster.cancel_orders(address, [{"symbol": o["market"], "orderId": o["orderId"]}])
        except aster.Refused as e:
            out["kept"].append({"key": o["orderId"], "title": f"order not cancelled ({e})"[:200], "valueUsd": 0,
                                "reason": "close_failed"})

    for p in aster._positions(address):
        name = str(p["symbol"])
        title, value = _title(p)
        if not everything:
            out["kept"].append({"key": name, "title": title, "valueUsd": value, "reason": "position_kept"})
            continue
        if now() - started > BUDGET:
            out["pending"].append({"key": name, "title": title, "valueUsd": value, "approvalId": None})
            continue
        label = _close_key(address, key, stamp, name)
        if label is None:
            out["kept"].append({"key": name, "title": f"{title}: {ATTEMPTS_MAX} closes were already sent under this key",
                                "valueUsd": value, "reason": "close_failed"})
            continue
        try:
            row = aster.close_position(address, name, slippage=str(aster.MAX_SLIPPAGE_PCT), key=label, place=True)
        except aster.Refused as e:
            delisted = "lists no USDT perpetual" in str(e)
            out["kept"].append({"key": name, "title": f"{title}: {e}"[:200], "valueUsd": value,
                                "reason": "not_closable" if delisted else "close_failed"})
            continue
        if row.get("stillOpen"):
            why = (f"nothing filled within {aster.MAX_SLIPPAGE_PCT}% of the price"
                   if row.get("outcome") == "nothing filled" else "only part of it filled")
            out["kept"].append({"key": name, "title": f"{title}: {why}", "valueUsd": value, "reason": "close_failed"})
        else:
            out["moved"].append({"key": name, "title": f"closed {title}", "valueUsd": value, "txHash": None})

    free = _free(aster.signed(address, "GET", "/fapi/v3/account"))
    sent = Sent(address, key)
    sent.settle(free)
    if free < CENT:
        return out
    fee = aster._withdraw_fee()
    if key is not None and everything and free > fee and (out["kept"] or out["pending"]):
        out["pending"].append({"key": "cash", "title": CASH_ONCE_TITLE, "valueUsd": float(free - fee),
                               "approvalId": None})
        return out
    if free <= fee:
        out["kept"].append({"key": "dust", "title": DUST_TITLE, "valueUsd": _usd(free), "reason": "below_minimum"})
        return out
    cash = {"key": "cash", "title": CASH_TITLE, "valueUsd": float(free - fee)}
    try:
        name = f"teardown-{stamp}" if key is None else f"{_label(key)}-{stamp}"
        prepared = aster.withdraw(address, aster._text(free), f"{name}-withdraw")
        sent.rows.append({"amount": prepared["amountUsdt"], "receive": prepared["receiveUsdt"], "at": stamp,
                          "unsure": True})
        sent.save()
        got = aster._hands_free(address, prepared)
        if got.get("done"):
            sent.rows[-1]["unsure"] = False
            sent.save()
    except aster.Refused as e:
        out["kept"].append({**cash, "title": f"{cash['title']}: {e}"[:200], "reason": "refused"})
        return out
    if not got.get("done"):
        # The duty's wallet did not give one of the two signatures by itself: nothing left Aster.
        out["kept"].append({**cash, "title": f"{cash['title']}: the wallet did not sign by itself", "reason": "refused"})
    elif got.get("hash"):
        out["moved"].append({**cash, "txHash": str(got["hash"])})
    else:
        out["pending"].append({**cash, "approvalId": None})
    return out


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise aster.Refused("the command is precheck or withdraw")
    cmd, address, mode, key, i = argv[0], None, None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg == "--idempotency-key" and cmd == "withdraw" and key is None and i + 1 < len(argv):
            key, i = argv[i + 1], i + 1
            if not KEY_RE.fullmatch(key):
                raise aster.Refused("--idempotency-key is 1 to 96 letters, digits, `:`, `_` or `-`")
        elif arg != "--json":
            raise aster.Refused(f"unknown argument {arg}")
        i += 1
    # The Butler asks about a duty's Solana wallet too; Aster has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all", key
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise aster.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise aster.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise aster.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, address.lower(), mode == "--all", key


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything, key = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": [],
                    **({"empty": True, "withdrawalSent": 0} if key else {})})
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything, key=key)
        if address and key and out.get("empty"):
            # The copy's next setup leaves the withdrawal coming home in the wallet alone.
            aster._write_private(os.path.join(aster.HOME, f"copy-exited-{address}.json"), {"at": time.time()})
    except Exception as e:
        if cmd != "precheck":
            # Not the contract's shape on purpose: the Butler then treats the venue as not emptied.
            sys.stderr.write(f"error: {e}\n")
            return 1
        out = _unreadable(f"{type(e).__name__}: {e}")
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
