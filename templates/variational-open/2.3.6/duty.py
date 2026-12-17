import json
import math
import os
import re
import time

import bevo

PARAMS = json.loads(os.environ.get("PARAMS") or "{}")

SITE = "variational"
SIZE_SHARE = 0.9
UNCLEAR_LIMIT = 6
SETUP_TRIES = 3
REFUSED_OPENS_LIMIT = 3
UNCLEAR_OPENS_LIMIT = 2
SAME_KEY_REFUSALS = 3
CHAIN_STEPS = 3
WAIT_LONG_S = 3600
FEE_RETRY_S = 1800
BRIDGE_WAIT_S = 3600
DEPOSIT_WAIT_S = 3600
DEPOSIT_RECHECK_S = 900
UNCLEAR_WAIT_S = 300
MIN_USDC = 1.0
BASE = 8453
ARBITRUM = 42161

WAIT_CODES = frozenset({"VARIATIONAL_DUTY_BROWSER_RESERVE", "SITE_BROWSER_BUDGET"})
RETRY_CODES = frozenset({
    "SITE_RUN_IN_PROGRESS", "SITE_WITHDRAWAL_LANDING", "SITE_BROWSER_UNAVAILABLE",
    "VARIATIONAL_DUTY_NOT_RUNNING",
})
SETTLED = frozenset({"done", "not_done", "failed", "rejected", "unknown"})
WAITING = frozenset({"pending_approval", "queued", "running"})
RESEND = frozenset({"not_found", "unknown_outcome"})

MARKET_RE = re.compile(r"^[A-Za-z0-9]{1,40}$")
FEE_RE = re.compile(r"^(\d+(?:\.\d+)?) USDC per deposit or withdrawal$")
BALANCE_RE = re.compile(r"^(-?\d+(?:\.\d+)?) USDC$")
POSITION_RE = re.compile(r"^(long|short) -?(\d+(?:\.\d+)?)(?:,|$)")
ENTRY_RE = re.compile(r"entry \$([\d,]+(?:\.\d+)?)")
SMALLEST_RE = re.compile(r"smallest (long|short) (\d+(?:\.\d+)?) \S+ \(about \$(\d+(?:\.\d+)?)\)")
MINIMUM_RE = re.compile(r"below \S+ minimum")


def num(value):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def cents_down(value):
    return math.floor(round(value * 100, 6)) / 100


def plain(value):
    value = float(value)
    if value == int(value):
        return str(int(value))
    text = repr(value)
    if "e" in text or "E" in text:
        text = ("%.8f" % value).rstrip("0").rstrip(".")
    return text


MARKET = str(PARAMS.get("MARKET") or "").strip().upper()
SIDE = str(PARAMS.get("SIDE") or "").strip().lower()
LEVERAGE = num(PARAMS.get("LEVERAGE") if PARAMS.get("LEVERAGE") is not None else 1)
SIZE_USD = num(PARAMS.get("SIZE_USD"))


def settings_problem():
    if not MARKET_RE.match(MARKET):
        return "MARKET is a Variational symbol such as ETH, letters and digits only"
    if SIDE not in ("long", "short"):
        return "SIDE is long or short"
    if LEVERAGE is None or LEVERAGE != int(LEVERAGE) or not 1 <= LEVERAGE <= 5:
        return "LEVERAGE is a whole number from 1 to 5"
    if PARAMS.get("SIZE_USD") is not None and (SIZE_USD is None or SIZE_USD < 1):
        return "SIZE_USD is at least 1"
    return None


def put(**values):
    bevo.state.update(values)


def get(name, default=None):
    value = bevo.state.get(name)
    return default if value is None else value


def count(name):
    return int(get(name, 0))


def new_key(kind):
    n = count(kind + "_n")
    return n, bevo.key("vo", bevo.SERVICE_ID, kind, n)


def fact_number(facts, label, pattern):
    match = pattern.match(str(facts.get(label) or "").strip())
    return num(match.group(1)) if match else None


def fact_for(facts, prefix):
    want = (prefix + " " + MARKET).lower()
    for label, text in facts.items():
        if str(label).strip().lower() == want:
            return str(text)
    return None


def market_state(facts):
    text = fact_for(facts, "Market")
    if text is None:
        return "unclear", None
    if text.startswith("open for trading"):
        smallest = {side: num(usd) for side, _, usd in SMALLEST_RE.findall(text)}
        if smallest.get(SIDE) is None:
            return "unclear", None
        return "open", smallest[SIDE]
    if text.startswith("close-only") or text.startswith("closed for trading"):
        return "closed", None
    if text.startswith("not a market"):
        return "not_listed", None
    return "unclear", None


def held(facts):
    text = fact_for(facts, "Position")
    if text is None:
        if str(facts.get("Positions") or "").strip() == "none":
            return {}
        if any(str(label).startswith("Position ") for label in facts):
            return {}
        return None
    match = POSITION_RE.match(text.strip())
    if not match:
        return None
    entry = ENTRY_RE.search(text)
    return {"side": match.group(1), "size": num(match.group(2)),
            "price": num(entry.group(1).replace(",", "")) if entry else None}


def own_wallet():
    try:
        got = bevo.read("/wallets", {"fresh": "1"})
    except bevo.BevoError as error:
        bevo.log("wallets read failed: %s" % error)
        return None
    for wallet in (got or {}).get("wallets") or []:
        if wallet.get("boundDutyId") == bevo.SERVICE_ID and wallet.get("status") != "archived" \
                and wallet.get("chainType") in (None, "ethereum"):
            return wallet
    return {}


def usdc_on(wallet, chain_id):
    rows = wallet.get("balances")
    if rows is None:
        return None
    total = 0.0
    for row in rows:
        if str(row.get("symbol") or "").upper() == "USDC" and row.get("chainId") == chain_id:
            amount = num(row.get("amount"))
            if amount is None:
                return None
            total += amount
    return total


def unclear(what):
    n = count("unclear") + 1
    put(unclear=n)
    bevo.log("%s (%d in a row)" % (what, n))
    if n >= UNCLEAR_LIMIT:
        bevo.fail("Variational gave no clear answer %d times in a row: %s" % (n, what))
        return
    at = time.time() + UNCLEAR_WAIT_S
    put(wait_until=at)
    bevo.status("unclear", next_at=at)


def market_closed():
    at = time.time() + WAIT_LONG_S
    put(wait_until=at)
    bevo.status("market_closed", market=MARKET, next_at=at)


def browser_limit():
    at = time.time() + WAIT_LONG_S
    put(wait_until=at)
    bevo.status("browser_limit", next_at=at)


def setup_failed(why):
    bevo.done("setup_failed", why=why[:120])


def opened(size, price):
    put(finished=True)
    bevo.done("opened", side=SIDE, market=MARKET, size=size, price=price, leverage=int(LEVERAGE))


def phase_status(phase):
    if phase in ("check", "bridge"):
        bevo.status("checking")
    elif phase == "signup":
        bevo.status("signing_up")
    elif phase in ("deposit", "size", "verify_deposit"):
        bevo.status("depositing")
    elif phase in ("open", "verify_open"):
        bevo.status("opening", side=SIDE, market=MARKET)
    else:
        bevo.status("unclear")


SENT = {"n": 0}


def site_call(kind, action, args):
    n, key = new_key(kind)
    pending = {"kind": kind, "action": action, "args": args, "key": key, "refused": 0,
               "phase": get("phase", "check")}
    bevo.state.update({kind + "_n": n + 1, "pending": pending})
    send(pending)


def send(pending):
    SENT["n"] += 1
    put(pending={**pending, "resend": False})
    try:
        answer = bevo.site(SITE, pending["action"], pending["args"], idempotency_key=pending["key"])
    except bevo.BevoError as error:
        refused(pending, getattr(error, "code", None), str(error))
        return
    except ValueError as error:
        put(pending=None)
        bevo.done("bad_settings", why=str(error)[:120])
        return
    take(pending, answer)


def check_pending():
    pending = get("pending")
    if pending.get("resend"):
        send(pending)
        return False
    try:
        answer = bevo.site_status(pending["key"])
    except bevo.BevoError as error:
        unclear("status of %s: %s" % (pending["key"], error))
        return False
    take(pending, answer)
    return str((answer or {}).get("status") or "") == "done" and not get("pending")


def take(pending, answer):
    status = str((answer or {}).get("status") or "")
    if status in WAITING:
        phase_status(pending["phase"])
        return
    if status in RESEND:
        put(pending={**pending, "resend": True})
        phase_status(pending["phase"])
        return
    if status not in SETTLED:
        unclear("%s %s answered %r" % (pending["action"], pending["key"], status))
        return
    put(pending=None)
    if status == "done":
        put(unclear=0)
    TAKERS[pending["kind"]](pending, answer)


def refused(pending, code, why):
    bevo.log("%s %s refused: %s" % (pending["action"], pending["key"], why))
    if code in WAIT_CODES:
        put(pending={**pending, "resend": True})
        browser_limit()
    elif code in RETRY_CODES:
        put(pending={**pending, "resend": True})
        phase_status(pending["phase"])
    elif code == "VARIATIONAL_DUTY_NOT_AUTO":
        put(pending=None)
        bevo.done("needs_auto")
    elif code == "SITE_DUTY_NOT_ALLOWED":
        put(pending=None)
        bevo.done("needs_own_wallet")
    elif code == "SITE_BAD_ARGS":
        put(pending=None)
        bevo.done("bad_settings", why=why[:120])
    else:
        n = int(pending.get("refused") or 0) + 1
        if n >= SAME_KEY_REFUSALS:
            put(pending=None)
            refused_for_good(pending["kind"], why)
        else:
            put(pending={**pending, "refused": n, "resend": True})
        unclear("Variational refused %s: %s" % (pending["action"], why[:200]))


def refused_for_good(kind, why):
    if kind == "signup":
        put(signup_misses=count("signup_misses") + 1, phase="check")
    elif kind == "deposit":
        deposit_missed(why)
    elif kind == "open":
        open_refused(why)


def soft_failure(answer):
    code = answer.get("code")
    if code in WAIT_CODES:
        browser_limit()
        return True
    return code in RETRY_CODES


def check_step():
    site_call("read", "account", {"market": MARKET})
    return False


def take_read(pending, answer):
    status = answer.get("status")
    if status != "done":
        if status in ("failed", "rejected") and soft_failure(answer):
            return
        unclear("account read %s: %s" % (pending["key"], answer.get("summary") or status))
        return
    facts = answer.get("facts") if isinstance(answer.get("facts"), dict) else {}
    none_yet = str(facts.get("Account") or "").strip() == "none yet"
    phase = pending["phase"]
    if phase == "check":
        check_read(facts, none_yet)
        return
    if none_yet:
        unclear("the account read says the wallet has no Variational account")
        return
    if phase == "verify_open":
        verify_open(facts)
    elif phase == "verify_deposit":
        verify_deposit(facts)
    else:
        size_from(facts)


def check_read(facts, none_yet):
    if none_yet:
        misses = count("signup_misses") + (1 if get("after_signup") else 0)
        put(signup_misses=misses, after_signup=False)
        if misses >= SETUP_TRIES:
            setup_failed("Variational did not set up the wallet after %d tries" % SETUP_TRIES)
            return
        put(phase="signup")
        bevo.status("signing_up")
        return
    put(account=True, after_signup=False)
    state, smallest = market_state(facts)
    if state == "not_listed":
        bevo.done("bad_market", market=MARKET)
        return
    if state == "closed":
        market_closed()
        return
    if state == "unclear":
        unclear("the %s market line could not be read" % MARKET)
        return
    match = FEE_RE.match(str(facts.get("Transfer fee") or "").strip())
    if not match:
        misses = count("fee_misses") + 1
        put(fee_misses=misses)
        if misses >= SETUP_TRIES:
            setup_failed("Variational's transfer fee could not be read")
            return
        at = time.time() + FEE_RETRY_S
        put(wait_until=at)
        bevo.status("unclear", next_at=at)
        return
    position = held(facts)
    if position is None:
        unclear("the %s position could not be read" % MARKET)
        return
    if position:
        opened(get("size"), position["price"])
        return
    balance = fact_number(facts, "Balance", BALANCE_RE)
    if balance is not None and balance >= MIN_USDC:
        put(fee=match.group(1), smallest=smallest, deposited=True, phase="size")
        size_from(facts)
        return
    put(fee=match.group(1), smallest=smallest, phase="bridge")
    bevo.status("bridging")


def signup_step():
    site_call("signup", "signup", {})
    return False


def take_signup(pending, answer):
    status = answer.get("status")
    if status in ("done", "not_done", "unknown"):
        put(after_signup=True, phase="check")
        bevo.status("signing_up")
        return
    if status in ("failed", "rejected") and soft_failure(answer):
        put(phase="check")
        return
    bevo.log("signup %s: %s" % (pending["key"], answer.get("summary") or status))
    put(signup_misses=count("signup_misses") + 1, phase="check")
    bevo.status("signing_up")


def precheck(funds):
    smallest = num(get("smallest"))
    fee = num(get("fee"))
    most = cents_down((funds - fee) * SIZE_SHARE * LEVERAGE)
    size = SIZE_USD if SIZE_USD is not None else most
    if size < smallest:
        bevo.done("too_small", size=size, smallest=smallest, market=MARKET)
        return False
    if size > most:
        bevo.done("too_big", size=size, funds=cents_down(funds), leverage=int(LEVERAGE))
        return False
    put(prechecked=True)
    return True


def bridge_step():
    wallet = own_wallet()
    if wallet is None:
        unclear("the duty wallet could not be read")
        return False
    if not wallet:
        bevo.done("needs_own_wallet")
        return False
    arb = usdc_on(wallet, ARBITRUM)
    if arb is None:
        unclear("the duty wallet's Arbitrum USDC could not be read")
        return False
    bridge = get("bridge", {})
    if arb >= MIN_USDC:
        if not get("prechecked") and not precheck(arb + (usdc_on(wallet, BASE) or 0)):
            return False
        put(phase="deposit", deposit_amount=cents_down(arb))
        return True
    if bridge.get("key"):
        return bridge_wait(wallet, bridge)
    base = usdc_on(wallet, BASE)
    if base is None:
        unclear("the duty wallet's Base USDC could not be read")
        return False
    if base < MIN_USDC:
        bevo.status("starting")
        return False
    if not get("prechecked") and not precheck(base + arb):
        return False
    file_bridge(wallet, cents_down(base), None, time.time(), bridge.get("drops"))
    return False


def bridge_wait(wallet, bridge):
    fate = bevo.settled(bridge["key"], route="trade")
    if fate in ("dropped", "again"):
        why = bevo.failure(bridge["key"], route="trade") or "the move to Arbitrum did not go through"
        drops = int(bridge.get("drops") or 0) + 1
        if drops >= SETUP_TRIES:
            setup_failed(why)
            return False
        put(bridge={"drops": drops})
        bevo.status("bridging")
        return False
    if fate == "unknown" and bevo.exec_status(bridge["key"], route="trade").get("state") == "not_found":
        file_bridge(wallet, bridge["amount"], bridge["key"], bridge["at"], bridge.get("drops"))
        return False
    if time.time() - float(bridge.get("at") or time.time()) > BRIDGE_WAIT_S:
        setup_failed("the USDC moved to Arbitrum has not landed after an hour")
        return False
    bevo.status("bridging")
    return False


def file_bridge(wallet, amount, key, at, drops=0):
    if key is None:
        n, key = new_key("bridge")
        put(bridge_n=n + 1)
    put(bridge={"key": key, "amount": amount, "at": at, "drops": int(drops or 0)})
    SENT["n"] += 1
    result = bevo.run(
        ["acp", "trade", "--token-in", "usdc", "--amount-in", plain(amount), "--token-out", "usdc",
         "--chain-in", str(BASE), "--chain-out", str(ARBITRUM), "--wallet", str(wallet["walletId"]),
         "--idempotency-key", key]
    )
    if result.ok is not True:
        bevo.log("bridge %s: %s %s" % (key, result.code, result.message))
    bevo.status("bridging")


def deposit_step():
    site_call("deposit", "deposit", {"amount": plain(get("deposit_amount")), "fee": get("fee")})
    return False


def deposit_missed(why):
    misses = count("deposit_misses") + 1
    put(deposit_misses=misses)
    if misses >= SETUP_TRIES:
        setup_failed("Variational did not take the deposit after %d tries: %s" % (SETUP_TRIES, why))
        return
    put(fee=None, phase="check")
    bevo.status("depositing")


def take_deposit(pending, answer):
    status = answer.get("status")
    if status == "done":
        amount = num(pending["args"]["amount"])
        bevo.notify("deposited", quiet=True, amount=amount, fee=num(get("fee")), market=MARKET)
        put(phase="size", deposited=True)
        bevo.status("depositing")
        return
    if status == "unknown":
        put(phase="verify_deposit", deposit_unclear_at=time.time())
        bevo.status("depositing")
        return
    if status in ("failed", "rejected") and soft_failure(answer):
        return
    bevo.log("deposit %s: %s" % (pending["key"], answer.get("summary") or status))
    deposit_missed(str(answer.get("summary") or status))


def verify_deposit(facts):
    balance = fact_number(facts, "Balance", BALANCE_RE)
    if balance is None:
        unclear("the Variational balance could not be read")
        return
    if balance < MIN_USDC:
        since = num(get("deposit_unclear_at")) or time.time()
        if time.time() - since < DEPOSIT_WAIT_S:
            at = time.time() + DEPOSIT_RECHECK_S
            put(wait_until=at)
            bevo.status("depositing", next_at=at)
            return
        setup_failed("the deposit's result is unclear and Variational shows no balance after an hour")
        return
    bevo.notify("deposited", quiet=True, amount=balance, fee=num(get("fee")), market=MARKET)
    put(deposited=True, phase="size")
    size_from(facts)


def size_from(facts):
    position = held(facts)
    if position is None:
        unclear("the %s position could not be read" % MARKET)
        return
    if position:
        opened(get("size"), position["price"])
        return
    state, smallest = market_state(facts)
    if state == "not_listed":
        bevo.done("bad_market", market=MARKET)
        return
    if state == "closed":
        market_closed()
        return
    balance = fact_number(facts, "Balance", BALANCE_RE)
    if balance is None:
        unclear("the Variational balance could not be read")
        return
    need = smallest if smallest is not None else num(get("smallest"))
    most = cents_down(balance * SIZE_SHARE * LEVERAGE)
    size = SIZE_USD if SIZE_USD is not None else most
    if need is None or size < need:
        bevo.done("too_small", size=size, smallest=need, market=MARKET)
        return
    if size > most:
        bevo.done("too_big", size=size, funds=balance, leverage=int(LEVERAGE))
        return
    put(size=size, phase="open")
    bevo.status("opening", side=SIDE, market=MARKET)


def open_step():
    args = {"market": MARKET, "usd": plain(get("size")), "side": SIDE, "leverage": str(int(LEVERAGE))}
    site_call("open", "open", args)
    return False


def open_refused(why):
    n = count("refused_opens") + 1
    put(refused_opens=n, phase="open")
    if n >= REFUSED_OPENS_LIMIT:
        bevo.done("open_failed", why=("refused %d times: %s" % (n, why))[:120])
        return
    bevo.status("opening", side=SIDE, market=MARKET)


def take_open(pending, answer):
    status = answer.get("status")
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    if status == "done":
        opened(get("size"), num(data.get("fillPriceUsd")) or num(data.get("quotedPriceUsd")))
        return
    if status == "unknown":
        put(phase="verify_open")
        bevo.status("opening", side=SIDE, market=MARKET)
        return
    summary = str(answer.get("summary") or "")
    if status in ("failed", "rejected") and soft_failure(answer):
        return
    if status == "not_done" and MINIMUM_RE.search(summary):
        bevo.done("too_small", size=get("size"), smallest=num(get("smallest")), market=MARKET)
        return
    if status == "not_done" and "not a market" in summary:
        bevo.done("bad_market", market=MARKET)
        return
    if status == "not_done" and ("closed for trading" in summary or "close-only" in summary):
        market_closed()
        return
    bevo.log("open %s: %s" % (pending["key"], summary or status))
    open_refused(summary or status)


def verify_open(facts):
    position = held(facts)
    if position is None:
        unclear("the %s position could not be read" % MARKET)
        return
    if position:
        opened(get("size"), position["price"])
        return
    n = count("open_unknowns") + 1
    put(open_unknowns=n)
    if n >= UNCLEAR_OPENS_LIMIT:
        bevo.done("open_failed", why="open result unclear twice")
        return
    put(phase="open")
    bevo.status("opening", side=SIDE, market=MARKET)


TAKERS = {
    "read": take_read,
    "signup": take_signup,
    "deposit": take_deposit,
    "open": take_open,
}

STEPS = {
    "check": check_step,
    "signup": signup_step,
    "bridge": bridge_step,
    "deposit": deposit_step,
    "size": check_step,
    "verify_deposit": check_step,
    "open": open_step,
    "verify_open": check_step,
}


def step():
    SENT["n"] = 0
    for _ in range(CHAIN_STEPS):
        if SENT["n"] or not advance():
            return


def advance():
    if get("finished"):
        return False
    problem = settings_problem()
    if problem:
        bevo.done("bad_settings", why=problem)
        return False
    if time.time() < float(get("wait_until", 0)):
        return False
    if get("pending"):
        return check_pending()
    phase = get("phase", "check")
    if phase not in STEPS:
        put(phase="check")
        phase = "check"
    return STEPS[phase]()


step()

for tick in bevo.ticks():
    step()
