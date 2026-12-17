"""Farm PAPER on Papertrade from the duty's own wallet: hold a long and a short of the same size, close
both once the price moves MOVE_PCT either way, and repeat until BUDGET_USD is spent.

Setup starts the moment the program does (the owner's funding card approved), not on the first tick:
the helper's `ready` moves the wallet's USDC to its Papertrade deposit address once, waits for the
credit, and has the wallet register Butler's session key. Each open and close carries its own key and
goes through the helper, which signs with the session key and sends it once.

The owner's stop arrives as STOP, a settings update that restarts this program with its state kept:
the farm closes its own legs (only it knows which they are), then ends.

With AUTO_STAKE, each counted cycle stakes the wallet's PAPER once it reaches Papertrade's minimum.

Settings: PAPERTRADE_SCRIPTS, MARKET, MARGIN_USD, LEVERAGE, MOVE_PCT, BUDGET_USD, DEPOSIT_USD, AUTO_STAKE, STOP.
"""

import json
import math
import os
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")

SCRIPTS = str(PARAMS.get("PAPERTRADE_SCRIPTS") or "").rstrip("/")
HELPER = SCRIPTS + "/papertrade.py"
MARKET = str(PARAMS.get("MARKET") or "").strip().upper()
STOP = PARAMS.get("STOP") is True
AUTO_STAKE = PARAMS.get("AUTO_STAKE") is True
WAIT = 120
SPIKE = 0.01
HELPER_TIMEOUT_S = 300
UNCLEAR_LIMIT = 10
UNCLEAR = "no clear answer from the Papertrade helper"


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def plain(value):
    """A figure as the helper takes it: 20, 0.5, never 20.0 or 5e-01."""
    if float(value) == int(float(value)):
        return str(int(float(value)))
    return ("%.6f" % float(value)).rstrip("0").rstrip(".")


MARGIN = num(PARAMS.get("MARGIN_USD"))
LEVERAGE = num(PARAMS.get("LEVERAGE"))
MOVE = (num(PARAMS.get("MOVE_PCT")) or 0) / 100
BUDGET = num(PARAMS.get("BUDGET_USD"))
DEPOSIT = num(PARAMS.get("DEPOSIT_USD"))


def key_for(kind):
    n = int(bevo.state.get("seq") or 0)
    bevo.state["seq"] = n + 1
    return "pf:%s:%s:%d" % (bevo.SERVICE_ID, kind, n)


def pt(*args):
    """One helper command -> (answer, None) on exit 0, else (None, why): the helper's own `error:`
    line, or UNCLEAR when nothing readable came back."""
    r = bevo.run(["python3", HELPER, *[str(a) for a in args]], timeout=HELPER_TIMEOUT_S)
    if r.exit_code == 0 and isinstance(r.raw, dict):
        bevo.state["unclear"] = 0
        return r.raw, None
    if r.exit_code == 1:
        for line in reversed((r.stderr or "").splitlines()):
            if line.startswith("error: "):
                return None, line[len("error: "):].strip()[:300]
    return None, UNCLEAR


def unclear(what, why):
    """No clear answer: wait for the next tick, and fail only once it keeps happening."""
    n = int(bevo.state.get("unclear") or 0) + 1
    bevo.state["unclear"] = n
    bevo.log("%s: %s (%d in a row)" % (what, why, n))
    if n >= UNCLEAR_LIMIT:
        bevo.fail("%s: %s, %d checks in a row" % (what, why, n))
    bevo.status("unclear")


def settings_problem():
    if not SCRIPTS or not os.path.isfile(HELPER):
        return "the Papertrade helper is not at %s" % (HELPER if SCRIPTS else "PAPERTRADE_SCRIPTS (empty)")
    if MARKET not in ("BTC", "ETH"):
        return "MARKET is BTC or ETH"
    if MARGIN is None or MARGIN < 10:
        return "MARGIN_USD is at least 10"
    if LEVERAGE is None or LEVERAGE < 1 or LEVERAGE != int(LEVERAGE):
        return "LEVERAGE is a whole number of at least 1"
    if not 0.0005 <= MOVE <= 0.1:
        return "MOVE_PCT is 0.05 to 10"
    if BUDGET is None or BUDGET <= 0:
        return "BUDGET_USD is above 0"
    return None


def set_up():
    """True once the session key is registered and the account holds a cycle's two legs (the helper's
    `ready`); the first run also moves the funding card's USDC into Papertrade. Run again while the
    key is due for renewal: `ready` registers it again, signed by this wallet itself."""
    args = ["ready", "--need", plain(2 * MARGIN), "--key", "pf:%s:setup:0" % bevo.SERVICE_ID,
            "--deposit", plain(DEPOSIT if DEPOSIT is not None else 2 * MARGIN + BUDGET)]
    got, why = pt(*args)
    if got is None:
        if why == UNCLEAR:
            unclear("Papertrade setup", why)
        else:
            bevo.fail("Papertrade setup: %s" % why)
        return False
    if got.get("walletScope") and not bevo.state.get("scope"):
        bevo.state["scope"] = got["walletScope"]
        if got["walletScope"] == "main":
            bevo.notify("main_wallet")
    status = got.get("status")
    if status == "ready":
        return True
    if status == "setup_card":
        bevo.state["finished"] = True
        bevo.done("needs_auto")
        return False
    if status in ("deposit_failed", "setup_failed", "short"):
        bevo.state["finished"] = True
        bevo.done("not_started", why=str(got.get("why") or status)[:160])
        return False
    if status in ("depositing", "crediting") and not bevo.state.get("deposit_told") and got.get("depositUsd"):
        bevo.state["deposit_told"] = True
        bevo.notify("deposited", amount=got["depositUsd"], quiet=True)
    if status == "waiting_funds":
        bevo.status("waiting_funds")
    elif status == "depositing":
        bevo.status("depositing")
    elif status == "deposit_card":
        bevo.status("deposit_card")
    elif status == "crediting":
        bevo.status("crediting")
    elif status == "registering":
        bevo.status("registering")
    else:
        bevo.status("starting")
    return False


def request(what, *args):
    """One open or close, signed and sent once by the helper. True when Papertrade accepted it."""
    got, why = pt(*args)
    if got is not None and got.get("needsApproval"):
        bevo.state["finished"] = True
        bevo.done("needs_auto")
        return False
    if got is None:
        bevo.log("%s: %s" % (what, why))
        if why and "openInterest" in why:
            bevo.state["oi_full"] = True
        if why and "noOpenPositions" in why:
            bevo.state["close_queued"] = True
        return False
    bevo.log("%s: accepted %s" % (what, got.get("intentId")))
    return bool(got.get("done"))


def close(ids, why):
    """Send a close. A refusal is retried next minute, never given up on: failing the run would pause
    the duty with its legs still open."""
    bevo.state.pop("close_queued", None)
    accepted = request("close %s (%s)" % (",".join(ids), why), "close", "--ids", ",".join(ids),
                       "--key", key_for("close"))
    # Papertrade answers noOpenPositions to a close of legs an earlier accepted close is still queued
    # for (live: it held one for 20 minutes). That close is still coming, so it is no refusal: wait for
    # it, without counting a try or telling the owner.
    if accepted or bevo.state.pop("close_queued", False):
        bevo.state["sent_at"] = time.time()
        bevo.state["close_tries"] = 0
        return True
    tries = int(bevo.state.get("close_tries") or 0) + 1
    bevo.state["close_tries"] = tries
    if tries == 5:
        bevo.notify("close_refused", ids=", ".join(ids))
    return False


def totals():
    return int(bevo.state.get("cycles") or 0), float(bevo.state.get("pnl") or 0.0), float(bevo.state.get("paper") or 0.0)


def finish(note):
    cycles, pnl, paper = totals()
    bevo.state["finished"] = True
    if note == "stopped_asked":
        bevo.done("stopped_asked", cycles=cycles, paper=round(paper), spent=round(max(0.0, -pnl), 2))
    elif note == "stopped_spike":
        bevo.done("stopped_spike", cycles=cycles, paper=round(paper), spent=round(max(0.0, -pnl), 2))
    elif note == "stopped_partial":
        bevo.done("stopped_partial", cycles=cycles, paper=round(paper), spent=round(max(0.0, -pnl), 2))
    elif note == "stopped_budget":
        bevo.done("stopped_budget", cycles=cycles, paper=round(paper), spent=round(max(0.0, -pnl), 2))
    else:
        bevo.done("stopped_funds", cycles=cycles, paper=round(paper), spent=round(max(0.0, -pnl), 2))


def report(ids):
    """Count a closed cycle once history has its legs; give up on the figures after 5 minutes."""
    hist, _ = pt("history", "--limit", "50")
    legs = [t for t in (hist or {}).get("trades", []) if t.get("positionId") in ids]
    if len(legs) < len(ids) and time.time() - bevo.state["closed_at"] < 300:
        return False
    pnl = sum(num(t.get("pnlUsd")) or 0 for t in legs)
    paper = sum(num(t.get("paperMinted")) or 0 for t in legs)
    cycles = int(bevo.state.get("cycles") or 0) + 1
    bevo.state.update(cycles=cycles, pnl=float(bevo.state.get("pnl") or 0.0) + pnl,
                      paper=float(bevo.state.get("paper") or 0.0) + paper)
    bevo.log("cycle %d: ids %s pnl %+.4f paper %.4f" % (cycles, ",".join(ids), pnl, paper))
    if len(legs) < len(ids):
        # History does not show the legs yet: the note says the cycle closed, with no figures.
        bevo.notify("cycle_closed", cycle=cycles, pnl=None, paper=None, quiet=True)
    elif any(t.get("outcome") == "liquidated" for t in legs):
        bevo.notify("cycle_wiped", cycle=cycles, pnl=round(pnl, 2), paper=round(paper), quiet=True)
    else:
        bevo.notify("cycle_closed", cycle=cycles, pnl=round(pnl, 2), paper=round(paper), quiet=True)
    return True


def maybe_stake():
    """AUTO_STAKE: stake all of the wallet's PAPER once it reaches Papertrade's minimum. A refusal waits
    for the next cycle; it never stops the farm."""
    if not AUTO_STAKE:
        return
    st, why = pt("staking")
    if st is None:
        bevo.log("staking: %s" % why)
        return
    held = num(st.get("paperBalance")) or 0
    if st.get("stakeNote") or held < max(num(st.get("minimumStakePaper")) or 0, 1e-6):
        return
    got, why = pt("stake", "--all", "--key", key_for("stake"))
    if got is not None and got.get("done"):
        bevo.notify("staked", amount=round(held), total=round((num(st.get("stakedPaper")) or 0) + held), quiet=True)
    else:
        bevo.log("stake: %s" % (why or "the wallet did not sign by itself; stake from chat"))


def stop_with(note, open_ids):
    """Close every farm leg still open, then finish once they are gone."""
    bevo.state["stop"] = note
    bevo.state.pop("opening", None)
    bevo.state.pop("legs", None)
    if open_ids:
        close(open_ids, "stop")
        bevo.state["closing"] = open_ids


def step():
    if bevo.state.get("finished"):
        return
    problem = settings_problem()
    if problem:
        bevo.state["finished"] = True
        bevo.done("bad_settings", why=problem)
        return
    if not bevo.state.get("set_up"):
        if not set_up():
            return
        bevo.state["set_up"] = True
    acct, why = pt("account")
    if acct is None:
        unclear("Papertrade account", why)
        return
    key = (acct.get("sessionKey") or {}).get("action")
    if key == "renew":
        set_up()  # registers the same key again; it still signs meanwhile
    elif key != "ready":
        # Not usable: nothing opens or closes until `ready` has the key registered again.
        if not set_up():
            if not bevo.state.get("told_key") and not bevo.state.get("finished"):
                bevo.notify("key_hold")
                bevo.state["told_key"] = True
            return
    bevo.state["told_key"] = False
    farm(acct)


def farm(acct):
    positions = acct.get("positions") or []
    open_by_id = {p["id"]: p for p in positions}
    waited = time.time() - float(bevo.state.get("sent_at") or 0)
    cycles, pnl, paper = totals()
    mine = [i for i in bevo.state.get("legs", []) + bevo.state.get("closing", []) if i in open_by_id]
    if "opening" in bevo.state:
        mine += [p["id"] for p in positions if p["id"] not in set(bevo.state["opening"])
                 and p["market"] == MARKET and p["leverage"] == LEVERAGE]

    if STOP and not bevo.state.get("stop"):
        if "opening" in bevo.state and len(mine) < 2 and waited < WAIT:
            bevo.status("stopping")
            return  # the cycle's legs are still landing; close them once they show
        if "closing" in bevo.state:
            bevo.state["stop"] = "stopped_asked"
        else:
            stop_with("stopped_asked", mine)
            bevo.status("stopping")
            return

    # A price spike stops the farm even mid-cycle: it closes every farm leg first.
    if not bevo.state.get("stop"):
        marks = [open_by_id[i]["markPrice"] for i in mine if open_by_id[i].get("markPrice")]
        last = bevo.state.get("last_mark")
        bevo.state["last_mark"] = marks[0] if marks else None
        if marks and last and abs(marks[0] - last) / last >= SPIKE:
            stop_with("stopped_spike", mine)
            return

    # A cycle is closing: count it once its legs are gone.
    if "closing" in bevo.state:
        ids = bevo.state["closing"]
        still = [i for i in ids if i in open_by_id]
        if still:
            if waited >= WAIT:
                close(still, "still open")
            if bevo.state.get("stop"):
                bevo.status("stopping")
            return
        if "closed_at" not in bevo.state:
            bevo.state["closed_at"] = time.time()
        if report(ids):
            bevo.state.pop("closing")
            bevo.state.pop("closed_at")
            maybe_stake()
        return

    if bevo.state.get("stop"):
        finish(bevo.state["stop"])
        return

    # A cycle just opened: find its legs among the new positions.
    if "opening" in bevo.state:
        before = set(bevo.state["opening"])
        new = [p["id"] for p in positions
               if p["id"] not in before and p["market"] == MARKET and p["leverage"] == LEVERAGE]
        if len(new) >= 2:
            bevo.state.pop("opening")
            bevo.state["legs"] = new[:2]
            bevo.state["one_sided"] = 0
            bevo.log("cycle %d open: %s" % (cycles + 1, ", ".join(new)))
        elif waited >= WAIT:
            bevo.state.pop("opening")
            # Papertrade's open-interest cap filling between the room check and the open is not a
            # fault: close what opened and wait for room, without counting it.
            one_sided = int(bevo.state.get("one_sided") or 0) + (0 if bevo.state.pop("oi_full", False) else 1)
            bevo.state["one_sided"] = one_sided
            bevo.log("only %d of 2 legs opened (%d in a row)" % (len(new), one_sided))
            if one_sided >= 3:
                stop_with("stopped_partial", new)
            elif new:
                close(new, "part of a cycle")
                bevo.state["closing"] = new
        return

    # A cycle is open: close every leg at the move, or the rest if one was wiped out.
    if "legs" in bevo.state:
        ids = bevo.state["legs"]
        legs = [open_by_id[i] for i in ids if i in open_by_id]
        entry = sum(p["entryPrice"] for p in legs) / len(legs) if legs else 0
        mark = next((p["markPrice"] for p in legs if p.get("markPrice")), None)
        moved = abs(mark - entry) / entry if mark and entry else 0
        bevo.status("open", moved=round(moved * 100, 2), paper=round(paper), spent=round(max(0.0, -pnl), 2))
        if len(legs) == len(ids) and moved < MOVE:
            return
        if legs and not close([p["id"] for p in legs], "move" if len(legs) == len(ids) else "a leg was wiped out"):
            return
        bevo.state.pop("legs")
        bevo.state["closing"] = ids
        return

    # Nothing open: stop once the budget is spent, or open the next cycle.
    if -pnl >= BUDGET:
        finish("stopped_budget")
        return
    if (num(acct.get("availableUsd")) or 0) < 2 * MARGIN:
        finish("stopped_funds")
        return
    if waited < WAIT:
        return
    # Papertrade caps open interest per side. Open only when both legs fit, and the tighter side
    # first, so a refusal leaves nothing open.
    mk, _ = pt("markets")
    market = next((m for m in (mk or {}).get("markets", []) if m.get("symbol") == MARKET), None)
    if market is None:
        return
    # Unknown room (no price) tries the open; Papertrade refuses it if the cap is full.
    room = {side: market.get(side + "RoomUsd") for side in ("long", "short")}
    room = {side: float("inf") if usd is None else usd for side, usd in room.items()}
    full = [side + "s" for side in room if room[side] < MARGIN * LEVERAGE]
    if full:
        if not bevo.state.get("told_full"):
            bevo.notify("full", side=" and ".join(full))
            bevo.state["told_full"] = True
        bevo.status("waiting", side=" and ".join(full))
        return
    bevo.state["told_full"] = False
    bevo.state.pop("oi_full", None)
    bevo.state["opening"] = list(open_by_id)
    bevo.state["sent_at"] = time.time()
    # Both legs on one card, sent back to back so they take the same price; the tighter side first,
    # so a refusal of that one leaves nothing open.
    first = min(room, key=room.get)
    got, why = pt("open-pair", "--market", MARKET, "--margin", plain(MARGIN), "--leverage", str(int(LEVERAGE)),
                  "--first", first, "--key", key_for("open"))
    if got is not None and got.get("needsApproval"):
        bevo.state["finished"] = True
        bevo.done("needs_auto")
        return
    if got is None:
        bevo.log("open pair: %s" % why)
        if why and "openInterest" in why:
            bevo.state["oi_full"] = True
    else:
        refused = got.get("refused") or {}
        bevo.log("open pair: accepted %s%s" % (", ".join(got.get("intentIds") or []),
                                                "; %s refused: %s" % (refused["side"], refused["why"]) if refused else ""))
        if "openInterest" in str(refused.get("why") or ""):
            bevo.state["oi_full"] = True
    bevo.status("opening", cycle=cycles + 1, paper=round(paper))


# Set up at once: the first tick can be a minute after the owner approved the funding card.
step()

for tick in bevo.ticks():
    step()
