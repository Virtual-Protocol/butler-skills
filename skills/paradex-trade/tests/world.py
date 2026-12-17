"""An offline world for the skill: Paradex's REST API, Layerswap, the chains' RPCs and Butler's own
commands (`acp`, `bevo-read`, `bevo-wallet`), faked. Paradex checks every Stark signature it is sent
against the key it holds, as the real one does."""
import base64
import contextlib
import pathlib
import sys
import io
import json
import os
import secrets
import subprocess
import tempfile
import types
import unittest
import urllib.error
import urllib.parse
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import fake_vault  # noqa: E402
import market  # noqa: E402
import paradex  # noqa: E402
import quote  # noqa: E402
import rail  # noqa: E402
import stark  # noqa: E402

def new_key(order=rail.N):
    """A fresh private key for one test run, so no key is ever committed."""
    return secrets.randbelow(order - 1) + 1


OWNER_KEY = new_key()
OWNER = rail.address_of(OWNER_KEY)
OTHER_KEY = new_key()
#: Made up: nobody's Paradex account.
ACCOUNT = "0x2a11ce00000000000000000000000000000000000000000000000000000b0b5"
TRADE_KEY = new_key(stark.N)
TRADE_PUB = stark.hex_felt(stark.public_key(TRADE_KEY))
CHAIN = "PRIVATE_SN_PARACLEAR_MAINNET"
PUT = "ETH-USD-25DEC26-1350-P"
CALL = "ETH-USD-25DEC26-1600-C"
PARACLEAR = "0x3ca9388f8d4e04adecbd7b06b9b24a33030a593522248a7bddd87afc0b61a0c"
L2_USDC = "0x07348407ebad690fec0cc8597e87dc16ef7b269a655ff72587dafff83d462be2"
LS_DEPOSIT = "0x054f9b75ee180fa479952f1e1f9fafec28ac3c3302d304c77d2ac93cb93734b7"
LS_EVM = "0x2fc617e933a52713247ce25730f6695920b3befe"
NODE = "https://rpc.api.prod.paradex.trade/rpc/v0_10"


def jwt_of(name, exp=4102444800):
    claims = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return "h.%s.%s" % (claims, name)


def spec(name):
    parts = name.split("-")
    return {"symbol": name, "asset_kind": "OPTION", "base_currency": parts[0], "trading_mode": "STANDARD",
            "option_type": "PUT" if parts[4] == "P" else "CALL", "strike_price": parts[3].replace("_", "."),
            "expiry_at": market.parse(name)["expirySec"] * 1000, "order_size_increment": "0.1", "price_tick_size": "0.1",
            "min_notional": "20", "price_bands_width": "0.4",
            "fee_config": {"interactive_fee": {"taker_fee": {"fee": "0", "fee_cap": "0.125"}},
                           "api_fee": {"taker_fee": {"fee": "0.0001", "fee_cap": "0.125"}}}}


class HTTPError(urllib.error.HTTPError):
    def __init__(self, url, code, body):
        super().__init__(url, code, "err", {}, io.BytesIO(json.dumps(body).encode()))


def server_hash(tx):
    """The v3 INVOKE hash of `--tx`'s fields, as the server computes it: the account's multicall calldata
    built from the calls, every field read as a felt."""
    calldata = [len(tx["calls"])]
    for call in tx["calls"]:
        data = [int(v, 0) for v in call["calldata"]]
        calldata += [int(call["to"], 16), int(call["selector"], 16), len(data)] + data
    bounds = {k: (int(b["max_amount"], 0), int(b["max_price_per_unit"], 0)) for k, b in tx["resourceBounds"].items()}
    return "0x%064x" % stark.invoke_v3_hash(tx["sender"], calldata, int(tx["nonce"], 0), stark.felt(tx["chainId"]),
                                            bounds, tip=int(tx["tip"], 0))


def raw_sign(key, digest):
    """EIP-191 over a hash's 32 bytes, as the server signs a Starknet transaction's hash."""
    return rail.sign_digest(key, rail.keccak256(b"\x19Ethereum Signed Message:\n32" + bytes.fromhex(digest[2:])))


class World:
    def __init__(self, exists=True, usdc="1000", positions=(), orders=(), summary=None, fill=None,
                 base_usdc=500, cash=900, free_collateral=None):
        self.exists = exists
        self.usdc = usdc
        self.positions = list(positions)
        self.orders = list(orders)
        self.summary = summary or {"mark_price": "50", "underlying_price": "1500", "bid": "45", "ask": "52",
                                   "bid_iv": "0.8", "ask_iv": "0.9", "mark_iv": "0.85"}
        self.fill = fill
        self.balances = {8453: base_usdc}
        self.cash = cash
        self.free_collateral = free_collateral
        self.subkeys, self.placed, self.deleted, self.http, self.filed, self.cards = {}, [], [], [], [], {}
        self.order_error = None
        self.swaps, self.invokes = {}, []
        self.ls_calls = None
        self.trades = []
        #: Option fills the account lists (`/v1/fills?asset_kind=OPTION`), and settlement prices by market.
        self.option_fills, self.settlements = [], {}
        #: The owner's app language, as `bevo-read me` answers it.
        self.locale = "en"
        #: How `acp wallet sign-starknet-invoke` is answered: None, the server computes the hash and signs;
        #: "old_runtime", a runtime that hands it to the plain CLI; "old_server", a server that reads it as a
        #: transaction with no `to`; "wrong_hash", a server whose hash is not the skill's.
        self.starknet_answer = None
        #: The hash the server computed for each Starknet card, by its key.
        self.starknet_hashes = {}
        self.reading_refused = []
        #: Butler's wallet rows (`bevo-wallet list`); a runtime that does not know `--wallet` on a signature.
        self.wallets, self.wallet_option_unknown = [], False
        #: What `bevo-wallet signer` answers in a duty; None, the read fails.
        self.signer = {"signerWallet": OWNER, "walletScope": "main"}
        #: The wallet whose sign-in Paradex takes (`/v2/auth`), and the keys a duty signs with at once.
        self.auth_wallet, self.hands_free = OWNER, {}

    # --- Butler's commands
    def run(self, argv, **kw):
        argv = list(argv)
        if argv[:2] == ["bevo-read", "me"]:
            body = {"user": {"agentWalletAddress": OWNER.lower(), "locale": self.locale}}
        elif argv[:3] == ["acp", "wallet", "sign-message"] and self.flag(argv, "--message").startswith("0x"):
            body = {"ok": False, "status": "refused", "code": "SIGN_MESSAGE_REFUSED", "httpStatus": 403}
            return subprocess.CompletedProcess(argv, 2, stdout=json.dumps(body), stderr="")
        elif argv[:2] == ["bevo-wallet", "signer"]:
            if self.signer is None:
                return subprocess.CompletedProcess(argv, 4, stdout="", stderr="could not reach Butler")
            body = self.signer
        elif argv[:2] == ["bevo-wallet", "list"]:
            body = {"wallets": self.wallets}
        elif self.wallet_option_unknown and "--wallet" in argv and (
                argv[:3] in (["acp", "wallet", "sign-message"], ["acp", "wallet", "sign-starknet-invoke"])
                or argv[:2] == ["bevo-wallet", "sign-typed-data"]):
            self.reading_refused.append(argv)
            body = {"status": "refused", "ok": False, "code": "VALIDATION_ERROR", "error": "unknown option: --wallet"}
            return subprocess.CompletedProcess(argv, 1, stdout=json.dumps(body), stderr="")
        elif argv[:3] == ["acp", "wallet", "sign-starknet-invoke"]:
            return self.starknet_invoke(argv)
        elif argv[:3] == ["acp", "wallet", "sign-message"] or argv[:2] in (["bevo-wallet", "sign-typed-data"],
                                                                          ["bevo-wallet", "send-transaction"]):
            self.filed.append(argv)
            key = self.hands_free.get("--auto-execute" in argv)
            if key is not None and argv[:2] != ["bevo-wallet", "send-transaction"]:
                message = self.flag(argv, "--message") if "--message" in argv else ""
                self.sign(argv, key=key, raw=message.startswith("0x"))
                body = {"status": "signed", **self.cards[self.flag(argv, "--idempotency-key")]["approvalOutcome"]}
            else:
                body = {"status": "manual_signing_required", "approvalId": len(self.filed)}
        elif argv[:2] == ["bevo-read", "request"]:
            body = self.cards.get(argv[2], {"state": "manual", "approvalStatus": "pending"})
            if body.get("state") == "not_found":
                return subprocess.CompletedProcess(argv, 1, stdout=json.dumps(body), stderr="")
        elif argv[:2] == ["acp", "trade"]:
            if float(self.flag(argv, "--amount-in")) > self.cash:
                body = {"status": "refused", "ok": False, "code": "INSUFFICIENT_BALANCE", "error": "Trade failed "
                        "(INSUFFICIENT_BALANCE): Cash $%.2f across every source can't cover this trade." % self.cash}
                return subprocess.CompletedProcess(argv, 1, stdout=json.dumps(body), stderr="")
            if "--dry-run" in argv:
                body = {"summary": "You receive ~%s USDC (min %s)" % (argv[argv.index("--amount-in") + 1],
                                                                       argv[argv.index("--amount-in") + 1])}
            else:
                self.trades.append(argv)
                body = {"status": "pending_approval", "approvalId": 99}
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")

    def starknet_invoke(self, argv):
        """The server's `starknetInvoke`: the hash computed from the fields, then a card or, for a running
        duty, the signature at once (read back as the request's own answer, as the server serves it)."""
        if self.starknet_answer == "old_runtime":
            return subprocess.CompletedProcess(argv, 1, stdout="",
                                               stderr="error: unknown command 'sign-starknet-invoke'\n")
        if self.starknet_answer == "old_server":
            body = {"status": "refused", "ok": False, "code": "VALIDATION_ERROR", "httpStatus": 400,
                    "error": "to: Required"}
            return subprocess.CompletedProcess(argv, 1, stdout=json.dumps(body), stderr="")
        self.filed.append(argv)
        key = self.flag(argv, "--idempotency-key")
        digest = "0x" + "11" * 32 if self.starknet_answer == "wrong_hash" else server_hash(
            json.loads(self.flag(argv, "--tx")))
        self.starknet_hashes[key] = digest
        signer = self.hands_free.get("--auto-execute" in argv)
        if signer is None:
            body = {"status": "manual_signing_required", "approvalId": len(self.filed), "hash": digest}
        else:
            body = {"status": "signed", "signature": raw_sign(signer, digest), "hash": digest, "idempotencyKey": key}
            self.cards[key] = {"state": "executed", "approvalOutcome": None, "response": body}
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(body), stderr="")

    def flag(self, argv, name):
        return argv[argv.index(name) + 1]

    def filed_kind(self, kind):
        out = []
        for a in self.filed:
            if kind == "sign-message" and a[:3] == ["acp", "wallet", "sign-message"]:
                out.append(a)
            elif kind == "starknet" and a[:3] == ["acp", "wallet", "sign-starknet-invoke"]:
                out.append(a)
            elif kind == "approval" and a[:2] == ["bevo-wallet", "sign-typed-data"]:
                out.append(a)
            elif kind == "send" and a[:2] == ["bevo-wallet", "send-transaction"]:
                out.append(a)
        return out

    def card(self, kind="approval"):
        return self.filed_kind(kind)[-1]

    def sign(self, argv=None, key=OWNER_KEY, edit=None, raw=False):
        """The owner signs the last filed card (or `argv`)."""
        argv = argv or self.filed[-1]
        if argv[:3] == ["acp", "wallet", "sign-starknet-invoke"]:
            digest = self.starknet_hashes[self.flag(argv, "--idempotency-key")]
            self.cards[self.flag(argv, "--idempotency-key")] = {
                "state": "manual", "approvalStatus": "confirmed",
                "approvalOutcome": {"signature": raw_sign(key, digest), "hash": digest}}
            return
        if argv[:3] == ["acp", "wallet", "sign-message"]:
            message = self.flag(argv, "--message")
            signature = (rail.sign_digest(key, rail.keccak256(b"\x19Ethereum Signed Message:\n32" +
                                                             bytes.fromhex(message[2:])))
                         if raw else rail.sign_message(key, message))
        elif argv[:2] == ["bevo-wallet", "send-transaction"]:
            signature = "0x"
        else:
            typed = json.loads(self.flag(argv, "--data"))
            if edit:
                edit(typed)
            signature = rail.sign_digest(key, rail.approval_digest(typed))
        self.cards[self.flag(argv, "--idempotency-key")] = {
            "state": "manual", "approvalStatus": "confirmed", "approvalOutcome": {"signature": signature}}

    def sign_all(self, kind="sign-message"):
        for argv in self.filed_kind(kind):
            if self.flag(argv, "--idempotency-key") not in self.cards:
                self.sign(argv)

    # --- the network
    def urlopen(self, request, timeout=None):
        url = urllib.parse.urlsplit(request.full_url)
        method = request.get_method()
        body = json.loads(request.data) if request.data else None
        headers = {k.lower(): v for k, v in request.header_items()}
        query = dict(urllib.parse.parse_qsl(url.query))
        self.http.append((method, url.netloc + url.path, query, body, headers))
        if url.netloc == "api.prod.paradex.trade":
            answer = self.paradex(method, url.path, query, body, headers)
        elif url.netloc == "api.layerswap.io":
            answer = {"data": self.layerswap(method, url.path, query, body)}
        elif request.full_url == NODE:
            answer = self.starknet(body)
        else:
            answer = self.evm(url.netloc, body)
        if isinstance(answer, tuple):
            raise HTTPError(request.full_url, answer[0], answer[1])
        return io.BytesIO(json.dumps(answer).encode())

    def calls(self, method, path):
        return [(q, b, h) for m, p, q, b, h in self.http if m == method and p.endswith(path)]

    def jwt_ok(self, headers):
        auth = headers.get("authorization", "")
        return auth.startswith("Bearer ")

    def paradex(self, method, path, query, body, headers):
        if path == "/v1/system/config":
            return {"starknet_chain_id": CHAIN, "l1_chain_id": "1", "starknet_fullnode_rpc_url": NODE,
                    "paraclear_address": PARACLEAR, "paraclear_decimals": 8,
                    "bridged_tokens": [{"symbol": "USDC", "decimals": 6, "l2_token_address": L2_USDC}]}
        if path == "/v1/onboarding":
            return {"address": ACCOUNT, "exists": self.exists}
        if path == "/v2/onboarding":
            self.exists = True
            return {}
        if path == "/v2/auth":
            message = base64.b64decode(headers["paradex-siwe-message"]).decode()
            if not rail.signed_by(self.auth_wallet, message, {"signature": headers["paradex-evm-signature"]}):
                return (401, {"error": "INVALID_SIGNATURE", "message": "bad"})
            return {"jwt_token": jwt_of("owner")}
        if path == "/v1/account/keys/subkeys" and method == "POST":
            self.subkeys[body["public_key"]] = body
            return {}
        if path.startswith("/v1/auth/"):
            pub = path.split("/")[3]
            if pub not in self.subkeys:
                return (401, {"error": "INVALID_SUBKEY", "message": "unknown key"})
            r, s = json.loads(headers["paradex-starknet-signature"])
            digest = stark.auth_hash(CHAIN, int(headers["paradex-timestamp"]),
                                     int(headers["paradex-signature-expiration"]), headers["paradex-starknet-account"])
            if not stark.verify(digest, int(r), int(s), int(pub, 16)):
                return (401, {"error": "INVALID_SIGNATURE", "message": "bad"})
            return {"jwt_token": jwt_of("subkey-" + query.get("token_usage", "plain"))}
        if path == "/v1/markets":
            return {"results": [spec(query["market"])]}
        if path == "/v1/markets/settlement-price":
            if query["market"] not in self.settlements:
                return (404, {"error": "MARKET_NOT_SETTLED", "message": "not settled"})
            return {"symbol": query["market"], "underlying_twap_price": self.settlements[query["market"]],
                    "expiry_at": market.parse(query["market"])["expirySec"] * 1000}
        if path == "/v1/markets/summary":
            return {"results": [{"symbol": query["market"], **self.summary}]}
        if not self.jwt_ok(headers):
            return (401, {"error": "UNAUTHORIZED_ERROR", "message": "no token"})
        if path == "/v1/balance":
            return {"results": [{"token": "USDC", "size": self.usdc}]}
        if path == "/v1/positions":
            return {"results": self.positions}
        if path == "/v1/account":
            return {"free_collateral": self.free_collateral if self.free_collateral is not None else self.usdc,
                    "account_value": self.usdc}
        if path == "/v1/orders" and method == "GET":
            return {"results": self.orders}
        if path == "/v1/orders" and method == "POST":
            if self.order_error:
                return self.order_error
            r, s = json.loads(body["signature"])
            digest = stark.order_hash(CHAIN, body["signature_timestamp"], body["market"], body["side"], body["size"],
                                      body["price"], ACCOUNT)
            if not any(stark.verify(digest, int(r), int(s), int(k, 16)) for k in self.subkeys):
                return (400, {"error": "INVALID_SIGNATURE", "message": "order signature"})
            self.placed.append(body)
            return {"id": "o-%d" % len(self.placed)}
        if path.startswith("/v1/orders/") and method == "GET":
            oid = path.split("/")[3]
            for o in self.orders:
                if o["id"] == oid:
                    return o
            body = self.placed[int(oid.split("-")[1]) - 1]
            fill = self.fill(body) if callable(self.fill) else self.fill
            if fill is None:
                fill = {"filled": body["size"], "price": body["price"]}
            if body["instruction"] != "IOC" and fill.get("resting"):
                return {"id": oid, "status": "OPEN", "size": body["size"], "remaining_size": body["size"]}
            remaining = float(body["size"]) - float(fill["filled"])
            return {"id": oid, "status": "CLOSED", "size": body["size"], "remaining_size": str(remaining),
                    "avg_fill_price": fill["price"], "cancel_reason": fill.get("reason")}
        if path.startswith("/v1/orders/") and method == "DELETE":
            self.deleted.append(path.split("/")[3])
            return {}
        if path == "/v1/fills" and query.get("asset_kind") == "OPTION":
            if callable(self.option_fills):
                return self.option_fills(query)
            return {"results": self.option_fills, "next": None}
        if path == "/v1/fills":
            out = []
            for i, b in enumerate(self.placed):
                fill = self.fill(b) if callable(self.fill) else self.fill
                fill = fill or {"filled": b["size"], "price": b["price"]}
                if float(fill["filled"]) > 0:
                    out.append({"order_id": "o-%d" % (i + 1), "size": str(fill["filled"]), "price": str(fill["price"]),
                                "fee": str(fill.get("fee", "0"))})
            return {"results": out}
        if path == "/v1/account/paradigm/enable":
            return {"status": "ENABLED"} if headers["authorization"].endswith("owner") else (403, {"error": "FORBIDDEN"})
        raise AssertionError((method, path))

    def layerswap(self, method, path, query, body):
        if path.endswith("/limits"):
            return {"min_amount": 0.02, "max_amount": 951}
        if path.endswith("/swaps") and method == "POST":
            sid = "sw-%d" % (len(self.swaps) + 1)
            self.swaps[sid] = {"body": body, "status": "user_transfer_pending"}
            amount = body["amount"]
            if body["source_network"] == "PARADEX_MAINNET":
                calls = self.ls_calls or [
                    {"contractAddress": PARACLEAR, "entrypoint": "withdraw",
                     "calldata": [L2_USDC, str(int(round(amount * 10 ** 8)))]},
                    {"contractAddress": L2_USDC, "entrypoint": "transfer",
                     "calldata": [LS_DEPOSIT, {"low": str(int(round(amount * 10 ** 6))), "high": "0"}]},
                    {"contractAddress": "0x06d937aed05d3b6bda64b93a1a20f5d363c95870da5510599c2022038037edc8",
                     "entrypoint": "watch", "calldata": ["20724887"]}]
                action = {"to_address": LS_DEPOSIT, "call_data": json.dumps(calls)}
            else:
                chain, contract = {
                    "BASE_MAINNET": ("8453", "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"),
                    "ARBITRUM_MAINNET": ("42161", "0xaf88d065e77c8cc2239327c5edb3a432268e5831")}[body["source_network"]]
                action = self.ls_calls or {
                    "type": "manual_transfer", "to_address": LS_EVM, "amount": amount, "call_data": None,
                    "amount_in_base_units": str(int(round(amount * 10 ** 6))),
                    "token": {"symbol": "USDC", "contract": contract, "decimals": 6},
                    "network": {"name": body["source_network"], "chain_id": chain}}
            return {"swap": {"id": sid, "status": "user_transfer_pending",
                             "destination_address": body["destination_address"]}, "deposit_actions": [action],
                    "quote": {"total_fee": 0.0075, "receive_amount": amount - 0.0075}}
        if "/swaps/" in path:
            swap = self.swaps[path.split("/")[-1]]
            out = {"id": path.split("/")[-1], "status": swap["status"]}
            if swap["status"] == "completed":
                out["transactions"] = [{"type": "output", "transaction_hash": "0xpay",
                                        "amount": swap["body"]["amount"] - 0.0075}]
            return {"swap": out}
        raise AssertionError(path)

    def starknet(self, body):
        method, params = body["method"], body["params"]
        if method == "starknet_getNonce":
            return {"result": "0x7"}
        if method == "starknet_estimateFee":
            return {"result": [{"l1_gas_consumed": "0x0", "l1_gas_price": "0x3b9aca00", "l2_gas_consumed": "0x81b320",
                                "l2_gas_price": "0x61a8", "l1_data_gas_consumed": "0x1c0", "l1_data_gas_price": "0x186a0",
                                "overall_fee": "0x1"}]}
        if method == "starknet_addInvokeTransaction":
            self.invokes.append(params["invoke_transaction"])
            for swap in self.swaps.values():
                if swap["body"]["source_network"] == "PARADEX_MAINNET":
                    swap["status"] = "completed"
            return {"result": {"transaction_hash": "0xabc"}}
        if method == "starknet_getTransactionReceipt":
            return {"result": {"execution_status": "SUCCEEDED", "finality_status": "ACCEPTED_ON_L2"}}
        raise AssertionError(method)

    def evm(self, host, body):
        chain = 8453 if "base" in host else 42161
        return {"result": "0x%064x" % int(self.balances[chain] * 10 ** 6)}


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vault = fake_vault.install(self)
        self.synced = []
        patches = [mock.patch.object(rail, "STATE_DIR", self.tmp.name), mock.patch("time.sleep", lambda s: None),
                   mock.patch.object(rail, "watch", lambda out, key: out),
                   mock.patch.object(rail, "AUTO_EXECUTE", False), mock.patch.object(rail, "IN_DUTY", False),
                   mock.patch.dict(rail.WALLET, {"override": None}), mock.patch.dict(rail._JWTS, clear=True),
                   mock.patch.dict(rail._CONFIG, clear=True), mock.patch.dict(quote._CACHE, clear=True),
                   mock.patch.dict(rail._LANG, clear=True)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def keyed(self, world):
        """The owner set up earlier: the trading key in the vault, registered at Paradex."""
        self.vault.put(OWNER, {"key": hex(TRADE_KEY), "publicKey": TRADE_PUB, "account": ACCOUNT,
                               "registeredAt": 1})
        world.subkeys[TRADE_PUB] = {"name": "butler-skill"}

    def run_cli(self, world, *argv, butler=False):
        out, err = io.StringIO(), io.StringIO()
        fake = types.SimpleNamespace(run=world.run, TimeoutExpired=subprocess.TimeoutExpired,
                                     DEVNULL=subprocess.DEVNULL, Popen=lambda argv, **kw: self.synced.append(argv))
        which = (lambda name: "/bin/" + name) if butler else (lambda name: None)
        rail._JWTS.clear()
        rail._CONFIG.clear()
        with mock.patch.object(rail, "subprocess", fake), mock.patch("urllib.request.urlopen", world.urlopen), \
                mock.patch.object(rail.shutil, "which", which), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = paradex.main(list(argv))
            except SystemExit as exc:
                code = exc.code
        text = out.getvalue()
        return code, (json.loads(text) if text.strip() else None), err.getvalue()


def rows_of(argv):
    typed = json.loads(argv[argv.index("--data") + 1])
    return {"Action": typed["message"]["summary"], **json.loads(argv[argv.index("--reading") + 1])}


def long_put(size="0.5", side="SHORT", name=PUT, price="40"):
    return {"market": name, "side": side, "size": size, "status": "OPEN", "average_entry_price": price}
