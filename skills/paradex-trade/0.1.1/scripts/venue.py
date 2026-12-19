#!/usr/bin/env python3
"""Closing a duty wallet out of Paradex, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json

`precheck` says what the wallet's Paradex account still holds and changes nothing. `withdraw`
cancels every resting order and withdraws the free USDC to that same wallet on Base, never
anywhere else. It never sells an option at the market, with `--all` or without: a thin option
book can take most of what one is worth, and an option left alone settles to cash at its expiry,
which the next run withdraws. Each one is reported kept. It is safe to run again: each run starts
from what Paradex holds now.

Paradex shows an account only to its owner's sign-in (its node masks every account's state to
anyone else), so both read under the trading key paradex.py keeps in the vault for the wallet.
Cancels and the withdrawal are paradex.py's own commands, signed hands-free by the duty's wallet
(--auto-execute), and only as the one the Butler pinned.

An account opened before this skill (an old options duty's, under a key the server held) has no key
here, and a teardown's vault keeps no new one. `withdraw` then reads and cancels under the wallet's
own `Paradex Auth` sign-in, signed hands-free by its tearing-down duty, and withdraws as always (the
wallet signs the transaction's hash). It keeps what it read last, with no key in it, as this wallet's
reading (`readings/`). `precheck` signs nothing: for such an account it answers that reading while it
is under READING_SEC old, and otherwise one unread row, which is never empty, so the teardown runs
`withdraw`, which reads it.
"""
import json
import os
import re
import subprocess
import sys
import time

# A `__pycache__` beside the scripts would read as a changed install, which the Butler refuses to run.
sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import account  # noqa: E402
import portfolio  # noqa: E402
import rail  # noqa: E402

VENUE = "paradex-trade"
ROWS_MAX = 200
#: The Butler kills a venue command at 120 s; what is not done by then is done on the next run.
BUDGET = 90
#: Layerswap's fee out of Paradex is a few cents: a balance no larger is never worth moving.
DUST_USD = 0.05
CASH_TITLE = "USDC to this wallet on Base"
DUST_TITLE = "Paradex balance no larger than Layerswap's fee"
OPTION_KEPT = "settles to cash at expiry; a teardown never sells an option at the market"
REST_TITLE = "USDC left on Paradex: Layerswap takes at most %s USDC a withdrawal, so the next run withdraws it"
#: How long the teardown's last reading of an account this skill holds no key for stands in for a precheck.
READING_SEC = 30 * 60
UNREAD_TITLE = ("Paradex account opened before this skill, not read yet: the teardown signs in with this wallet "
                "to read and empty it")
SIGN_IN_TITLE = "Paradex account opened before this skill: the wallet's sign-in failed (%s)"


class NoKey(rail.Refused):
    """Paradex holds an account for the wallet, and this butler holds no trading key for it."""


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _title(p):
    return "%s %s %s" % ("Bought" if p["size"] > 0 else "Sold", account.js_str(abs(p["size"])), p["instrument"])


def _read(address, jwt=None):
    """The account view, None when Paradex has none for the wallet; raises when it cannot be read."""
    portfolio.read_only()
    body = account.read_paradex(address, jwt=jwt)
    if body.get("action") == "setup":
        raise NoKey("Paradex holds an account for this wallet, but this butler has no trading key for it")
    view = body.get("account") or {}
    return view if view.get("exists") else None


def _reading_path(address):
    return os.path.join(rail.STATE_DIR, "readings", "%s.json" % address.lower())


def load_reading(address, now=time.time):
    """The teardown's last reading of a keyless account, while under READING_SEC old: {at, view}."""
    try:
        with open(_reading_path(address)) as fh:
            kept = json.load(fh)
        if 0 <= now() - float(kept["at"]) < READING_SEC and isinstance(kept.get("view"), dict):
            return kept
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def save_reading(address, view, now=time.time):
    """Keeps `view` (None: no account) as the wallet's reading. Only figures: never a key or a sign-in."""
    kept = {"at": now(), "view": None if view is None else {
        k: view.get(k) for k in ("exists", "freeForNewPutsUsd", "positions", "openOrders")}}
    path = _reading_path(address)
    try:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(kept, fh)
        os.replace(tmp, path)
    except OSError:
        pass


def _unread():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [{"key": "account", "title": UNREAD_TITLE, "valueUsd": None, "closable": False}],
            "orders": []}


def precheck(address, now=time.time):
    """`freeUsd` is the USDC a withdrawal can take now. Paradex lists no deposit or withdrawal still
    on its way that the helper reads, so nothing is in transit."""
    try:
        view = _read(address)
    except NoKey:
        kept = load_reading(address, now)
        if kept is None:
            return _unread()
        view = kept["view"]
    except (rail.Refused, rail.Unreadable) as exc:
        return _unreadable("Paradex could not be read for this wallet: %s" % exc)
    if view is None:
        return _empty()
    positions, orders = view.get("positions") or [], view.get("openOrders") or []
    if len(positions) > ROWS_MAX or len(orders) > ROWS_MAX:
        return _unreadable("too many positions or orders to list")
    free = float(view.get("freeForNewPutsUsd") or 0)
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": free if free > DUST_USD else 0,
           "inTransitUsd": 0, "positions": [], "orders": []}
    for p in positions:
        out["positions"].append({"key": p["instrument"], "title": _title(p),
                                 "valueUsd": None if p["valueUsd"] is None else abs(p["valueUsd"]), "closable": False})
    for o in orders:
        held, calls = account.resting_reserve([o], account.paradex_parts)
        out["orders"].append({"key": o["orderId"], "title": "%s %s %s at $%s" % (
            o["side"], account.js_str(o["size"] - o["filledSize"]), o["instrument"],
            account.usd2(o["limitPricePerUnitUsd"])), "reservedUsd": round(held, 2) if held > 0 and not calls else None})
    if 0.01 <= free <= DUST_USD:
        out["held"] = [{"key": "dust", "title": DUST_TITLE, "valueUsd": round(free, 2)}]
    return out


def _helper(address, *argv, timeout=40):
    """One paradex.py command as the duty's wallet, signed hands-free; run again while it waits on its
    own signature (the first run files the card, the next carries it out). (JSON answer, error)."""
    cmd = [sys.executable, os.path.join(HERE, "paradex.py"), *argv, "--wallet", address, "--auto-execute"]
    for _ in range(3):
        try:
            done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, "paradex.py did not answer in %d s" % timeout
        if done.returncode != 0:
            return None, (done.stderr.strip().splitlines() or ["paradex.py exited %d" % done.returncode])[-1][:200]
        try:
            out = json.loads(done.stdout)
        except ValueError:
            return None, "paradex.py did not answer JSON"
        if not out.get("waiting_for"):
            return out, None
    return None, "the duty's wallet did not sign by itself"


def _settled(view, now):
    """Whether a kept reading shows nothing a withdraw could move now: no cash over dust, no resting
    order, and no option already past its expiry (its cash may have landed since)."""
    if view is None:
        return True
    return (float(view.get("freeForNewPutsUsd") or 0) <= DUST_USD and not view.get("openOrders")
            and all((p.get("expirySec") or 0) > now() for p in view.get("positions") or []))


def _kept_options(out, view, everything):
    for p in (view or {}).get("positions") or []:
        value = None if p["valueUsd"] is None else abs(p["valueUsd"])
        out["kept"].append({"key": p["instrument"], "title": ("%s: %s" % (_title(p), OPTION_KEPT))[:200],
                            "valueUsd": value, "reason": "not_closable" if everything else "position_kept"})


def withdraw(address, everything, now=time.time):
    try:
        view = _read(address)
    except NoKey:
        return keyless_withdraw(address, everything, now)
    return _withdraw(address, everything, view, _read, now)


def keyless_withdraw(address, everything, now=time.time):
    """`withdraw` for an account this skill holds no key for: under the wallet's own sign-in, signed
    hands-free by its tearing-down duty, and the last read kept as the wallet's reading."""
    mode = "all" if everything else "cash"
    kept = load_reading(address, now)
    if kept is not None and _settled(kept["view"], now):
        # Read within READING_SEC and nothing to move: no sign-in until it is stale or an option expires.
        out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
        _kept_options(out, kept["view"], everything)
        return out
    rail.AUTO_EXECUTE = rail.IN_DUTY = True
    rail.WALLET["override"] = address
    try:
        import paradex
        cred = paradex.trade_login(address)
    except (rail.Refused, rail.Unreadable) as exc:
        reason = "unreadable" if isinstance(exc, rail.Unreadable) else "refused"
        return {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": [
            {"key": "account", "title": (SIGN_IN_TITLE % exc)[:200], "valueUsd": None, "reason": reason}]}
    read = lambda a: _read(a, cred.get("owner_jwt"))
    view = read(address)
    try:
        return _withdraw(address, everything, view, read, now)
    finally:
        try:
            save_reading(address, read(address), now)
        except (rail.Refused, rail.Unreadable):
            pass


def _withdraw(address, everything, view, read, now):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stamp = int(started)
    if view is None:
        return out

    for o in view.get("openOrders") or []:
        if now() - started > BUDGET:
            out["pending"].append({"key": o["orderId"], "title": "order still resting", "valueUsd": 0, "approvalId": None})
            continue
        got, why = _helper(address, "cancel", "--order-id", o["orderId"],
                           "--idempotency-key", "teardown:%s:%d:cancel:%s" % (address[2:10].lower(), stamp,
                                                                              o["orderId"][:40]))
        if why:
            out["kept"].append({"key": o["orderId"], "title": ("order not cancelled (%s)" % why)[:200], "valueUsd": 0,
                                "reason": "close_failed"})

    _kept_options(out, view, everything)

    # Cancelled orders free what they held back: read again for what can come out now.
    view = read(address) or {}
    free = float(view.get("freeForNewPutsUsd") or 0)
    if free < 0.01:
        return out
    if free <= DUST_USD:
        out["kept"].append({"key": "dust", "title": DUST_TITLE, "valueUsd": round(free, 2), "reason": "below_minimum"})
        return out
    cash = {"key": "cash", "title": CASH_TITLE, "valueUsd": round(free - DUST_USD, 2)}
    if now() - started > BUDGET:
        out["pending"].append({**cash, "approvalId": None})
        return out
    got, why = _helper(address, "withdraw", "--all",
                       "--idempotency-key", "teardown:%s:%d:withdraw" % (address[2:10].lower(), stamp), timeout=100)
    if why:
        out["kept"].append({**cash, "title": ("%s: %s" % (CASH_TITLE, why))[:200], "reason": "refused"})
        return out
    # Layerswap pays out on Base about a minute later; the next precheck no longer counts it.
    left = _num(got.get("left_usdc"))
    if left > 0:
        cash["valueUsd"] = round(_num(got.get("withdrawn_usdc") or got.get("amount_usdc")) or cash["valueUsd"], 2)
    out["pending"].append({**cash, "approvalId": None})
    if left > 0:
        # Over Layerswap's maximum a withdrawal: the precheck still counts the rest, so the next run takes it.
        out["pending"].append({"key": "cash-rest", "title": REST_TITLE % got.get("max_usdc"),
                               "valueUsd": round(left, 2), "approvalId": None})
    return out


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise rail.Refused("the command is precheck or withdraw")
    cmd, address, mode, i = argv[0], None, None, 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--address" and i + 1 < len(argv):
            address, i = argv[i + 1], i + 1
        elif arg == "--walletid" and i + 1 < len(argv):
            i += 1
        elif arg in ("--all", "--cash") and cmd == "withdraw" and mode is None:
            mode = arg
        elif arg != "--json":
            raise rail.Refused("unknown argument %s" % arg)
        i += 1
    # The Butler asks about a duty's Solana wallet too; Paradex has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all"
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise rail.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise rail.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise rail.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, rail.checksummed(address), mode == "--all"


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []})
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything)
    except Exception as e:  # noqa: BLE001
        if cmd != "precheck":
            # Not the contract's shape on purpose: the Butler then treats the venue as not emptied.
            sys.stderr.write("error: %s\n" % e)
            return 1
        out = _unreadable("%s: %s" % (type(e).__name__, e))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
