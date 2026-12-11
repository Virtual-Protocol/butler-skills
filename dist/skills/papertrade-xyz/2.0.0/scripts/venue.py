#!/usr/bin/env python3
"""Closing a duty wallet out of Papertrade, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json

`precheck` says what the wallet's Papertrade account still holds and changes nothing. `withdraw`
with `--all` closes every position, then sends the free USDC to that same wallet's own Hyperliquid
account, never anywhere else; `--cash` only sends the free USDC. It is safe to run again: each run
starts from what Papertrade holds now.

Papertrade keeps accounts on-chain, so `precheck` reads them with no credential. Closing a position
signs with the session key papertrade.py keeps in the vault for the wallet; the withdrawal is signed
by the duty's wallet itself, hands-free, and only as the one the Butler pinned.
"""
import json
import os
import re
import sys
import time

# A `__pycache__` beside the scripts would read as a changed install, which the Butler refuses to run.
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import papertrade as pt  # noqa: E402

VENUE = "papertrade"
ROWS_MAX = 200
# The Butler kills a venue command at 120 s; what is not done by then is done on the next run.
BUDGET = 90
CASH_TITLE = "USDC to this wallet's Hyperliquid account"
DUST_TITLE = "Papertrade balance under its 10 USDC withdrawal minimum"
# A withdrawal in any other state may still be on its way, so it counts as in transit.
SETTLED = ("settled", "failed")


def _cents(x):
    return round(max(float(x or 0), 0.0), 2)


def _unreadable(reason):
    return {"venue": VENUE, "readable": False, "reason": str(reason)[:200], "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _empty():
    return {"venue": VENUE, "readable": True, "reason": None, "freeUsd": 0, "inTransitUsd": 0,
            "positions": [], "orders": []}


def _title(p):
    return f"{p['market']} {p['side']} #{p['id']} ({p['leverage']}x)"


def _worth(p):
    """What closing it would hand back: the margin and the profit or loss, never below zero."""
    return _cents(p["marginUsd"] + (p.get("pnlUsdBeforeFees") or 0))


def _fee(address):
    """Papertrade's one-time activation fee on a first withdrawal to a wallet with no HyperCore account."""
    funding = pt.api_get(f"/query/accounts/{address}/funding")
    withdrew = any(i.get("status") != "failed" for i in funding.get("items", []))
    return 0 if funding.get("coreAccount") or withdrew else pt.ACTIVATION_FEE


def _in_transit(address):
    pending = pt.deposit_state(address)["pendingUsd"]
    moving = sum(r["amountUsd"] for r in (pt._flow_row(e) for e in pt._cashflow_rows(address))
                 if r["kind"] != "deposit" and r["status"] not in SETTLED)
    return pending + moving


def precheck(address):
    """`freeUsd` is what would reach the wallet: the free balance less any activation fee."""
    try:
        held = pt.holdings(address)
        transit = _in_transit(address)
        fee = _fee(address) if held["availableMicro"] else 0
    except pt.Refused as e:
        return _unreadable(f"Papertrade could not be read for this wallet: {e}")
    if len(held["positions"]) > ROWS_MAX:
        return _unreadable("too many positions to list")
    free = max(held["availableMicro"] - fee * pt.USDC, 0) / pt.USDC
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": free if free >= pt.MIN_WITHDRAW else 0,
           "inTransitUsd": _cents(transit), "orders": [],
           "positions": [{"key": p["id"], "title": _title(p), "valueUsd": _worth(p), "closable": True}
                         for p in held["positions"]]}
    kept = []
    # Under Papertrade's withdrawal minimum it cannot come out; it is shown, and never holds a delete up.
    if 0.01 <= held["availableUsd"] and free < pt.MIN_WITHDRAW:
        kept.append({"key": "dust", "title": DUST_TITLE, "valueUsd": _cents(held["availableUsd"])})
    kept += _paper_rows(address)
    if kept:
        out["held"] = kept
    return out


def _paper_rows(address):
    """PAPER a farm minted to this wallet, staked PAPER and unclaimed rewards: the wallet keeps them,
    and teardown moves none of it, so they are listed for the owner and never block a delete."""
    try:
        p = pt.paper_state(address)
    except pt.Refused:
        return []
    rows = []
    if p["balance"]:
        rows.append({"key": "paper", "title": f"{pt._paper_text(p['balance'])} PAPER in this wallet on HyperEVM",
                     "valueUsd": None})
    if p["staked"]:
        rows.append({"key": "paper-staked", "title": f"{pt._paper_text(p['staked'])} PAPER staked on Papertrade",
                     "valueUsd": None})
    if pt._usd_down(p["pending"]) >= 0.01:
        rows.append({"key": "paper-rewards", "title": "PAPER staking rewards not yet claimed",
                     "valueUsd": _cents(pt._usd_down(p["pending"]))})
    return rows


def withdraw(address, everything, now=time.time):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stamp = int(started)
    # Teardown runs outside the duty's own session: the wallet still signs as the duty, by itself.
    pt.IN_DUTY = True
    held = pt.holdings(address)
    if not held["availableMicro"] and not held["positions"]:
        return out

    open_ids = []
    for p in held["positions"]:
        if not everything:
            out["kept"].append({"key": p["id"], "title": _title(p), "valueUsd": _worth(p), "reason": "position_kept"})
        else:
            open_ids.append(p)
    for batch in [open_ids[i:i + pt.CLOSE_MAX_IDS] for i in range(0, len(open_ids), pt.CLOSE_MAX_IDS)]:
        if now() - started > BUDGET:
            out["pending"] += [{"key": p["id"], "title": _title(p), "valueUsd": _worth(p), "approvalId": None}
                               for p in batch]
            continue
        args = {"positions": [{"id": p["id"], "market": p["market"], "side": p["side"]} for p in batch]}
        try:
            row = pt._close_now(address, args, f"teardown-{stamp}-close-{batch[0]['id']}")
        except pt.Refused as e:
            out["kept"] += [{"key": p["id"], "title": f"{_title(p)}: {e}"[:200], "valueUsd": _worth(p),
                             "reason": "close_failed"} for p in batch]
            continue
        if row.get("landed"):
            out["moved"] += [{"key": p["id"], "title": f"closed {_title(p)}", "valueUsd": _worth(p), "txHash": None}
                             for p in batch]
        else:
            out["pending"] += [{"key": p["id"], "title": f"closing {_title(p)} (in Papertrade's queue)",
                                "valueUsd": _worth(p), "approvalId": None} for p in batch]
    if out["pending"]:
        # A close still queued returns its margin later; the next run withdraws it.
        return out

    held = pt.holdings(address)
    fee = _fee(address)
    micro = held["availableMicro"] - fee * pt.USDC
    if held["availableMicro"] < pt.USDC // 100:
        return out
    if micro < pt.MIN_WITHDRAW * pt.USDC:
        out["kept"].append({"key": "dust", "title": DUST_TITLE, "valueUsd": _cents(held["availableUsd"]),
                            "reason": "below_minimum"})
        return out
    cash = {"key": "cash", "title": CASH_TITLE, "valueUsd": micro / pt.USDC}
    try:
        prepared = pt.prepare_wallet(address, "WithdrawToCore", {"amount": micro}, pt.withdraw_reading(fee),
                                     f"Withdraw {pt._usdc_text(micro)} USDC from Papertrade to this wallet's "
                                     "Hyperliquid account", f"teardown-{stamp}-withdraw")
        got = pt._hands_free(address, prepared)
    except pt.Refused as e:
        out["kept"].append({**cash, "title": f"{cash['title']}: {e}"[:200], "reason": "refused"})
        return out
    if not got.get("done"):
        # The duty's wallet did not sign by itself: nothing left Papertrade.
        out["kept"].append({**cash, "title": f"{cash['title']}: the wallet did not sign by itself", "reason": "refused"})
    else:
        # Papertrade has taken it; it settles into the wallet's Hyperliquid account within minutes.
        out["pending"].append({**cash, "approvalId": None})
    return out


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise pt.Refused("the command is precheck or withdraw")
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
            raise pt.Refused(f"unknown argument {arg}")
        i += 1
    # The Butler asks about a duty's Solana wallet too; Papertrade has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all"
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise pt.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise pt.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise pt.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, address.lower(), mode == "--all"


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": []})
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything)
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
