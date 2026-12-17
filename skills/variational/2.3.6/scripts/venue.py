import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

VENUE_ID = "variational"
SITE_HOST = "omni.variational.io"
EVM_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")
NUM_RE = re.compile(r"^\s*\$?(-?\d+(?:\.\d+)?)")
WAITING = ("queued", "running", "pending_approval")
EMPTY_USD = 0.01
MIN_CASH_USD = 1.0
TOTAL_S = 100
READ_WAIT_S = 70
STEP_WAIT_S = 20
BUCKET_S = 600
READ_FRESH_S = 600
STATE_TTL_S = 1200
FEE_MARGIN_USD = 0.5


def real_run(argv, env, timeout):
    try:
        done = subprocess.run(
            argv,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return False, ""
    return done.returncode == 0, done.stdout


class Venue:
    def __init__(self, run=real_run, env=None, now=time.time, home=None):
        self.run = run
        self.env = dict(os.environ if env is None else env)
        self.now = now
        self.home = home or self.env.get("HOME") or os.path.expanduser("~")
        self.started = now()

    def left(self):
        return TOTAL_S - (self.now() - self.started)

    def call(self, argv, wait_s=None, extra=None):
        env = dict(self.env)
        env["BUTLER_OUTPUT"] = "json"
        if wait_s is not None:
            env["BUTLER_SITE_WAIT_MS"] = str(int(wait_s * 1000))
        if extra:
            env.update(extra)
        timeout = max(5, min(self.left(), (wait_s or 20) + 25))
        ok, out = self.run(argv, env, timeout)
        try:
            body = json.loads(out.strip())
        except ValueError:
            return ok, None
        return ok, body if isinstance(body, (dict, list)) else None

    def read(self, path):
        ok, body = self.call(["bevo-read", "get", path])
        return body if ok else None

    def state_path(self, wallet_id):
        return os.path.join(self.home, ".venue-state", VENUE_ID, wallet_id + ".json")

    def raw_state(self, wallet_id):
        try:
            with open(self.state_path(wallet_id)) as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def load_state(self, wallet_id):
        data = self.raw_state(wallet_id)
        if isinstance(data.get("key"), str) and data["key"]:
            return data
        return None

    def load_fee(self, wallet_id):
        fee = num(self.raw_state(wallet_id).get("fee"))
        return None if fee is None or fee < 0 else fee

    def save_state(self, wallet_id, state):
        state = dict(state)
        fee = self.load_fee(wallet_id)
        if fee is not None and "fee" not in state:
            state["fee"] = fee
        self.write_state(wallet_id, state)

    def save_fee(self, wallet_id, fee):
        data = self.raw_state(wallet_id)
        if data.get("fee") != fee:
            data["fee"] = fee
            self.write_state(wallet_id, data)

    def clear_state(self, wallet_id):
        fee = self.load_fee(wallet_id)
        if fee is not None:
            self.write_state(wallet_id, {"fee": fee})
            return
        try:
            os.unlink(self.state_path(wallet_id))
        except OSError:
            pass

    def write_state(self, wallet_id, state):
        path = self.state_path(wallet_id)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        handle, temp = tempfile.mkstemp(dir=os.path.dirname(path), suffix=".tmp")
        try:
            with os.fdopen(handle, "w") as out:
                json.dump(state, out)
            os.replace(temp, path)
        except OSError:
            try:
                os.unlink(temp)
            except OSError:
                pass

    def site_status(self, key):
        ok, body = self.call(["acp", "site", "status", key, "--json"], wait_s=0.001)
        if not isinstance(body, dict):
            return None, None
        return body.get("status"), body


def num(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value and abs(value) != float("inf") else None
    if isinstance(value, str):
        match = NUM_RE.match(value.replace(",", ""))
        if match:
            return float(match.group(1))
    return None


def money(value):
    n = num(value)
    return None if n is None else round(max(0.0, n), 2)


def expired(venue, state):
    return venue.now() - (num(state.get("filedAt")) or 0) > STATE_TTL_S


def min_cash(fee):
    return max(MIN_CASH_USD, (1.0 if fee is None else fee) + FEE_MARGIN_USD)


def round_down_cents(value):
    return float(Decimal(repr(value)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))


def precheck_out(readable=True, reason=None, free=0.0, transit=0.0, positions=(), orders=(), held=()):
    return {
        "venue": VENUE_ID,
        "readable": readable,
        "reason": reason,
        "freeUsd": round(free, 2),
        "inTransitUsd": round(transit, 2),
        "positions": list(positions),
        "orders": list(orders),
        "held": list(held),
    }


def unreadable(reason):
    return precheck_out(readable=False, reason=str(reason)[:200])


def withdraw_out(mode, moved=(), pending=(), kept=()):
    return {
        "venue": VENUE_ID,
        "mode": mode,
        "moved": list(moved),
        "pending": list(pending),
        "kept": list(kept),
    }


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def find_row(venue, address):
    body = venue.read("/platform-balances")
    if not isinstance(body, dict) or not isinstance(body.get("platforms"), list):
        return False, None
    for row in body["platforms"]:
        if (
            isinstance(row, dict)
            and row.get("siteHost") == SITE_HOST
            and str(row.get("account", "")).lower() == address.lower()
        ):
            return True, row
    return True, None


def row_figures(row):
    value = num(row.get("usdValue")) or 0.0
    detail = row.get("detail")
    if not isinstance(detail, dict) or detail.get("kind") != "perp":
        return None, value
    return detail, value


def position_rows(detail):
    rows = []
    for p in detail.get("positions") or []:
        if not isinstance(p, dict) or not p.get("market"):
            continue
        margin = num(p.get("marginUsd"))
        pnl = num(p.get("pnlUsd"))
        value = None if margin is None or pnl is None else money(margin + pnl)
        rows.append(
            {
                "key": "pos:" + str(p["market"]),
                "title": ("%s %s" % (p["market"], p.get("side") or "")).strip(),
                "valueUsd": value,
                "closable": True,
            }
        )
    return rows


def order_rows(detail):
    rows = []
    for o in detail.get("orders") or []:
        if not isinstance(o, dict) or not o.get("orderId"):
            continue
        rows.append(
            {
                "key": "order:" + str(o["orderId"]),
                "title": "%s %s order" % (o.get("market") or "", o.get("type") or ""),
                "reservedUsd": money(o.get("marginUsd")),
            }
        )
    return rows


def free_cash(detail, value):
    positions = [p for p in detail.get("positions") or [] if isinstance(p, dict)]
    if not positions:
        return value
    equity = num(detail.get("equityUsd"))
    equity = value if equity is None else equity
    margin = sum(num(p.get("marginUsd")) or 0.0 for p in positions)
    pnl = sum(num(p.get("pnlUsd")) or 0.0 for p in positions)
    return max(0.0, equity - margin - pnl)


def teardown_stale(venue, row):
    duty_id = row.get("dutyId")
    if not duty_id:
        return False, False
    body = venue.read("/duties")
    duties = body.get("duties") if isinstance(body, dict) else body
    if not isinstance(duties, list):
        return None, False
    for duty in duties:
        if isinstance(duty, dict) and duty.get("id") == duty_id:
            if duty.get("disabledReason") != "tearing_down":
                return False, False
            changed = parse_time(duty.get("enabledChangedAt"))
            updated = parse_time(row.get("updatedAt"))
            if changed is None or updated is None or updated <= changed:
                return False, True
            return False, False
    return False, False


def settled_empty(row, state):
    if row is None:
        return False
    detail, value = row_figures(row)
    if detail is None or value >= EMPTY_USD:
        return False
    if detail.get("positions") or detail.get("orders"):
        return False
    updated = parse_time(row.get("updatedAt"))
    return updated is not None and updated > (num(state.get("filedAt")) or 0)


def precheck(venue, wallet_id, address):
    if not EVM_RE.match(address):
        return precheck_out()
    found, row = find_row(venue, address)
    if not found:
        return unreadable("the platform balances could not be read")
    positions, orders, held = [], [], []
    free = 0.0
    transit = 0.0
    if row is not None:
        detail, value = row_figures(row)
        if detail is None:
            if value >= EMPTY_USD:
                positions.append(
                    {"key": "account", "title": "Variational account", "valueUsd": money(value), "closable": True}
                )
            else:
                free = value
        else:
            if detail.get("orders") is None:
                return unreadable("the account's orders could not be read")
            positions = position_rows(detail)
            orders = order_rows(detail)
            free = free_cash(detail, value)
            if EMPTY_USD <= free < min_cash(venue.load_fee(wallet_id)):
                held.append(
                    {
                        "key": "cash",
                        "title": "Variational cash, below the withdrawal minimum",
                        "valueUsd": round(free, 2),
                    }
                )
                free = 0.0
        failed, stale = teardown_stale(venue, row)
        if failed is None:
            return unreadable("the duty list could not be read")
        if stale and not any(p["key"] == "account" for p in positions):
            positions.append(
                {
                    "key": "account",
                    "title": "Variational account (to be checked)",
                    "valueUsd": None,
                    "closable": True,
                }
            )
    state = venue.load_state(wallet_id)
    status = None
    if state:
        status, _ = venue.site_status(state["key"])
        if status is not None and status not in WAITING and expired(venue, state):
            venue.clear_state(wallet_id)
            state = None
    if state:
        step = str(state.get("step") or "")
        if status in WAITING:
            if step == "withdraw":
                transit += money(state.get("amountUsd")) or 0.0
            elif step != "read":
                orders.append(
                    {"key": "inflight:" + step, "title": "Variational %s in progress" % step, "reservedUsd": None}
                )
        elif step == "withdraw" and status != "done" and status not in ("not_done", "failed", "rejected", "not_found"):
            if not settled_empty(row, state):
                return unreadable("withdrawal unconfirmed")
    return precheck_out(free=free, transit=transit, positions=positions, orders=orders, held=held)


def fact_number(facts, label):
    if not isinstance(facts, dict):
        return None
    text = facts.get(label)
    if not isinstance(text, str) or text.strip().lower().startswith("unknown"):
        return None
    return num(text)


def bucket(venue):
    return int(venue.now() // BUCKET_S)


def step_key(venue, wallet_id, step, market=None):
    parts = ["var-td", wallet_id, step]
    if market:
        parts.append(market)
    parts.append(str(bucket(venue)))
    return ":".join(parts)


def file_step(venue, wallet_id, step, argv, key, market=None, amount=None):
    wait = min(STEP_WAIT_S, venue.left() - 3)
    if wait <= 0:
        return "pending", None
    state = {"step": step, "key": key, "filedAt": int(venue.now())}
    if market:
        state["market"] = market
    if amount is not None:
        state["amountUsd"] = amount
    venue.save_state(wallet_id, state)
    _, body = venue.call(argv + ["--idempotency-key", key, "--json"], wait_s=wait)
    status = body.get("status") if isinstance(body, dict) else None
    if status in WAITING:
        return "pending", body
    if status == "done":
        return "done", body
    if status == "unknown" or status is None:
        return "unknown", body
    return "failed", body


def closed_market(body):
    text = str((body or {}).get("summary") or "").lower()
    return "closed" in text or "close-only" in text or "not listed" in text


def read_account(venue, wallet_id, state):
    if state and state.get("step") == "read":
        age = venue.now() - (state.get("filedAt") or 0)
        status, body = venue.site_status(state["key"])
        if status in WAITING:
            return "pending", None
        if status == "done" and age < READ_FRESH_S:
            return "done", body
    wait = min(READ_WAIT_S, venue.left() - 25)
    if wait <= 0:
        return "pending", None
    _, body = venue.call(["acp", "site", "variational", "account", "--json"], wait_s=wait)
    if not isinstance(body, dict):
        return "unreadable", None
    status = body.get("status")
    if status in WAITING:
        key = body.get("idempotencyKey")
        if isinstance(key, str) and key:
            venue.save_state(wallet_id, {"step": "read", "key": key, "filedAt": int(venue.now())})
        return "pending", None
    if status == "done":
        return "done", body
    return "unreadable", None


def kept_row(key, title, value, reason):
    return {"key": key, "title": title, "valueUsd": value, "reason": reason}


def moved_row(key, title, value):
    return {"key": key, "title": title, "valueUsd": value, "txHash": None}


def pending_row(key, title, value):
    return {"key": key, "title": title, "valueUsd": value, "approvalId": None}


def withdraw(venue, wallet_id, address, mode):
    if not EVM_RE.match(address):
        return withdraw_out(mode)
    pinned_id = venue.env.get("BEVO_SIGNER_WALLET_ID")
    pinned_address = venue.env.get("BEVO_SIGNER_ADDRESS") or ""
    if pinned_id != wallet_id or pinned_address.lower() != address.lower():
        return withdraw_out(mode, kept=[kept_row("account", "Variational account", 0, "refused")])
    state = venue.load_state(wallet_id)
    if state and state.get("step") != "read" and expired(venue, state):
        state = None
    unconfirmed = None
    if state and state.get("step") != "read":
        status, _ = venue.site_status(state["key"])
        if status in WAITING:
            amount = money(state.get("amountUsd")) or 0
            return withdraw_out(
                mode, pending=[pending_row("inflight:" + str(state.get("step")), "Variational step in progress", amount)]
            )
        if state.get("step") == "withdraw" and status == "unknown":
            unconfirmed = money(state.get("amountUsd")) or 0
    outcome, account = read_account(venue, wallet_id, state)
    if outcome == "pending":
        return withdraw_out(mode, pending=[pending_row("account", "Variational account read", 0)])
    if outcome != "done":
        return withdraw_out(mode, kept=[kept_row("account", "Variational account", 0, "unreadable")])
    facts = account.get("facts")
    if isinstance(facts, dict) and str(facts.get("Account", "")).strip().lower() == "none yet":
        return withdraw_out(mode)
    withdrawable = fact_number(facts, "Withdrawable")
    fee = fact_number(facts, "Transfer fee")
    if fee is not None and fee >= 0:
        venue.save_fee(wallet_id, fee)
    found, row = find_row(venue, address)
    if not found:
        return withdraw_out(mode, kept=[kept_row("account", "Variational account", 0, "unreadable")])
    detail = None
    cash_value = 0.0
    if row is not None:
        detail, cash_value = row_figures(row)
    if unconfirmed is not None:
        flat = row is None or (
            cash_value < EMPTY_USD and not (detail and (detail.get("positions") or detail.get("orders")))
        )
        if withdrawable is None or withdrawable >= EMPTY_USD or not flat:
            return withdraw_out(mode, kept=[kept_row("cash", "Variational withdrawal", unconfirmed, "unreadable")])
        venue.clear_state(wallet_id)
        return withdraw_out(mode)
    positions = position_rows(detail) if detail else []
    orders = detail.get("orders") or [] if detail else []
    moved, pending, kept = [], [], []

    if mode == "cash":
        for p in positions:
            kept.append(kept_row(p["key"], p["title"], p["valueUsd"] or 0, "position_kept"))
        for o in order_rows(detail) if detail else []:
            kept.append(kept_row(o["key"], o["title"], o["reservedUsd"] or 0, "position_kept"))
    else:
        markets = []
        for o in orders:
            market = str(o.get("market") or "") if isinstance(o, dict) else ""
            if market and market not in markets:
                markets.append(market)
        for market in markets:
            if venue.left() < 8:
                return withdraw_out(mode, moved, pending, kept)
            result, _ = file_step(
                venue,
                wallet_id,
                "cancel",
                ["acp", "site", "variational", "cancel", "--market", market],
                step_key(venue, wallet_id, "cancel", market),
                market,
            )
            title = "%s orders" % market
            if result == "done":
                moved.append(moved_row("orders:" + market, title, 0))
            if result in ("done", "pending", "unknown"):
                if result != "done":
                    pending.append(pending_row("orders:" + market, title, 0))
                return withdraw_out(mode, moved, pending, kept)
            kept.append(kept_row("orders:" + market, title, 0, "close_failed"))
        for p in positions:
            if p["key"] == "account":
                continue
            if venue.left() < 8:
                return withdraw_out(mode, moved, pending, kept)
            market = p["key"][4:]
            result, body = file_step(
                venue,
                wallet_id,
                "close",
                ["acp", "site", "variational", "close", "--market", market],
                step_key(venue, wallet_id, "close", market),
                market,
            )
            if result == "done":
                moved.append(moved_row(p["key"], p["title"], p["valueUsd"] or 0))
                return withdraw_out(mode, moved, pending, kept)
            if result in ("pending", "unknown"):
                pending.append(pending_row(p["key"], p["title"], p["valueUsd"] or 0))
                return withdraw_out(mode, moved, pending, kept)
            reason = "not_closable" if closed_market(body) else "close_failed"
            kept.append(kept_row(p["key"], p["title"], p["valueUsd"] or 0, reason))

    if withdrawable is None or fee is None:
        if withdrawable is None or withdrawable >= MIN_CASH_USD:
            kept.append(kept_row("cash", "Variational cash", money(withdrawable) or 0, "unreadable"))
        return withdraw_out(mode, moved, pending, kept)
    if withdrawable < min_cash(fee):
        if withdrawable >= EMPTY_USD:
            kept.append(kept_row("cash", "Variational cash", money(withdrawable), "below_minimum"))
        return withdraw_out(mode, moved, pending, kept)
    amount = round_down_cents(withdrawable)
    result, _ = file_step(
        venue,
        wallet_id,
        "withdraw",
        ["acp", "site", "variational", "withdraw", "--amount", "%.2f" % amount, "--fee", repr(fee)],
        step_key(venue, wallet_id, "withdraw"),
        amount=amount,
    )
    if result == "done":
        moved.append(moved_row("cash", "Variational cash", amount))
    elif result == "failed":
        kept.append(kept_row("cash", "Variational cash", amount, "unreadable"))
    else:
        pending.append(pending_row("cash", "Variational withdrawal", amount))
    return withdraw_out(mode, moved, pending, kept)


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="venue.py", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("precheck", "withdraw"):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument("--walletid", "--wallet", dest="walletid", required=True)
        p.add_argument("--address", required=True)
        p.add_argument("--json", action="store_true")
        if name == "withdraw":
            group = p.add_mutually_exclusive_group(required=True)
            group.add_argument("--all", action="store_true")
            group.add_argument("--cash", action="store_true")
    args = parser.parse_args(argv)
    if not ID_RE.match(args.walletid):
        parser.error("--walletid must be letters, digits, - or _")
    return args


def main(argv=None, venue=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    venue = venue or Venue()
    mode = None if args.command == "precheck" else ("all" if args.all else "cash")
    try:
        if mode is None:
            result = precheck(venue, args.walletid, args.address)
        else:
            result = withdraw(venue, args.walletid, args.address, mode)
    except Exception:
        if mode is None:
            result = unreadable("its precheck failed")
        else:
            result = withdraw_out(mode, kept=[kept_row("account", "Variational account", 0, "unreadable")])
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
