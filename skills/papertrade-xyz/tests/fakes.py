"""Stand-ins for Papertrade (its API, the HyperEVM contracts, Hyperliquid's info API), Butler's vault and
Butler's own commands, so the helper's tests run with no network. `FakeNet` checks every intent's
signature the way Papertrade does, so a test that sends an intent also proves it was signed right.
"""
import json
import os
import pathlib
import sys
import tempfile
import time

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"
sys.dont_write_bytecode = True
sys.path.insert(0, str(SCRIPTS))
import papertrade as pt  # noqa: E402
import papertrade_sign as s  # noqa: E402

WAD = 10 ** 18
OWNER_KEY = "d0" * 32
OWNER = s.address_of(OWNER_KEY)
MANAGER = "0x8326eb8896e358717f10502ec73ce8d28e37b108"
EXCHANGE = pt.PINNED["exchange"]
STAKING = pt.PINNED["paperStaking"]
TOKEN = pt.PINNED["paperToken"]
PROXY = "0x47706df97f731dba7ff3d3f4f2c3bcbaa515e127"
INSTRUMENT_FIELDS = pt.INSTRUMENT_FIELDS


def word(n):
    return "%064x" % int(n)


def addr_word(a):
    return "0" * 24 + a[2:].lower()


def sel(sig):
    return pt._sel(sig)[2:]


def instrument(i, symbol, long_oi=0, cap=10 ** 30):
    row = {"id": i, "symbol": symbol, "assetIndex": i, "priceScale": 10, "active": True, "paused": False,
           "terminal": False, "retired": False, "closeOnly": False, "frozenBid": False, "frozenAsk": False,
           "pausedAt": 0, "rateMultiplier": 1, "positionMultiplier": 1, "maxLeverage": 1000,
           "maxPositionNotional": str(10_000_000 * WAD), "bustBuffer": 0, "baseRate": 0, "referenceNotional": 0,
           "longOi": str(long_oi), "shortOi": "0", "longCap": str(cap), "shortCap": str(cap)}
    return [row[f] for f in INSTRUMENT_FIELDS]


class FakeNet:
    """Papertrade, HyperEVM and Hyperliquid, by URL. `fail` maps a URL fragment to an HTTP status."""

    def __init__(self, balance_usd=100.0, mids=None, funded=True, core=True):
        self.balance = int(balance_usd * WAD)
        self.mids = mids or {"BTC": "100000", "ETH": "3000"}
        self.books = {}
        self.positions = {}
        self.next_id = 500
        self.expiry = {}
        self.session_nonce = 0
        self.paper_nonce = 0
        self.paper = {"balance": 0, "staked": 0, "pending": 0}
        self.paper_supply = 9_608_039_445 * WAD
        self.flows = []
        self.trades = []
        self.funding = {"items": [], "coreAccount": core}
        if funded:
            self.flows.append({"kind": "Deposit", "amountRaw": str(20 * WAD), "timestampMs": int(time.time() * 1000) - 86400_000,
                               "txHash": "0xdep0"})
        self.pending_deposit = 0.0
        self.queue = []
        self.posted = []
        self.answer = {}
        self.calls = []
        self.min_position = 500

    # -- Papertrade's own checks ------------------------------------------------------
    def _verify(self, body):
        action, signed = body["action"], dict(body["signed"])
        v, r, s_ = int(signed.pop("v")), int(signed.pop("r"), 16), int(signed.pop("s"), 16)
        primary = {"openPosition": "OpenPosition", "closePositions": "Close", "registerSessionKey": "RegisterSessionKey",
                   "withdrawToCore": "WithdrawToCore", "paperStake": "Stake", "paperUnstake": "Unstake",
                   "paperClaim": "Claim"}[action]
        cfg = {"exchange": EXCHANGE, "paperStaking": STAKING}
        digest = pt.intent_digest(cfg, primary, signed)
        signer = s.recover(digest, "0x%064x%064x%02x" % (r, s_, v))
        return primary, signed, signer

    def intents(self, body):
        self.posted.append(body)
        canned = self.answer.pop(body["action"], None)
        if canned:
            return canned
        primary, msg, signer = self._verify(body)
        owner = msg["user"]
        if primary in ("OpenPosition", "Close"):
            key = next((k for (o, k), exp in self.expiry.items() if o == owner and exp > time.time()), None)
            if signer != key:
                return 403, json.dumps({"code": "unauthorized_intent"})
        elif signer != owner:
            return 403, json.dumps({"code": "unauthorized_intent"})
        if primary == "RegisterSessionKey":
            if not self.flows:
                return 409, json.dumps({"code": "admission_rejected", "reason": "noDeposit"})
            self.expiry[(owner, msg["key"])] = int(msg["expiry"])
        elif primary == "OpenPosition":
            margin = int(msg["size"])
            if margin > self.balance:
                return 409, json.dumps({"code": "admission_rejected", "reason": "funding"})
            self.balance -= margin
            pid = self.next_id
            self.next_id += 1
            inst = int(msg["instrumentId"])
            symbol = "BTC" if inst == 0 else "ETH"
            self.positions[pid] = (inst, int(float(self.mids[symbol]) * 10), margin, int(msg["leverage"]),
                                   int(time.time()), msg["isLong"] in (True, "true"))
        elif primary == "Close":
            ids = [int(i) for i in msg["positionIds"]]
            if not all(i in self.positions for i in ids):
                return 409, json.dumps({"code": "admission_rejected", "reason": "noOpenPositions"})
            for i in ids:
                inst, entry, margin, lev, opened, is_long = self.positions.pop(i)
                mid = float(self.mids["BTC" if inst == 0 else "ETH"])
                move = (mid * 10 - entry) / entry * (1 if is_long else -1)
                pnl = max(int(margin * lev * move), -margin)
                self.balance += margin + pnl
                if pnl < 0:
                    self.paper["balance"] += -pnl * 100
                self.trades.insert(0, {"positionId": str(i), "symbol": "BTC" if inst == 0 else "ETH", "isLong": is_long,
                                       "kind": "Closed", "marginRaw": str(margin), "userPaidFeeRaw": "0",
                                       "adjustedPnlRaw": str(pnl), "priceScaleRaw": "10", "entryPriceRaw": str(entry),
                                       "exitPriceRaw": str(int(mid * 10)), "leverage": lev,
                                       "paperMintedRaw": str(-pnl * 100 if pnl < 0 else 0),
                                       "openedAtMs": opened * 1000, "timestampMs": int(time.time() * 1000)})
        elif primary == "Stake":
            amount = int(msg["amount"])
            self.paper["balance"] -= amount
            self.paper["staked"] += amount
        elif primary == "WithdrawToCore":
            amount = int(msg["amount"]) * 10 ** 12
            if amount > self.balance:
                return 409, json.dumps({"code": "admission_rejected", "reason": "funding"})
            self.balance -= amount
            self.flows.insert(0, {"kind": "Withdrawal", "amountRaw": str(amount), "withdrawalStatus": "submitted",
                                  "timestampMs": int(time.time() * 1000), "txHash": "0xw%d" % len(self.flows)})
            self.funding["items"].append({"status": "submitted"})
        intent = "0x" + "ab" * 32
        return 201, json.dumps({"intentId": intent, "action": body["action"], "state": "queued"})

    # -- the chain ----------------------------------------------------------------------
    def eth_call(self, to, data):
        to, s8, args = to.lower(), data[2:10], data[10:]
        a0 = "0x" + args[24:64] if len(args) >= 64 else None

        def string(text):
            raw = text.encode().hex()
            return word(32) + word(len(text)) + raw.ljust(64, "0")
        if s8 == sel("sessionKeyManager()"):
            return addr_word(MANAGER)
        if s8 == sel("authorizedCaller()"):
            return addr_word(EXCHANGE)
        if s8 == sel("DOMAIN_SEPARATOR()"):
            name = pt.PAPER_DOMAIN_NAME if to == STAKING else pt.DOMAIN_NAME
            contract = STAKING if to == STAKING else EXCHANGE
            return s.domain_separator(pt._domain(name, contract)).hex()
        if s8 == sel("exchange()"):
            return addr_word(EXCHANGE)
        if s8 == sel("symbol()"):
            return string("PAPER")
        if s8 == sel("balances(address)"):
            return word(self.balance)
        if s8 == sel("getUserOpenPositionIds(address)"):
            ids = sorted(self.positions)
            return word(32) + word(len(ids)) + "".join(word(i) for i in ids)
        if s8 == sel("positions(uint256)"):
            inst, entry, margin, lev, opened, is_long = self.positions[int(args[:64], 16)]
            return word(0) + word(inst) + word(entry) + word(margin) + word(lev) + word(opened) + word(1 if is_long else 0)
        if s8 == sel("nonces(address)"):
            return word(self.paper_nonce if to == STAKING else self.session_nonce)
        if s8 == sel("isNonceUsed(address,uint256)"):
            return word(0)
        if s8 == sel("sessionKeys(address,address)"):
            key = "0x" + args[64 + 24:128]
            return word(self.expiry.get((a0, key), 0))
        if s8 == sel("balanceOf(address)"):
            return word(self.paper["balance"])
        if s8 == sel("stakedBalance(address)"):
            return word(self.paper["staked"])
        if s8 == sel("pendingReward(address)"):
            return word(self.paper["pending"])
        if s8 == sel("totalSupply()"):
            return word(self.paper_supply)
        if s8 == sel("totalStaked()"):
            return word(max(self.paper["staked"], 1))
        raise AssertionError(f"no fake for eth_call {s8} on {to}")

    # -- the transport the helper calls ---------------------------------------------------
    def http(self, url, body=None, headers=None, timeout=None):
        self.calls.append((url, body))
        if url == pt.RPC:
            call = body["params"][0]
            return 200, json.dumps({"jsonrpc": "2.0", "id": 1, "result": "0x" + self.eth_call(call["to"], call["data"])})
        if url == pt.HL_INFO:
            kind = body["type"]
            if kind == "allMids":
                return 200, json.dumps(self.mids)
            if kind == "l2Book":
                book = self.books.get(body["coin"])
                if book is None:
                    mid = float(self.mids[body["coin"]])
                    book = (mid - 1, mid + 1)
                return 200, json.dumps({"levels": [[{"px": str(book[0])}] if book[0] else [],
                                                   [{"px": str(book[1])}] if book[1] else []]})
            if kind == "spotClearinghouseState":
                return 200, json.dumps({"balances": [{"coin": "USDC", "total": str(self.pending_deposit)}]})
            if kind == "clearinghouseState":
                return 200, json.dumps({"withdrawable": "0"})
            if kind == "userRole":
                return 200, json.dumps({"role": "user"})
        path = url[len(pt.API):]
        if path == "/intents":
            return self.intents(body)
        if path == "/funding/deposits/check":
            return 200, json.dumps({"proxy": PROXY})
        if path == "/state/trading":
            return 200, json.dumps({"tradingPaused": False, "minimumTradeSizeRaw": str(10 * WAD),
                                    "minimumOpenNotionalRaw": str(self.min_position * WAD),
                                    "winFeeRateRaw": str(2 * 10 ** 16),
                                    "intakeControls": [1, str(1000 * WAD), []],
                                    "instruments": [instrument(0, "BTC"), instrument(1, "ETH")]})
        if path.startswith("/query/accounts/"):
            kind = path.split("/")[4].split("?")[0]
            if kind in ("cashflows", "trades") and "limit=75" not in path:
                return 400, json.dumps({"error": "path and query must contain only this route's parameters"})
            if kind == "funding":
                return 200, json.dumps(self.funding)
            if kind == "cashflows":
                return 200, json.dumps({"items": self.flows})
            if kind == "trades":
                return 200, json.dumps({"items": self.trades})
        if path.startswith("/queue-rank/accounts/"):
            return 200, json.dumps({"entries": [{"intentId": i} for i in self.queue]})
        raise AssertionError(f"no fake for {url}")


class FakeButler:
    """Butler's own commands: the signer, the owner's locale, cards (signed at once by the owner's key
    when `auto`), the ledger, the wallet list and `acp trade`."""

    def __init__(self, owner_key=OWNER_KEY, scope="main", auto=True, locale="en"):
        self.key, self.scope, self.auto, self.locale = owner_key, scope, auto, locale
        self.calls = []
        self.ledger = {}
        self.base_usdc = 0.0
        self.trade_answer = {"status": "accepted"}

    def __call__(self, argv, timeout=60):
        self.calls.append(argv)
        if argv[:2] == ["bevo-wallet", "signer"]:
            return {"signerWallet": s.address_of(self.key), "walletScope": self.scope,
                    "approval": "auto" if self.auto else "card"}
        if argv[:2] == ["bevo-read", "me"]:
            return {"user": {"locale": self.locale}}
        if argv[:2] == ["bevo-wallet", "sign-typed-data"]:
            if not self.auto or "--auto-execute" not in argv:
                return {"status": "manual_signing_required"}
            typed = json.loads(argv[argv.index("--data") + 1])
            return {"status": "signed", "signature": sign_typed(typed, self.key)}
        if argv[:2] == ["bevo-read", "request"]:
            return self.ledger.get(argv[2], {})
        if argv[:2] == ["bevo-wallet", "list"]:
            return {"wallets": [{"address": s.address_of(self.key), "walletId": "w1", "status": "active",
                                 "balances": [{"symbol": "USDC", "chainId": 8453, "amount": str(self.base_usdc)}]}]}
        if argv[:2] == ["acp", "trade"]:
            key = argv[argv.index("--idempotency-key") + 1]
            self.ledger[key] = {"state": "executed", "updatedAt": time.time()}
            return dict(self.trade_answer)
        raise AssertionError(f"no fake for {argv}")


def sign_typed(typed, key):
    primary = typed["primaryType"]
    fields = [(f["name"], f["type"]) for f in typed["types"][primary]]
    digest = s.typed_digest(typed["domain"], primary, fields, typed["message"])
    sig = s.sign_vrs(digest, key)
    return sig["r"] + sig["s"][2:] + "%02x" % int(sig["v"])


class Env:
    """Points the helper at a temporary HOME and the fakes; undone by `close`."""

    def __init__(self, net=None, butler=None, in_duty=False):
        self.tmp = tempfile.TemporaryDirectory()
        self.net, self.butler = net or FakeNet(), butler or FakeButler()
        self.vault = {}
        self.keys = {}
        self.vault_calls = []
        self.syncs = []
        self.saved = {name: getattr(pt, name) for name in
                      ("HOME", "CONFIG_FILE", "LOCK_FILE", "NONCE_FILE", "PAPER_NONCE_FILE", "INTENTS_FILE",
                       "FLOWS_FILE", "DEPOSITS_FILE", "READY_FILE", "STAKE_OFFERS_FILE", "SIGNER_FILE", "SCRATCH_DIR", "_http", "_butler",
                       "_vault", "refresh_platforms", "IN_DUTY", "ON_MAIN", "LAND_WAIT_S", "LAND_POLL_S")}
        home = self.tmp.name
        pt.HOME = home
        for name, file in (("CONFIG_FILE", "config-v2.json"), ("LOCK_FILE", ".lock"), ("NONCE_FILE", "nonce.json"),
                           ("PAPER_NONCE_FILE", "paper-nonce.json"), ("INTENTS_FILE", "intents.json"),
                           ("FLOWS_FILE", "flows.json"), ("DEPOSITS_FILE", "deposit-addresses.json"),
                           ("READY_FILE", "ready.json"), ("STAKE_OFFERS_FILE", "stake-offers.json"),
                           ("SIGNER_FILE", "signer.json")):
            setattr(pt, name, os.path.join(home, file))
        pt.SCRATCH_DIR = home
        pt._http = self.net.http
        pt._butler = self.butler
        pt._vault = self.fake_vault
        pt.refresh_platforms = lambda owner: self.syncs.append(owner)
        pt.IN_DUTY = in_duty
        pt.ON_MAIN = False
        pt.LAND_WAIT_S = 0
        pt.LAND_POLL_S = 0
        pt._SIGNER.clear()
        pt._SESSIONS.clear()
        pt._LANG.clear()

    def fake_vault(self, cmd, owner, *args, send=None):
        self.vault_calls.append((cmd, owner, args))
        keys = self.keys.setdefault(owner, {})
        address = args[args.index("--address") + 1] if "--address" in args else None
        if cmd == "read":
            known = owner in self.vault or bool(keys)
            return {"ok": True, "session": dict(self.vault.get(owner, {})), "state": "ok" if known else "not_found",
                    "keys": [s.checksum(k) for k in keys]}
        if cmd == "keygen":
            key = s.new_key()
            keys[s.address_of(key)] = key
            return {"ok": True, "address": s.checksum(s.address_of(key))}
        if cmd == "sign":
            if address not in keys:
                raise pt.Refused("Butler's vault could not be used (vault_not_found: no such key). Nothing was done")
            typed = json.loads(send)
            return {"ok": True, "signature": sign_typed(typed, keys[address]), "address": address}
        if cmd == "dropkey":
            keys.pop(address, None)
            return {"ok": True}
        if cmd == "set":
            patch = json.loads(send)
            if "key" in patch:
                raise pt.Refused("Butler's vault could not be used (vault_forbidden: a value never carries a key)")
            cur = dict(self.vault.get(owner, {}))
            for k, v in patch.items():
                if v is None:
                    cur.pop(k, None)
                else:
                    cur[k] = v
            self.vault[owner] = cur
            return {"ok": True}
        raise AssertionError(cmd)

    def close(self):
        for name, value in self.saved.items():
            setattr(pt, name, value)
        pt._SIGNER.clear()
        pt._SESSIONS.clear()
        pt._LANG.clear()
        self.tmp.cleanup()


def register(env, owner=OWNER):
    """A session key in the vault, registered at the fake Papertrade for 30 days."""
    key = s.new_key()
    env.vault[owner] = {"address": s.address_of(key), "createdAt": 1}
    env.keys.setdefault(owner, {})[s.address_of(key)] = key
    env.net.expiry[(owner, s.address_of(key))] = int(time.time()) + 30 * 86400
    return key
