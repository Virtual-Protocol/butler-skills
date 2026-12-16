"""USDC into and out of Paradex, through Layerswap, the bridge Paradex's own app uses.

Deposit (`paradex.py deposit --amount N --idempotency-key K`), from the cash the wallet holds on any
chain; nobody picks one:
  1. a Layerswap swap paying into the owner's own Paradex account, checked before anything is
     signed: USDC to Layerswap's deposit address;
  2. from the owner's main wallet, one `acp trade` card (`K:send`, "Deposit N USDC to Paradex") that
     gathers the cash and pays that address. It pays on Arbitrum because the server refuses USDC to
     USDC on one chain with a recipient, and cash is mostly on Base. A little under N lands (the
     route's fee): Layerswap credits what arrives (seen live: 10.976566 for a swap of 11);
     From another Butler wallet (a duty's own), where a trade to an outside address would ask the
     owner, a plain transfer on Base (`bevo-wallet send-transaction`), hands-free in a duty; short
     there, the wallet first brings its own cash together with an `acp trade` to itself (`K:bridge`);
  3. the swap is followed until Paradex is credited.
Each run of the same command moves it one step on; the background run carries it through.

Withdraw (`paradex.py withdraw (--amount N | --all) --idempotency-key K`), to the owner's wallet on
Base: a Layerswap swap from Paradex, whose funding is one Starknet multicall from the Paradex account
(Paraclear `withdraw`, USDC `transfer` to Layerswap's deposit address, Layerswap's `watch`), checked
before anything is signed. The account is an `eip191` Argent account, so the owner's wallet signs
the transaction (`acp wallet sign-starknet-invoke`, one card showing each call); the trading key
cannot. The skill hands over the transaction's fields and the server computes its hash: that hash
must equal this skill's own, and the signature must recover to the wallet over its 32 bytes, before
the transaction is sent.
"""

import decimal
import json
import math
import os
import re
import time
import urllib.parse

import rail
import stark
from rail import Refused, Unreadable, ParadexError

LAYERSWAP_API = "https://api.layerswap.io/api/v2"
ARBITRUM = 42161
NETWORKS = {rail.BASE: "BASE_MAINNET", ARBITRUM: "ARBITRUM_MAINNET"}
#: A trade that pays Layerswap lands here; a Butler wallet's own transfer leaves from OWN_CHAIN.
TRADE_CHAIN, OWN_CHAIN = ARBITRUM, rail.BASE
#: The most a deposit's trade may lose on the way, in percent: more is a bad route, not its fee.
DEPOSIT_SLIPPAGE_PCT = 0.5
PARADEX_NETWORK = "PARADEX_MAINNET"
CHAIN_NAMES = {rail.BASE: "Base"}
USDC = {rail.BASE: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
        ARBITRUM: "0xaf88d065e77c8cC2239327C5EDb3A432268e5831"}
RPCS = {rail.BASE: ("https://mainnet.base.org", "https://base-rpc.publicnode.com")}
#: Withdrawals land here: Layerswap pays Paradex out on Base too (measured 2026-12-07).
WITHDRAW_CHAIN = rail.BASE
#: How long a withdrawal waits for the last trade to settle on Paradex's chain, inside a teardown's 120 s.
SETTLE_WAIT_SEC = 45
#: The Starknet node's TRANSACTION_EXECUTION_ERROR.
EXECUTION_ERROR = 41
#: A wallet's own cash being brought together is followed this long before the deposit says it is stuck.
BRIDGE_WAIT_SEC = 70 * 60
MOVE_ENDED = ("rejected", "expired", "failed")
SWAP_DONE = ("completed", "failed", "expired", "refunded", "pending_refund")
USDC_UNIT = decimal.Decimal("0.000001")
#: L2 gas the account's `__validate__` needs on top of the node's estimate, which skips validation
#: (its secp256k1 recovery costs about 16.6M; measured on Paradex mainnet 2026-10-21).
VALIDATION_L2_GAS = 50_000_000
RECEIPT_WAIT_SEC = 40
SWAP_WAIT_SEC = 60


def money(n):
    return "$%s" % format(n, ",.2f")


def amount_text(d):
    return format(d.normalize(), "f")


# --- Layerswap -------------------------------------------------------------------------------------

def layerswap(method, path, body=None):
    url = LAYERSWAP_API + path
    try:
        answer = rail.http_json(url, body) if method == "POST" else rail.http_json(url)
    except Unreadable as exc:
        raise Unreadable(str(exc).replace("api.layerswap.io", "Layerswap"))
    if not isinstance(answer, dict) or answer.get("error"):
        raise Unreadable("Layerswap: %s" % ((answer or {}).get("error") or "no answer"))
    return answer.get("data") or {}


def route_query(src, dst):
    return urllib.parse.urlencode({"source_network": src, "source_token": "USDC", "destination_network": dst,
                                   "destination_token": "USDC"})


def limits(src, dst):
    d = layerswap("GET", "/limits?" + route_query(src, dst))
    return float(d.get("min_amount") or 0), float(d.get("max_amount") or 0)


def create_swap(src, dst, amount, source, destination, refund, reference, quoted=None, deposit_address=False):
    """A swap and its funding calls. Nothing moves until they are sent; an unfunded swap expires by itself.
    `quoted`, a dict, is given Layerswap's quote for it (its `total_fee`, when it sends one).
    `deposit_address`: Layerswap names an address of its own to send to (a `manual_transfer`) instead of
    a transfer carrying its matching bytes, which Butler's server refuses as a non-standard transfer."""
    body = {"source_network": src, "source_token": "USDC", "destination_network": dst, "destination_token": "USDC",
            "amount": float(amount), "source_address": source, "destination_address": destination,
            "refund_address": refund, "reference_id": reference}
    if deposit_address:
        body["use_deposit_address"] = True
    d = layerswap("POST", "/swaps", body)
    swap = d.get("swap") or {}
    if quoted is not None and isinstance(d.get("quote"), dict):
        quoted.update(d["quote"])
    actions = [a for a in d.get("deposit_actions") or []
               if (isinstance(a.get("call_data"), str) and a["call_data"]) or a.get("type") == "manual_transfer"]
    return swap, actions


def swap_status(swap_id):
    s = layerswap("GET", "/swaps/%s?exclude_deposit_actions=true" % urllib.parse.quote(swap_id)).get("swap") or {}
    output = next((t for t in s.get("transactions") or [] if str(t.get("type")).lower() == "output"), {})
    return {"status": str(s.get("status") or ""), "fail_reason": s.get("fail_reason"),
            "output_tx": output.get("transaction_hash"),
            "output_amount": None if output.get("amount") is None else float(output["amount"])}


def same_felt(a, b):
    try:
        return int(str(a), 0) == int(str(b), 0)
    except (TypeError, ValueError):
        return False


def check_deposit_call(action, usdc, units, chain_id):
    """Layerswap's `manual_transfer` for a deposit: exactly `units` of this chain's USDC to its deposit
    address. The transfer is built here from that address and amount, never taken from Layerswap, so it
    is the standard `transfer(address, amount)` and nothing else. Refused before it is signed."""
    def refuse(why):
        raise Refused("Layerswap asked for a deposit Butler will not sign (%s); nothing was moved" % why)
    if action.get("type") != "manual_transfer":
        refuse("not a transfer to its deposit address")
    to = str(action.get("to_address") or "")
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", to) or int(to, 16) == 0:
        refuse("no deposit address")
    if str((action.get("token") or {}).get("contract") or "").lower() != usdc.lower():
        refuse("not USDC")
    if str((action.get("network") or {}).get("chain_id") or "") != str(chain_id):
        refuse("not this chain")
    if str(action.get("amount_in_base_units") or "") != str(units):
        refuse("not the approved amount")
    return "0xa9059cbb" + to[2:].lower().rjust(64, "0") + format(units, "064x")


def open_deposit(wallet, key):
    """Another deposit of `wallet`'s still under way, by its key, or None. Layerswap gives each sending
    wallet one deposit address and matches what arrives there to its open swap, so a wallet runs one
    deposit at a time. The ledger says whether its card is live: one never filed, turned down or failed
    holds nothing up, nor does one Layerswap has finished; an unreadable ledger counts as under way."""
    try:
        names = os.listdir(rail.STATE_DIR)
    except OSError:
        return None
    for name in names:
        if not (name.startswith("approval-") and name.endswith(".json")):
            continue
        try:
            with open(os.path.join(rail.STATE_DIR, name)) as fh:
                other = json.load(fh)
        except (OSError, ValueError):
            continue
        p = other.get("payload") or {}
        if other.get("key") == key or str(p.get("wallet") or "").lower() != wallet.lower():
            continue
        if p.get("stage") not in ("bridge", "send", "swap") or other.get("status") != "filed" \
                or time.time() >= float(other.get("expires_sec") or 0):
            continue
        step, route = (":bridge", "trade") if p["stage"] == "bridge" else (":send", p.get("route") or "execute")
        try:
            read = rail.read_request(other["key"] + step, route)
        except Unreadable:
            return other["key"]
        if read.get("state") in ("not_found", "failed") \
                or read.get("approvalStatus") in ("rejected", "expired", "failed"):
            continue
        try:
            if p.get("swap_id") and swap_status(p["swap_id"])["status"] in SWAP_DONE:
                continue
        except Unreadable:
            pass
        return other["key"]
    return None


def check_withdraw_calls(raw, paraclear, usdc, deposit_address, paraclear_units, usdc_units):
    """Layerswap's funding calls for a withdrawal, accepted only in the one shape that moves exactly the
    approved USDC to exactly its own deposit address: Paraclear `withdraw(USDC, amount)`, USDC
    `transfer(deposit address, amount)`, then its watchdog's `watch(<one felt>)`. Refused before it
    is signed (as Butler's server checked them, measured 2026-10-21)."""
    def refuse(why):
        raise Refused("Layerswap asked for a withdrawal Butler will not sign (%s); nothing was sent" % why)
    if not isinstance(raw, list) or len(raw) != 3:
        refuse("not the three expected calls")
    take, send, watch = raw
    if not isinstance(take, dict) or not same_felt(take.get("contractAddress"), paraclear) \
            or take.get("entrypoint") != "withdraw":
        refuse("the first call is not Paraclear's withdraw")
    data = take.get("calldata")
    if not isinstance(data, list) or len(data) != 2 or not same_felt(data[0], usdc) \
            or not same_felt(data[1], paraclear_units):
        refuse("it withdraws a different token or amount")
    if not isinstance(send, dict) or not same_felt(send.get("contractAddress"), usdc) or send.get("entrypoint") != "transfer":
        refuse("the second call is not a USDC transfer")
    data = send.get("calldata") if isinstance(send.get("calldata"), list) else []
    amount = data[1] if len(data) == 2 else None
    try:
        units = int(str(amount["low"]), 0) + (int(str(amount["high"]), 0) << 128) if isinstance(amount, dict) else -1
    except (KeyError, TypeError, ValueError):
        units = -1
    if len(data) != 2 or not same_felt(data[0], deposit_address) or units != usdc_units:
        refuse("it sends a different amount, or somewhere other than the swap's deposit address")
    if not isinstance(watch, dict) or watch.get("entrypoint") != "watch" or not isinstance(watch.get("calldata"), list) \
            or len(watch["calldata"]) != 1 or not isinstance(watch.get("contractAddress"), str):
        refuse("the third call is not Layerswap's watch")
    return raw


def units(text, decimals):
    d = decimal.Decimal(text)
    scaled = d * (10 ** decimals)
    if scaled != scaled.to_integral_value():
        raise Refused("%s has more than %d decimals" % (text, decimals))
    return int(scaled)


# --- chain reads ------------------------------------------------------------------------------------

def usdc_held(chain, wallet):
    """The wallet's USDC on `chain`, as a Decimal."""
    last = None
    for url in RPCS[chain]:
        try:
            body = rail.http_json(url, {"jsonrpc": "2.0", "id": 1, "method": "eth_call", "params": [
                {"to": USDC[chain], "data": "0x70a08231" + wallet[2:].lower().rjust(64, "0")}, "latest"]})
        except Unreadable as exc:
            last = exc
            continue
        result = body.get("result")
        if isinstance(result, str) and result.startswith("0x"):
            return decimal.Decimal(int(result, 16)) / decimal.Decimal(10 ** 6)
        last = (body.get("error") or {}).get("message") or "no result"
    raise Unreadable("could not read your USDC on %s: %s" % (CHAIN_NAMES[chain], last))


def starknet(method, params):
    url = rail.paradex_config().get("starknet_fullnode_rpc_url")
    if not url:
        raise Unreadable("Paradex's configuration names no node")
    body = rail.http_json(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if body.get("error"):
        err = body["error"]
        data = err.get("data")
        raise StarknetError("%s%s" % (err.get("message") or "Starknet node error",
                                      ": %s" % (data if isinstance(data, str) else json.dumps(data)[:300]) if data else ""),
                            err.get("code"))
    if "result" not in body:
        raise Unreadable("the Starknet node gave no result")
    return body["result"]


class StarknetError(Unreadable):
    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def tx_json(sender, calldata, nonce, bounds, signature, version="0x3"):
    h = lambda v: "0x%x" % v
    b = lambda pair: {"max_amount": h(pair[0]), "max_price_per_unit": h(pair[1])}
    return {"type": "INVOKE", "version": version, "sender_address": h(int(sender, 16)),
            "calldata": [h(v) for v in calldata], "signature": [h(v) for v in signature], "nonce": h(nonce),
            "resource_bounds": {"l1_gas": b(bounds["l1_gas"]), "l2_gas": b(bounds["l2_gas"]),
                                "l1_data_gas": b(bounds["l1_data_gas"])},
            "tip": "0x0", "paymaster_data": [], "account_deployment_data": [],
            "nonce_data_availability_mode": "L1", "fee_data_availability_mode": "L1"}


def estimate_bounds(sender, calldata, nonce):
    """The node's own estimate of this exact transaction (validation skipped: it is not signed yet),
    each amount and price doubled, plus room for validation."""
    zero = {"l1_gas": (0, 0), "l2_gas": (0, 0), "l1_data_gas": (0, 0)}
    [est] = starknet("starknet_estimateFee", {
        "request": [tx_json(sender, calldata, nonce, zero, [], "0x100000000000000000000000000000003")],
        "simulation_flags": ["SKIP_VALIDATE"], "block_id": "latest"})
    two = lambda amount, price, extra=0: (int(str(amount or 0), 0) * 2 + extra, int(str(price or 0), 0) * 2)
    return {"l1_gas": two(est.get("l1_gas_consumed"), est.get("l1_gas_price")),
            "l2_gas": two(est.get("l2_gas_consumed"), est.get("l2_gas_price"), VALIDATION_L2_GAS),
            "l1_data_gas": two(est.get("l1_data_gas_consumed"), est.get("l1_data_gas_price"))}


def settled_bounds(sender, calldata, nonce):
    """`estimate_bounds`, waiting out a trade Paradex has not settled on its chain yet: for some seconds
    after a fill its node refuses to run a withdrawal of the money that trade freed (seen live: refused
    5 s after a sale, accepted 25 s later). Nothing is filed or signed while it waits."""
    deadline = time.time() + SETTLE_WAIT_SEC
    while True:
        try:
            return estimate_bounds(sender, calldata, nonce)
        except StarknetError as exc:
            if exc.code != EXECUTION_ERROR:
                raise
            if time.time() >= deadline:
                raise Unreadable("Paradex would not run this withdrawal yet (%s). A trade from the last minute may "
                                 "still be settling: nothing was filed or sent; try again in a minute" % exc)
        time.sleep(5)


def raw_digest(hash_hex):
    """EIP-191 over the hash's 32 bytes, as Argent's eip191 signer checks it."""
    raw = bytes.fromhex(hash_hex[2:])
    return rail.keccak256(b"\x19Ethereum Signed Message:\n32" + raw)


# --- deposit ---------------------------------------------------------------------------------------

def deposit(args):
    key = args.idempotency_key
    if args.amount < rail.MIN_DEPOSIT_USD:
        raise Refused("the least a Paradex deposit takes is $%d; nothing was filed" % rail.MIN_DEPOSIT_USD)
    want = decimal.Decimal("%.2f" % args.amount)
    wallet = rail.wallet_of_owner()
    state = rail.load_approval(key)
    if state and state["payload"].get("amount") != amount_text(want):
        raise Refused("--idempotency-key %s was used for another action; use a new key" % key)
    rail.raise_if_ended(state)
    if state and state["status"] == "done":
        return {**state["outcome"], "already_done": True}
    if state is None:
        other = open_deposit(wallet, key)
        if other:
            raise Refused("another deposit from this wallet (%s) is still under way; Layerswap takes one at a time "
                          "from a wallet. Nothing was filed" % other)
        cred = rail.load_cred(wallet)
        account = rail.onboarding(wallet)
        if not account["exists"] or not rail.ready(cred):
            raise Refused("Paradex has no account for this wallet with Butler's trading key yet, and a deposit goes "
                          "into that account: run `setup` first, on the owner's yes; nothing was filed")
        own = bool(rail.WALLET["override"])
        chain = OWN_CHAIN if own else TRADE_CHAIN
        low, high = limits(NETWORKS[chain], PARADEX_NETWORK)
        if not low <= float(want) <= high:
            raise Refused("Layerswap takes %s to %s USDC per deposit into Paradex; nothing was filed" % (low, high))
        state = {"key": key, "status": "filed", "expires_sec": int(time.time()) + BRIDGE_WAIT_SEC + 3600,
                 "payload": {"amount": amount_text(want), "wallet": wallet, "account": account["address"], "chain": chain,
                             "stage": "send", "route": "execute" if own else "trade", "started": int(time.time())}}
        opened = None
        if not own:
            opened = open_swap(state["payload"], key)
            covers(deposit_argv(opened[1], amount_text(want), key), "acp trade --dry-run")
        elif usdc_held(OWN_CHAIN, wallet) < want:
            argv = own_move(wallet, want, key + ":bridge")
            covers(argv, "acp trade --dry-run")
            if not args.dry_run:
                rail.finish(argv)
                state["payload"].update(stage="bridge")
                rail.save_approval(state)
                return follow_bridge(state, key)
        if args.dry_run:
            return {"venue": "paradex", "filed": False, "amount_usd": float(want), "account": account["address"]}
        rail.save_approval(state)
        return file_send(state, key, opened)
    p = state["payload"]
    if p["stage"] == "bridge":
        return follow_bridge(state, key)
    if p["stage"] == "send":
        return file_send(state, key)
    return follow_swap(state, key)


def deposit_argv(to, amount, key):
    """The trade that gathers the owner's cash and pays Layerswap's deposit address. `--purpose` titles its
    card as a deposit, only on a Butler that says it knows the flag."""
    purpose = (["--purpose", "deposit", "--venue", rail.VENUE_NAME] if os.environ.get("BUTLER_TRADE_PURPOSE") == "1"
               else [])
    return ["acp", "trade", "--token-in", "usdc", "--chain-in", str(rail.BASE), "--amount-in", str(amount),
            "--token-out", "usdc", "--chain-out", str(TRADE_CHAIN), "--recipient", to] + purpose + [
                "--slippage", str(DEPOSIT_SLIPPAGE_PCT), "--idempotency-key", key + ":send"]


def own_move(wallet, amount, key):
    """`acp trade` that brings a Butler wallet's own cash together, to itself, never to anyone else."""
    row = rail.butler_wallet(wallet)
    if not row:
        raise Refused("Butler holds no wallet %s; nothing was filed" % wallet)
    return ["acp", "trade", "--token-in", "usdc", "--chain-in", str(OWN_CHAIN), "--amount-in", amount_text(amount),
            "--token-out", "usdc", "--chain-out", str(OWN_CHAIN), "--wallet", str(row["walletId"]),
            "--idempotency-key", key]


def covers(argv, what):
    """The move's dry run: Refused when the wallet's cash on every chain is short."""
    try:
        body = rail.run_json(argv[:-2] + ["--dry-run", "--json"], what)
    except (Unreadable, Refused) as exc:
        if "INSUFFICIENT_BALANCE" not in str(exc):
            raise
        raise Refused("your cash on every chain together does not cover a $%s deposit and the cost of moving it. "
                      "Nothing was filed" % argv[argv.index("--amount-in") + 1])
    if "would fail" in str(body.get("summary") or "").lower():
        raise Refused("the deposit would fail, so nothing was filed: %s" % str(body["summary"]).strip()[:300])


def follow_bridge(state, key):
    p = state["payload"]
    try:
        read = rail.read_request(key + ":bridge", "trade")
    except Unreadable:
        read = {}
    if read.get("state") in ("not_found", "failed") or read.get("approvalStatus") in MOVE_ENDED:
        why = ("the wallet's cash was not brought together (%s); nothing was deposited, and it is all still in that "
               "wallet" % (read.get("approvalFailureReason") or read.get("approvalStatus") or read.get("state")))
        rail.end_approval(key, why, unsigned=read.get("approvalStatus") in ("rejected", "expired"))
        raise Refused(why)
    if usdc_held(OWN_CHAIN, p["wallet"]) < decimal.Decimal(p["amount"]):
        if time.time() - p["started"] > BRIDGE_WAIT_SEC:
            why = ("the wallet's cash has not come together after %d minutes; nothing was deposited, and it is all "
                   "still in that wallet" % (BRIDGE_WAIT_SEC // 60))
            rail.end_approval(key, why)
            raise Refused(why)
        return {"venue": "paradex", "ready": False, "waiting_for": "bridge", "amount_usd": float(p["amount"]),
                "card_line": "The wallet's cash is being brought together; the deposit follows once it is."}
    p.update(stage="send")
    rail.save_approval(state)
    return file_send(state, key)


def open_swap(p, key):
    """(swap id, Layerswap's deposit address, the transfer that pays it), checked to pay
    into this owner's own Paradex account. Nothing moves until that transfer is sent."""
    amount = decimal.Decimal(p["amount"])
    swap, actions = create_swap(NETWORKS[p["chain"]], PARADEX_NETWORK, amount, p["wallet"], p["account"], p["wallet"],
                                "paradex-deposit:%s" % key[:80], deposit_address=True)
    if not swap.get("id") or not same_felt(swap.get("destination_address"), p["account"]):
        raise Refused("Layerswap's swap does not pay into your Paradex account; nothing was moved")
    if len(actions) != 1:
        raise Refused("Layerswap sent no single transfer to sign; nothing was moved")
    data = check_deposit_call(actions[0], USDC[p["chain"]], units(p["amount"], 6), p["chain"])
    return swap["id"], actions[0]["to_address"], data


def file_send(state, key, opened=None):
    p = state["payload"]
    try:
        swap_id, address, data = opened or open_swap(p, key)
    except Refused as exc:
        rail.end_approval(key, str(exc))
        raise
    if p["route"] == "trade":
        rail.finish(deposit_argv(address, p["amount"], key))
    else:
        rail.file_signature(["bevo-wallet", "send-transaction", "--to", USDC[p["chain"]], "--data", data,
                             "--chain-id", str(p["chain"]), "--purpose", rail.say("purpose_deposit"),
                             "--idempotency-key", key + ":send"], "bevo-wallet send-transaction")
    p.update(stage="swap", swap_id=swap_id)
    rail.save_approval(state)
    rail.watch_balance(p["wallet"], deposit=True, usdc=paradex_usdc(p["wallet"]), deposit_key=key + ":send",
                       deposit_route=p["route"])
    return {"venue": "paradex", "ready": False, "waiting_for": "approval", "amount_usd": float(p["amount"]),
            "swap_id": swap_id,
            "card_line": "The card deposits %s USDC into your own Paradex account, from the cash you hold on any "
                         "chain, through Layerswap's address %s. The route costs a few cents; Paradex credits it "
                         "within minutes of your approval." % (p["amount"], address)}


def paradex_usdc(wallet):
    """The account's USDC as the deposit is filed: the balance watcher's baseline, so a deposit
    credited before its first read still refreshes the row. None when it cannot be read."""
    import account
    try:
        return (account.read_paradex(wallet).get("account") or {}).get("usdc")
    except Exception:  # noqa: BLE001 - a baseline never stops the deposit
        return None


def follow_swap(state, key):
    p = state["payload"]
    try:
        read = rail.read_request(key + ":send", p["route"])
    except Unreadable:
        read = {}
    if read.get("approvalStatus") in ("rejected", "expired") or read.get("state") == "not_found":
        why = "the deposit card was not approved (%s); nothing was moved" % (read.get("approvalStatus") or "not filed")
        rail.end_approval(key, why, unsigned=True)
        raise rail.Unsigned(why)
    if read.get("approvalStatus") == "failed":
        why = "the deposit card failed (%s); nothing was moved" % (read.get("approvalFailureReason") or "no reason")
        rail.end_approval(key, why)
        raise Refused(why)
    swap = swap_status(p["swap_id"])
    out = {"venue": "paradex", "amount_usd": float(p["amount"]), "swap_id": p["swap_id"],
           "deposit_status": swap["status"]}
    if swap["status"] == "completed":
        out.update(credited_usd=swap["output_amount"],
                   fee_usd=None if swap["output_amount"] is None else
                   round(float(p["amount"]) - swap["output_amount"], 6))
        rail.mark_approval(state, "done", outcome=out)
        return out
    if swap["status"] in SWAP_DONE:
        import paradex
        raise paradex.Anomaly("the USDC was sent but Layerswap reports swap %s %s%s. A refund goes back to your wallet; "
                              "check it and the Paradex account before depositing again."
                              % (p["swap_id"], swap["status"].replace("_", " "),
                                 ": %s" % swap["fail_reason"] if swap["fail_reason"] else ""),
                              out)
    if read.get("approvalStatus") in ("confirmed", "executed"):
        return {**out, "ready": False, "waiting_for": "credit",
                "card_line": "The USDC is sent; Layerswap is paying it into your Paradex account, usually within minutes."}
    return {**out, "ready": False, "waiting_for": "approval",
            "card_line": "Approve the deposit card; Paradex credits it within minutes."}


# --- withdraw ------------------------------------------------------------------------------------

def raw_balance(trader):
    rows = trader.get("/v1/balance").get("results") or []
    return decimal.Decimal(str(next((b.get("size") for b in rows if b.get("token") == "USDC"), "0") or "0"))


def withdraw(args):
    import paradex
    key = args.idempotency_key
    everything = bool(getattr(args, "all", False))
    if not everything:
        try:
            amount = decimal.Decimal(str(args.amount))
            exact = amount.is_finite() and amount == amount.quantize(USDC_UNIT)
        except decimal.InvalidOperation:
            exact = False
        if not exact or not amount > 0:
            raise Refused("--amount must be a positive USDC amount, to at most 6 decimals")
    wallet = rail.wallet_of_owner()
    trader, waiting = paradex.trader_of(wallet)
    if waiting:
        return waiting
    state = rail.load_approval(key)
    if state and (bool(state["payload"].get("all")) != everything
                  or (not everything and state["payload"].get("amount") != amount_text(amount))):
        raise Refused("--idempotency-key %s was used for another action; use a new key" % key)
    if state is None:
        state = plan_withdraw(trader, key, None if everything else amount, everything)
    p = state["payload"]
    rail.raise_if_ended(state)
    if state["status"] == "done":
        return {**state["outcome"], "already_done": True}
    if state["status"] == "executing":
        raise paradex.Anomaly("this withdrawal was already sent once and its outcome was not recorded; it is never "
                              "sent twice. Check the Paradex account and your wallet on Base.")
    result, outcome = ("signed", p["signed"]) if p.get("signed") else rail.card_result(p["tag"])
    if result == "refused":
        why = "the withdrawal card was not signed (%s); nothing was withdrawn" % outcome
        rail.end_approval(key, why, unsigned=True)
        raise rail.Unsigned(why)
    if result == "waiting":
        out = {"venue": "paradex", "ready": False, "waiting_for": "signature", "sign_keys": [p["tag"]],
               "amount_usdc": p["amount"],
               "card_line": "One card from your wallet withdraws %s USDC from Paradex to your wallet on Base, through "
                            "Layerswap (its fee is a few cents). It signs the withdrawal's Starknet transaction; the "
                            "card shows each call. Approve it within 25 minutes." % p["amount"]}
        if p.get("left"):
            out.update(left_usdc=p["left"], max_usdc=p["max"])
            out["card_line"] += LEFT_LINE % (p["left"], p["max"])
        return out
    signature = outcome.get("signature")
    why = signed_refusal(outcome, p["hash"], wallet)
    if why:
        rail.end_approval(key, why)
        raise Refused(why)
    rail.mark_approval(state, "executing")
    tx = tx_json(p["account"], [int(v, 16) for v in p["calldata"]], int(p["nonce"], 16),
                 {k: (int(a, 16), int(b, 16)) for k, (a, b) in p["bounds"].items()},
                 stark.argent_eip191_signature(wallet, signature))
    try:
        sent = starknet("starknet_addInvokeTransaction", {"invoke_transaction": tx})
    except StarknetError as exc:
        if exc.code is not None:
            why = "Paradex refused the withdrawal: %s. Nothing was sent" % exc
            rail.end_approval(key, why)
            raise Refused(why)
        raise paradex.Anomaly("the withdrawal may have been sent (%s); Layerswap swap %s. Re-read the account before "
                              "withdrawing again." % (exc, p["swap_id"]))
    except Unreadable as exc:
        raise paradex.Anomaly("the withdrawal may have been sent (%s); Layerswap swap %s. Re-read the account before "
                              "withdrawing again." % (exc, p["swap_id"]))
    tx_hash = str(sent.get("transaction_hash") or "")
    receipt, deadline = None, time.time() + RECEIPT_WAIT_SEC
    while time.time() < deadline:
        try:
            receipt = starknet("starknet_getTransactionReceipt", {"transaction_hash": tx_hash})
            if receipt.get("execution_status"):
                break
        except StarknetError:
            pass
        time.sleep(2)
    if (receipt or {}).get("execution_status") == "REVERTED":
        why = "Paradex reverted the withdrawal (%s); nothing left the account" % (receipt.get("revert_reason") or
                                                                                 "no reason given")
        rail.end_approval(key, why)
        raise Refused(why)
    out = {"venue": "paradex", "withdrawn_usdc": p["amount"], "to": wallet, "chain": "Base", "paradex_tx": tx_hash,
           "swap_id": p["swap_id"], "arrives": "about a minute, on Base"}
    if p.get("left"):
        out.update(left_usdc=p["left"], max_usdc=p["max"], note=LEFT_LINE.strip() % (p["left"], p["max"]))
    # A duty's teardown has 120 s for the whole command: it reports the payout pending instead.
    swap, deadline = None, time.time() + (0 if rail.AUTO_EXECUTE else SWAP_WAIT_SEC)
    while time.time() < deadline:
        try:
            swap = swap_status(p["swap_id"])
        except Unreadable:
            swap = None
        if swap and swap["status"] in SWAP_DONE:
            break
        time.sleep(5)
    if swap and swap["status"] == "completed":
        out.update(received_usdc=swap["output_amount"], payout_tx=swap["output_tx"])
    elif swap and swap["status"] in SWAP_DONE:
        rail.mark_approval(state, "done", outcome=out)
        raise paradex.Anomaly("the USDC left Paradex (%s) but Layerswap reports swap %s %s. A refund goes back to the "
                              "Paradex account; re-read it before withdrawing again."
                              % (tx_hash, p["swap_id"], swap["status"].replace("_", " ")), out)
    rail.mark_approval(state, "done", outcome=out)
    return out


def plan_withdraw(trader, key, amount, everything):
    """Run 1: work out the exact withdrawal, build its transaction and file the wallet's one card."""
    import paradex
    account = paradex.read_account(trader)
    if not account["exists"]:
        raise Refused("there is no Paradex account to withdraw from")
    # To USDC's own 6 decimals, never rounded to the cent: a cent's rounding leaves dust behind.
    free = decimal.Decimal(repr(account.get("freeUsdc", account["freeForNewPutsUsd"]))).quantize(
        USDC_UNIT, rounding=decimal.ROUND_DOWN)
    if amount is None:
        if not account["positions"] and not account["openOrders"]:
            # Nothing open: every unit of USDC, so no sub-cent dust is left behind.
            raw = raw_balance(trader).quantize(USDC_UNIT, rounding=decimal.ROUND_DOWN)
            amount = min(raw, decimal.Decimal(repr(account["freeCollateralUsd"])).quantize(
                USDC_UNIT, rounding=decimal.ROUND_DOWN)) if account["freeCollateralUsd"] is not None else raw
        else:
            amount = free
        if amount < decimal.Decimal("0.01"):
            raise Refused("your Paradex account holds no USDC free to withdraw")
    elif amount > free:
        raise Refused("your Paradex account holds %s of USDC free to withdraw, under %s"
                      % (money(float(free)), money(float(amount))))
    low, high = limits(PARADEX_NETWORK, NETWORKS[WITHDRAW_CHAIN])
    left = decimal.Decimal(0)
    if everything and high and float(amount) > high:
        # Layerswap takes at most `high` a withdrawal: this one takes that much, and says the rest is left.
        cap = decimal.Decimal(repr(high)).quantize(USDC_UNIT, rounding=decimal.ROUND_DOWN)
        amount, left = cap, amount - cap
    if not low <= float(amount) <= high:
        raise Refused("Layerswap takes %s to %s USDC per withdrawal from Paradex; withdraw at most %s now and the "
                      "rest after it lands" % (low, high, high) if float(amount) > high else
                      "Layerswap takes at least %s USDC per withdrawal from Paradex" % low)
    config = rail.paradex_config()
    usdc = next((t for t in config.get("bridged_tokens") or [] if t.get("symbol") == "USDC"), {})
    if not usdc.get("l2_token_address") or not config.get("paraclear_address"):
        raise Refused("Paradex's configuration names no USDC or Paraclear; nothing was filed")
    text = amount_text(amount)
    quoted = {}
    swap, actions = create_swap(PARADEX_NETWORK, NETWORKS[WITHDRAW_CHAIN], amount, trader.account, trader.wallet,
                                trader.account, "paradex-withdraw:%s" % key[:80], quoted)
    if not swap.get("id") or str(swap.get("destination_address") or "").lower() != trader.wallet.lower():
        raise Refused("Layerswap's swap does not pay out to your wallet; nothing was filed")
    if len(actions) != 1:
        raise Refused("Layerswap sent no single transfer to sign; nothing was filed")
    try:
        calls = json.loads(actions[0]["call_data"])
    except ValueError:
        calls = None
    check_withdraw_calls(calls, config["paraclear_address"], usdc["l2_token_address"], actions[0].get("to_address"),
                         units(text, int(config.get("paraclear_decimals") or 8)), units(text, int(usdc.get("decimals") or 6)))
    calldata = stark.execute_calldata(calls)
    chain = stark.short_string(config["starknet_chain_id"])
    nonce = int(starknet("starknet_getNonce", {"block_id": "latest", "contract_address": trader.account}), 16)
    bounds = settled_bounds(trader.account, calldata, nonce)
    digest = "0x%064x" % stark.invoke_v3_hash(trader.account, calldata, nonce, chain, bounds)
    fields = stark.invoke_fields(trader.account, calls, nonce, config["starknet_chain_id"], bounds)
    tag = "%s:sign" % key
    try:
        answer = rail.file_starknet_invoke(fields, withdraw_purpose(text, trader.wallet, quoted.get("total_fee")),
                                           tag)
    except rail.Unsupported as exc:
        raise Refused("%s: %s. Nothing was filed or withdrawn; the USDC stays in your Paradex account"
                      % (CANNOT_WITHDRAW, exc))
    state = {"key": key, "status": "filed", "expires_sec": int(time.time()) + rail.APPROVAL_TTL_SEC,
             "payload": {"amount": text, "all": everything, "account": trader.account,
                         "swap_id": swap["id"], "calldata": ["0x%x" % v for v in calldata], "nonce": "0x%x" % nonce,
                         "bounds": {k: ["0x%x" % a, "0x%x" % b] for k, (a, b) in bounds.items()}, "hash": digest,
                         "tag": tag}}
    if left > 0:
        state["payload"].update(left=amount_text(left), max=amount_text(amount))
    if answer.get("status") == "signed":
        # A running duty's signature, at once: kept, so the next step never waits on a card that is not there.
        state["payload"]["signed"] = {k: answer.get(k) for k in ("signature", "signer", "hash")}
    rail.save_approval(state)
    if answer.get("status") != "signed" and not same_hash(answer.get("hash"), digest):
        why = HASH_MISMATCH % (answer.get("hash"), digest)
        rail.end_approval(key, why)
        raise Refused(why + ". Reject the card in Butler")
    return state


#: The server's hash of the transaction is not this skill's: nothing is ever sent then.
HASH_MISMATCH = ("the server's hash of the withdrawal (%s) is not the one this skill computed (%s); nothing was "
                 "sent and nothing will be")


def same_hash(a, b):
    try:
        return int(str(a), 16) == int(str(b), 16)
    except (TypeError, ValueError):
        return False


def signed_refusal(outcome, digest, wallet):
    """Why a signed withdrawal must not be sent, or None: the server must have signed this skill's own hash,
    and the signature must recover to the wallet over its 32 bytes."""
    if not same_hash(outcome.get("hash"), digest):
        return HASH_MISMATCH % (outcome.get("hash"), digest)
    if (rail.recover_address(raw_digest(digest), outcome.get("signature")) or "").lower() != wallet.lower():
        return "the withdrawal was not signed by your wallet %s; nothing was withdrawn" % wallet
    return None


#: What an owner is told when this Butler cannot sign a Paradex withdrawal.
CANNOT_WITHDRAW = "This Butler cannot withdraw from Paradex yet"
#: The rest of an `--all` over Layerswap's per-withdrawal maximum.
LEFT_LINE = (" %s USDC stays in your Paradex account: Layerswap takes at most %s USDC a withdrawal, so it needs "
             "another `withdraw --all` once this one lands.")


def _fee_text(fee):
    """Layerswap's quoted fee as the card says it, or None when the quote names no believable fee."""
    try:
        fee_usd = float(fee)
    except (TypeError, ValueError):
        return None
    if not 0 <= fee_usd < 100:
        return None
    return money(fee_usd) if fee_usd >= 0.01 else "$0.01"


def withdraw_purpose(amount, wallet, fee):
    """The card's title, in the owner's language: the amount, where it goes, the route and Layerswap's
    fee. The card's rows are the calls themselves, read by the server."""
    to = "%s...%s" % (wallet[:6], wallet[-4:])
    fee_text = _fee_text(fee)
    if fee_text is None:
        return rail.say("purpose_withdraw_nofee", amount=amount, to=to)
    return rail.say("purpose_withdraw", amount=amount, to=to, fee=fee_text)
