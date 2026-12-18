#!/usr/bin/env python3
"""Closing a duty wallet out of Papertrade, for the Butler's teardown (`metadata.butler.venue`).

    venue.py precheck --walletid <id> --address 0x... --json
    venue.py withdraw --walletid <id> --address 0x... (--all|--cash) --json [--idempotency-key <key>]

`precheck` says what the wallet's Papertrade account still holds and what is moving into or out of it;
it signs nothing and moves nothing, and writes only its own record of money in transit. `withdraw`
with `--all` closes every position, then sends the free USDC to that same wallet's own Hyperliquid
account, never anywhere else; `--cash` only sends the free USDC. It is safe to run again: each run
starts from what Papertrade holds now.

Papertrade keeps accounts on-chain, so `precheck` reads them with no credential. Closing a position
signs with the session key papertrade.py keeps in the vault for the wallet; the withdrawal is signed
by the duty's wallet itself, hands-free, and only as the one the Butler pinned.
"""
import datetime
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
CASH_WAITS = "cash comes out once every position is closed"
DUST_TITLE = "Papertrade balance under its 10 USDC withdrawal minimum"
UNDER_MINIMUM_TITLE = "USDC at the deposit address under Papertrade's 10 USDC minimum, waiting for a top-up"
CLOSE_TOLERANCE = 0.10
CLOSE_ABS_USD = 1.0
TRANSIT_FILE = "transit.json"
DELIVERED_KEEP_S = 1800
OVERDUE_S = 2 * 3600
DEPOSIT_CHAIN = 1337
WITHDRAW_VENUE = "hyperliquid-spot"
MOVE_ID = re.compile(r"[^A-Za-z0-9:_.-]")
STEP_LABELS = {"cancel_orders": "Cancel open orders", "close_positions": "Close positions",
               "withdraw": "Withdraw USDC to this wallet's Hyperliquid account"}
HELD_REASONS = ("price_too_far", "no_counterparty", "position_kept")
KEYS_FILE = "withdraw-keys.json"
KEY_RE = re.compile(r"[A-Za-z0-9:_-]{1,96}")
CASH_SETTLES = "USDC waits until the withdrawal already on its way settles"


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


def _unused(address):
    try:
        return pt.never_used(address)
    except Exception:
        return False, None


def _two_sided(coin):
    try:
        status, text = pt._http(pt.HL_INFO, {"type": "l2Book", "coin": coin})
        levels = json.loads(text)["levels"] if status == 200 else None
        return bool(levels[0]) and bool(levels[1])
    except (pt.Refused, ValueError, KeyError, TypeError, IndexError):
        return False


def close_verdict(side, size, fair, close):
    """Whether closing the whole position is acceptable: what the expected fill costs against fair value
    is at most 10% of the position's fair value, or at most $1. Returns (closable, kept reason or None)."""
    if close is None:
        return False, "no_counterparty"
    if not fair or fair <= 0:
        return False, "price_too_far"
    over = max((fair - close) if side == "long" else (close - fair), 0.0) * size
    if over <= max(CLOSE_TOLERANCE * fair * size, CLOSE_ABS_USD):
        return True, None
    return False, "price_too_far"


def position_rows(held):
    books = {}
    rows = []
    for p in held["positions"]:
        coin = p["market"]
        if coin not in books:
            books[coin] = _two_sided(coin)
        entry = p.get("entryPrice") or None
        units = (p["positionUsd"] / entry) if entry else None
        size = None if units is None else (units if p["side"] == "long" else -units)
        fair = p.get("markPrice")
        close = fair if books[coin] else None
        closable, reason = close_verdict(p["side"], units, fair, close) if units else (False, "price_too_far")
        rows.append({"key": str(p["id"])[:120], "title": _title(p)[:200], "valueUsd": _worth(p), "size": size,
                     "fairPrice": fair, "fairSource": "mid" if fair else None, "closePrice": close,
                     "entryPrice": entry, "expiresAt": None, "closable": closable, "reason": reason, "raw": p})
    return rows


def _iso(secs):
    return datetime.datetime.fromtimestamp(int(secs), datetime.timezone.utc).isoformat(timespec="seconds")


def _move_id(*parts):
    return MOVE_ID.sub("-", ":".join(str(p) for p in parts))[:80]


def _tx(value):
    return value if isinstance(value, str) and 0 < len(value) <= 120 else None


def _book_path():
    return os.path.join(pt.HOME, TRANSIT_FILE)


def _first_withdrawals(withdrawals):
    alive = sorted((r for r in withdrawals if r["status"] != "failed"), key=lambda r: r["atMs"])
    return {pt._flow_id(alive[0])} if alive else set()


def transit(address, pending, rows, now):
    flows = [pt._flow_row(e) for e in rows]
    deposits = sorted((r for r in flows if r["kind"] == "deposit"), key=lambda r: r["atMs"])
    withdrawals = [r for r in flows if r["kind"] != "deposit"]
    out = {"moves": [], "held": [], "unreadable": None}

    def change(book):
        entry = book.get(address) if isinstance(book.get(address), dict) else {}
        records = [r for r in entry.get("in") or [] if isinstance(r, dict) and r.get("id")]
        sent = {k: v for k, v in (entry.get("out") or {}).items() if isinstance(v, dict)}
        used = {r["row"] for r in records if r.get("row")}
        for rec in sorted((r for r in records if not r.get("deliveredAt")), key=lambda r: r["startedAt"]):
            row = next((d for d in deposits if pt._flow_id(d) not in used
                        and d["atMs"] / 1000 >= rec["startedAt"] - pt.LEDGER_SKEW_S), None)
            if row:
                used.add(pt._flow_id(row))
                rec.update(row=pt._flow_id(row), usd=row["amountUsd"],
                           deliveredAt=max(int(row["atMs"] / 1000), int(rec["startedAt"])))
        records = [r for r in records if not r.get("deliveredAt") or now - r["deliveredAt"] < DELIVERED_KEEP_S]
        waiting = [r for r in records if not r.get("deliveredAt")]
        if pending >= pt.SWEEP_MIN:
            if waiting:
                waiting[-1]["usd"] = round(pending, 6)
            else:
                records.append({"id": _move_id("dep", address[2:10], int(now)), "usd": round(pending, 6),
                                "startedAt": int(now)})
        else:
            if pending >= 0.01:
                out["held"].append({"key": "deposit_below_minimum", "title": UNDER_MINIMUM_TITLE,
                                    "valueUsd": _cents(pending)})
            for rec in waiting:
                if now - rec["startedAt"] > OVERDUE_S:
                    out["unreadable"] = out["unreadable"] or (
                        f"a Papertrade deposit of {rec['usd']:g} USDC seen at its deposit address at "
                        f"{pt._utc_date(rec['startedAt'])} left it and has not been credited for over 2 hours")
        for rec in records:
            move = {"id": rec["id"], "dir": "in", "usd": round(float(rec["usd"]), 2), "startedAt": _iso(rec["startedAt"])}
            if rec.get("deliveredAt"):
                move["deliveredAt"] = _iso(rec["deliveredAt"])
            if rec.get("tradeId"):
                move["tradeId"] = str(rec["tradeId"])
            out["moves"].append(move)
        for d in deposits:
            at = int(d["atMs"] / 1000)
            if pt._flow_id(d) not in used and now - at < DELIVERED_KEEP_S:
                move = {"id": _move_id("dep", d.get("txHash") or pt._flow_id(d)), "dir": "in",
                        "usd": round(d["amountUsd"], 2), "startedAt": _iso(at), "deliveredAt": _iso(at)}
                if _tx(d.get("txHash")):
                    move["txHash"] = d["txHash"]
                out["moves"].append(move)
        first = _first_withdrawals(withdrawals)
        listed = {}
        for w in withdrawals:
            fid = pt._flow_id(w)
            started = int(w["atMs"] / 1000)
            if w["status"] == "failed":
                continue
            rec = sent.get(fid)
            if w["status"] == "settled":
                if rec is None and now - started >= DELIVERED_KEEP_S:
                    continue
                rec = rec or {"seen": int(now)}
                rec.setdefault("deliveredAt", max(int(now), started))
                if now - rec["deliveredAt"] >= DELIVERED_KEEP_S:
                    continue
            else:
                rec = rec or {"seen": int(now)}
                if now - started > OVERDUE_S:
                    out["unreadable"] = out["unreadable"] or (
                        f"a Papertrade withdrawal of {w['amountUsd']:g} USDC sent {w['at']} has had no final status "
                        "for over 2 hours")
            listed[fid] = rec
            received = w.get("receivedUsd")
            usd = received if received is not None else w["amountUsd"]
            fee = max(w["amountUsd"] - received, 0) if received is not None else 0
            move = {"id": _move_id("wd", w.get("txHash") or fid), "dir": "out", "usd": round(usd, 2),
                    "startedAt": _iso(started),
                    "maxFeeUsd": round(fee + (pt.ACTIVATION_FEE if fid in first else 0), 6),
                    "venue": WITHDRAW_VENUE}
            if rec.get("deliveredAt"):
                move["deliveredAt"] = _iso(rec["deliveredAt"])
            if _tx(w.get("txHash")):
                move["txHash"] = w["txHash"]
            out["moves"].append(move)
        if records or listed:
            book[address] = {"in": records, "out": listed, "at": now}
        else:
            book.pop(address, None)

    with pt._Locked():
        book = pt._read_json(_book_path())
        book = book if isinstance(book, dict) else {}
        change(book)
        pt._write_private(_book_path(), book)
    return out


def steps(out, moves, reasons):
    cash = out["freeUsd"]
    rows = []

    def add(key, state, **extra):
        rows.append({"key": key, "label": STEP_LABELS[key], "state": state, **extra})

    add("cancel_orders", "skipped", count=0)
    positions = out["positions"]
    if positions:
        extra = {"count": len(positions)}
        if any(not p["closable"] for p in positions):
            extra["reason"] = next((r for r in HELD_REASONS if r in reasons), "no_counterparty")
            extra["holdUntil"] = out["holdUntil"]
        add("close_positions", "current", **extra)
    else:
        add("close_positions", "skipped", count=0)
    leaving = [m for m in moves if m["dir"] == "out" and not m.get("deliveredAt")]
    arriving = sum(m["usd"] for m in moves if m["dir"] == "in" and not m.get("deliveredAt"))
    if leaving:
        add("withdraw", "current", usd=round(sum(m["usd"] for m in leaving) + cash, 2),
            since=min(m["startedAt"] for m in leaving))
    elif cash > 0 or arriving > 0:
        add("withdraw", "pending" if positions or arriving > 0 else "current", usd=round(cash + arriving, 2))
    elif any(h["key"] == "dust" for h in out["held"]):
        add("withdraw", "skipped", usd=0, reason="below_minimum")
    else:
        add("withdraw", "skipped", usd=0)
    return rows


def close_out(address, now=time.time):
    """The one reading both `portfolio` and `precheck` print. Raises pt.Refused when Papertrade cannot be
    read; None when the wallet never used it. Money moving in or out is read first, then the account.
    `freeUsd` is Papertrade's own cash, the activation fee included (a withdrawal's move carries it as
    `maxFeeUsd`); money still moving is in `moves` and `inTransitUsd`, counted once."""
    unused, rows = _unused(address)
    if unused:
        return None
    deposit = pt.deposit_state(address, fee=False)
    pending = deposit["pendingUsd"]
    rows = pt._cashflow_rows(address) if rows is None else rows
    moving = transit(address, pending, rows, now())
    if moving["unreadable"]:
        raise pt.Refused(moving["unreadable"])
    held = pt.holdings(address)
    fee = _fee(address) if held["availableMicro"] else 0
    if len(held["positions"]) > ROWS_MAX:
        raise pt.Refused("too many positions to list")
    available = held["availableMicro"] / pt.USDC
    shown = position_rows(held)
    kept = []
    if 0.01 <= available and available - fee < pt.MIN_WITHDRAW:
        kept.append({"key": "dust", "title": DUST_TITLE, "valueUsd": _cents(available),
                     "minWithdrawUsd": round(pt.MIN_WITHDRAW + fee, 2)})
    kept += moving["held"]
    kept += _paper_rows(address)
    moves = moving["moves"]
    out = {"freeUsd": available if available - fee >= pt.MIN_WITHDRAW else 0,
           "inTransitUsd": round(sum(m["usd"] for m in moves if not m.get("deliveredAt")), 2),
           "positions": [{k: v for k, v in r.items() if k not in ("reason", "raw")} for r in shown],
           "orders": [], "held": kept, "holdUntil": None, "moves": moves,
           "depositTo": [{"chainId": DEPOSIT_CHAIN, "address": deposit["depositAddress"]}],
           "_held": held, "_pending": pending, "_rows": rows}
    out["steps"] = steps(out, moves, {r["reason"] for r in shown if r["reason"]})
    return out


def public(view):
    return {k: v for k, v in view.items() if not k.startswith("_")}


def precheck(address):
    try:
        view = close_out(address)
    except pt.Refused as e:
        return _unreadable(f"Papertrade could not be read for this wallet: {e}")
    if view is None:
        return _empty()
    out = {"venue": VENUE, "readable": True, "reason": None, "freeUsd": view["freeUsd"],
           "inTransitUsd": view["inTransitUsd"], "orders": view["orders"],
           "positions": [{"key": p["key"], "title": p["title"], "valueUsd": p["valueUsd"],
                          "closable": p["closable"]} for p in view["positions"]],
           "steps": view["steps"], "moves": view["moves"], "depositTo": view["depositTo"]}
    if view["held"]:
        out["held"] = view["held"]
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


def _cash_waits(out, address):
    free = pt.holdings(address)["availableUsd"]
    if free >= 0.01:
        out["pending"].append({"key": "cash", "title": CASH_WAITS, "valueUsd": _cents(free), "approvalId": None})
    return out


def _keys_path():
    return os.path.join(pt.HOME, KEYS_FILE)


def _record(address, key, change=None):
    if not key:
        return None
    slot = f"{address}|{key}"
    got = []

    def put(book):
        rec = book.get(slot) if isinstance(book.get(slot), dict) else {"closes": [], "withdrawals": []}
        if change:
            change(rec)
        rec["at"] = time.time()
        book[slot] = rec
        got.append(json.loads(json.dumps(rec)))
    pt._keep(_keys_path(), put, time.time(), pt.STATE_KEEP_S)
    return got[0]


def _sent_usd(rec):
    return round(sum(float(w.get("usd") or 0) for w in (rec or {}).get("withdrawals", []) if w.get("sent")), 6)


def _reconcile(address, key):
    intents = pt._read_json(pt.INTENTS_FILE) or {}

    def mark(rec):
        for w in rec["withdrawals"]:
            kept = intents.get(w["key"])
            if not w.get("sent") and isinstance(kept, dict) and kept.get("owner") == address:
                w["sent"] = True
    return _record(address, key, mark)


def _closing_ids(rec, now):
    out = set()
    for c in (rec or {}).get("closes", []):
        if not c.get("refused") and now - float(c.get("at") or 0) < OVERDUE_S:
            out.update(str(i) for i in c.get("ids") or [])
    return out


def _withdrawal_waits(address, rec, now):
    tries = (rec or {}).get("withdrawals") or []
    if not tries:
        return None
    try:
        why = pt._withdrawal_open(address, None)
        if why:
            return why
        last = tries[-1]
        if last.get("sent") and now - float(last.get("at") or 0) < OVERDUE_S:
            rows = [pt._flow_row(e) for e in pt._cashflow_rows(address)]
            if not any(r["kind"] != "deposit" and r["atMs"] / 1000 >= float(last["at"]) - pt.LEDGER_SKEW_S
                       for r in rows):
                return "the withdrawal sent under this key is not listed by Papertrade yet"
    except (pt.Refused, KeyError, ValueError, TypeError) as e:
        return f"Papertrade's withdrawals could not be read ({e})"
    return None


def _arriving(address):
    try:
        return pt.deposit_state(address, fee=False)["pendingUsd"] >= pt.SWEEP_MIN
    except (pt.Refused, KeyError, ValueError, TypeError):
        return True


def _finish(out, address, key, sent_now):
    rec = _reconcile(address, key) if key else None
    pending = out["pending"]
    empty = (all(k["reason"] == "below_minimum" for k in out["kept"]) and all(p.get("_sent") for p in pending)
             and not _arriving(address))
    out["pending"] = [{k: v for k, v in p.items() if k != "_sent"} for p in pending]
    out["empty"] = empty
    out["withdrawalSent"] = _sent_usd(rec) if key else round(sent_now, 6)
    return out


def withdraw(address, everything, now=time.time, key=None):
    sent = [0.0]
    out = _withdraw(address, everything, now, key, sent)
    return _finish(out, address, key, sent[0])


def _withdraw(address, everything, now, key, sent):
    mode = "all" if everything else "cash"
    out = {"venue": VENUE, "mode": mode, "moved": [], "pending": [], "kept": []}
    started = now()
    stamp = int(started)
    pt.IN_DUTY = True
    rec = _reconcile(address, key) if key else None
    held = pt.holdings(address)
    if not held["availableMicro"] and not held["positions"]:
        return out

    closing = _closing_ids(rec, started) if key else set()
    open_ids = []
    for row in position_rows(held):
        p = row["raw"]
        if not everything:
            out["kept"].append({"key": p["id"], "title": _title(p), "valueUsd": _worth(p), "reason": "position_kept"})
        elif str(p["id"]) in closing:
            out["pending"].append({"key": p["id"], "title": f"closing {_title(p)} (in Papertrade's queue)",
                                   "valueUsd": _worth(p), "approvalId": None})
        elif not row["closable"]:
            out["kept"].append({"key": p["id"], "title": _title(p), "valueUsd": _worth(p), "reason": row["reason"]})
        else:
            open_ids.append(p)
    for batch in [open_ids[i:i + pt.CLOSE_MAX_IDS] for i in range(0, len(open_ids), pt.CLOSE_MAX_IDS)]:
        if now() - started > BUDGET:
            out["pending"] += [{"key": p["id"], "title": _title(p), "valueUsd": _worth(p), "approvalId": None}
                               for p in batch]
            continue
        args = {"positions": [{"id": p["id"], "market": p["market"], "side": p["side"]} for p in batch]}
        ids = [str(p["id"]) for p in batch]
        if key:
            tag = []

            def start(r, ids=ids, tag=tag):
                tag.append(f"{key}:close:{len(r['closes'])}")
                r["closes"].append({"key": tag[0], "ids": ids, "at": now()})
            _record(address, key, start)
            close_key = tag[0]
        else:
            close_key = f"teardown-{stamp}-close-{batch[0]['id']}"
        try:
            row = pt._close_now(address, args, close_key)
        except pt.Refused as e:
            if key and str(e).startswith("Papertrade refused it"):
                def refused(r, k=close_key):
                    for c in r["closes"]:
                        if c["key"] == k:
                            c["refused"] = True
                _record(address, key, refused)
            out["kept"] += [{"key": p["id"], "title": f"{_title(p)}: {e}"[:200], "valueUsd": _worth(p),
                             "reason": "close_failed"} for p in batch]
            continue
        if row.get("landed"):
            out["moved"] += [{"key": p["id"], "title": f"closed {_title(p)}", "valueUsd": _worth(p), "txHash": None}
                             for p in batch]
        else:
            out["pending"] += [{"key": p["id"], "title": f"closing {_title(p)} (in Papertrade's queue)",
                                "valueUsd": _worth(p), "approvalId": None} for p in batch]
    if everything and (out["pending"] or any(k["reason"] != "position_kept" for k in out["kept"])):
        return _cash_waits(out, address)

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
    if key:
        why = _withdrawal_waits(address, rec, started)
        if why:
            out["pending"].append({"key": "cash", "title": f"{CASH_SETTLES}: {why}"[:200],
                                   "valueUsd": _cents(held["availableUsd"]), "approvalId": None})
            return out
        tag = []

        def begin(r):
            tag.append(f"{key}:withdraw:{len(r['withdrawals'])}")
            r["withdrawals"].append({"key": tag[0], "usd": micro / pt.USDC, "at": now(), "sent": False})
        _record(address, key, begin)
        wd_key = tag[0]
    else:
        wd_key = f"teardown-{stamp}-withdraw"
    try:
        prepared = pt.prepare_wallet(address, "WithdrawToCore", {"amount": micro}, pt.withdraw_reading(fee),
                                     f"Withdraw {pt._usdc_text(micro)} USDC from Papertrade to this wallet's "
                                     "Hyperliquid account", wd_key)
        got = pt._hands_free(address, prepared)
    except pt.Refused as e:
        out["kept"].append({**cash, "title": f"{cash['title']}: {e}"[:200], "reason": "refused"})
        return out
    if not got.get("done"):
        out["kept"].append({**cash, "title": f"{cash['title']}: the wallet did not sign by itself", "reason": "refused"})
    else:
        sent[0] += micro / pt.USDC
        out["pending"].append({**cash, "approvalId": None, "_sent": True})
    return out


def _args(argv):
    if not argv or argv[0] not in ("precheck", "withdraw"):
        raise pt.Refused("the command is precheck or withdraw")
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
                raise pt.Refused("--idempotency-key is 1 to 96 letters, digits, `:`, `_` or `-`")
        elif arg != "--json":
            raise pt.Refused(f"unknown argument {arg}")
        i += 1
    # The Butler asks about a duty's Solana wallet too; Papertrade has no account for one.
    if address and re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{32,44}", address):
        return cmd, None, mode == "--all", key
    if not address or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        raise pt.Refused("--address is the wallet's 0x or Solana address")
    if cmd == "withdraw" and mode is None:
        raise pt.Refused("withdraw takes --all or --cash")
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS")
    if cmd == "withdraw" and (not pinned or pinned.lower() != address.lower()):
        raise pt.Refused("withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)")
    return cmd, address.lower(), mode == "--all", key


def main(argv):
    cmd = argv[0] if argv else ""
    try:
        cmd, address, everything, key = _args(argv)
        if address is None:
            out = (_empty() if cmd == "precheck" else
                   {"venue": VENUE, "mode": "all" if everything else "cash", "moved": [], "pending": [], "kept": [],
                    "empty": True, "withdrawalSent": 0})
        else:
            out = precheck(address) if cmd == "precheck" else withdraw(address, everything, key=key)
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
