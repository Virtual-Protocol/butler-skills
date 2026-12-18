#!/usr/bin/env python3
"""Papertrade helper for the papertrade-xyz skill: session key, cards, intents and reads.

Stdlib only. The Papertrade account belongs to the wallet in play: the owner's own wallet in a
chat, a duty's own wallet in that duty. That wallet signs through Butler only for Papertrade's own
owner steps: registering the session key, a withdrawal, and PAPER staking. Opens and closes are
signed by the session key, made and kept in Butler's vault (the venue credential
`papertrade.<wallet>`), which signs with it through `vault.mjs` beside this file. No key ever
reaches this process: only its address and its signatures.

Nothing changes at Papertrade on the helper's own say. Every action first prints typed data for the
wallet to sign: an approval card in a chat, signed at once in a duty whose wallet signs by itself.
`confirm` carries it out, and only with that wallet's signature over exactly what was prepared.

Exit 0: one JSON object on stdout, `"ok": true` first. Exit 1: refused or unreachable,
`{"ok": false, "error": {...}}` on stdout and one line `error: ...` on stderr. Exit 2: bad command
line.
"""

import argparse
import fcntl
import json
import math
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal, InvalidOperation

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import papertrade_sign as s  # noqa: E402

API = os.environ.get("PAPERTRADE_API") or "https://exchange.papertrade.xyz"
RPC = os.environ.get("PAPERTRADE_RPC") or "https://rpc.hyperliquid.xyz/evm"
HL_INFO = os.environ.get("PAPERTRADE_HL_INFO") or "https://api.hyperliquid.xyz/info"
HOME = os.environ.get("PAPERTRADE_HOME") or os.path.join(os.path.expanduser("~"), ".papertrade")
# Not 1.x's config.json: a 1.x helper still running in a duty rewrites that one without PAPER staking.
CONFIG_FILE = os.path.join(HOME, "config-v2.json")
LOCK_FILE = os.path.join(HOME, ".lock")
NONCE_FILE = os.path.join(HOME, "nonce.json")
PAPER_NONCE_FILE = os.path.join(HOME, "paper-nonce.json")
INTENTS_FILE = os.path.join(HOME, "intents.json")
FLOWS_FILE = os.path.join(HOME, "flows.json")
DEPOSITS_FILE = os.path.join(HOME, "deposit-addresses.json")
READY_FILE = os.path.join(HOME, "ready.json")
# Where 1.x kept the session key. Read once to move it into the vault; never written again.
VAULT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vault.mjs")
SCRATCH_DIR = "/tmp"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/130.0.0.0 Safari/537.36")
HTTP_TIMEOUT = 20

CHAIN_ID = 999
DOMAIN_NAME = "String"  # Papertrade's EIP-712 domain name really is "String"
DOMAIN_VERSION = "1"
PAPER_DOMAIN_NAME = "PaperStaking"
# Papertrade's contracts as its app named them on 2026-12-04. Each run checks them on-chain and
# reads the app again only when the check fails: the portfolio sync starts from an empty HOME.
PINNED = {"exchange": "0x6cd5661646289fb6e65ea5c032310fded797d0a2",
          "paperStaking": "0xaad6c7b0cc3014fc80ffedae0ed7ce5967b0f016",
          "paperToken": "0xe40f17915daa230324030003a197cdaef2261c0e"}
CONFIG_TTL = 86400

SESSION_TTL = 30 * 86400
# Renewal needs the wallet's signature, so it is asked for a day ahead: a close must never be the
# first thing to find the key expired.
RENEW_BEFORE = 86400
INTENT_TTL = 3600
WAD = 10 ** 18
USDC = 10 ** 6
# Papertrade sweeps a deposit address into the account once it holds this much in all.
SWEEP_MIN = 10
# Hyperliquid's fee to open a new HyperCore account, paid by a deposit address's first arrival.
ACTIVATION_FEE = 1
# Relay's Base -> Hyperliquid fee is not quoted to us; this is the margin kept above it.
BRIDGE_BUFFER = 1
# The trading bot's own floor for a deposit into Hyperliquid.
BOT_MIN_DEPOSIT = 5
MIN_WITHDRAW = 10
CLOSE_MAX_IDS = 12
LAND_WAIT_S = 30
LAND_POLL_S = 3
ZERO_ADDRESS = "0x" + "0" * 40

TYPES = {
    "RegisterSessionKey": [("user", "address"), ("key", "address"), ("expiry", "uint64"),
                           ("feeAddress", "address"), ("nonce", "uint256"), ("deadline", "uint64")],
    "OpenPosition": [("user", "address"), ("instrumentId", "uint32"), ("isLong", "bool"),
                     ("size", "uint128"), ("leverage", "uint32"), ("useDebt", "bool"),
                     ("nonce", "uint256"), ("deadline", "uint64")],
    "Close": [("user", "address"), ("positionIds", "uint256[]"), ("nonce", "uint256"), ("deadline", "uint64")],
    "WithdrawToCore": [("user", "address"), ("amount", "uint256"), ("nonce", "uint256"), ("deadline", "uint64")],
    "Stake": [("user", "address"), ("amount", "uint256"), ("nonce", "uint256"), ("deadline", "uint64")],
    "Unstake": [("user", "address"), ("amount", "uint256"), ("nonce", "uint256"), ("deadline", "uint64")],
    "Claim": [("user", "address"), ("nonce", "uint256"), ("deadline", "uint64")],
}
# Staking intents are signed against the PaperStaking contract, under its own domain.
PAPER_ACTIONS = {"Stake": "paperStake", "Unstake": "paperUnstake", "Claim": "paperClaim"}
WALLET_ACTIONS = {"RegisterSessionKey": "registerSessionKey", "WithdrawToCore": "withdrawToCore", **PAPER_ACTIONS}

INSTRUMENT_FIELDS = [
    "id", "symbol", "assetIndex", "priceScale", "active", "paused", "terminal", "retired", "closeOnly",
    "frozenBid", "frozenAsk", "pausedAt", "rateMultiplier", "positionMultiplier", "maxLeverage",
    "maxPositionNotional", "bustBuffer", "baseRate", "referenceNotional", "longOi", "shortOi", "longCap", "shortCap",
]

IN_DUTY = os.environ.get("BEVO_SESSION_ID", "").startswith("agent:main:bevo:duty:")
# A duty with no wallet of its own signs as the owner's main wallet (`walletScope: "main"`).
ON_MAIN = False

# The skill's own approval card, as ondo-perps files it: Butler titles it
# "{VENUE} asks: {summary}". The contract is 16 zero bytes and then "Pptr": no contract can be
# deployed there, and only this helper ever checks the signature.
APPROVAL_TTL = 1800
APPROVAL_CHAIN = 8453
VENUE = "papertrade.xyz"
APPROVAL_DOMAIN = {"name": VENUE, "version": "1", "chainId": APPROVAL_CHAIN}
APPROVAL_ADDRESS = "0x" + "0" * 32 + "50707472"
APPROVAL_TYPE = "VenueAction"
APPROVAL_ACTION_FIELDS = {
    "open": ("market", "side", "margin", "leverage", "position", "risk"),
    "close": ("markets", "positions"),
    "open_pair": ("market", "margin", "leverage", "position", "risk"),
}
APPROVAL_BINDING = (("key", "string"), ("detailsHash", "bytes32"), ("deadline", "uint64"))


class Refused(Exception):
    pass


NEEDS_SETUP = ("Butler has no session key registered for this wallet's Papertrade account: run `setup` (one "
               "card for the owner). Nothing was done")
NEEDS_DEPOSIT = ("Papertrade takes no session key before an account's first deposit: run `deposit` first. "
                 "Nothing was done")
VAULT_PENDING = ("Butler's vault is waiting to be restored from the owner's phone, so the Papertrade session key "
                 "cannot be read yet. Nothing was done; try again once the vault is back")


# ---- files --------------------------------------------------------------------------

def _read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _write_private(path, obj):
    os.makedirs(HOME, mode=0o700, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(obj, f)
    os.replace(tmp, path)


class _Locked:
    """One writer at a time across processes: a chat and a duty on the same wallet share the
    helper's state, and two cards must never take the same nonce."""

    def __enter__(self):
        os.makedirs(HOME, mode=0o700, exist_ok=True)
        self.fd = os.open(LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(self.fd, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        os.close(self.fd)


def _scratch(kind, obj):
    """Each build gets its own file, so two conversations building at once never file each other's card."""
    path = os.path.join(SCRATCH_DIR, f"pt-{secrets.token_hex(4)}-{kind}.json")
    with open(path, "w") as f:
        json.dump(obj, f)
    return path


def _keep(path, value, now, keep_s):
    """Read-modify-write one of the helper's small state files: `value(book)` changes the dict,
    and entries whose `at` is older than `keep_s` are dropped."""
    with _Locked():
        book = _read_json(path)
        book = {k: v for k, v in (book or {}).items()
                if isinstance(v, dict) and now - float(v.get("at") or 0) < keep_s}
        out = value(book)
        _write_private(path, book)
    return out


# ---- Butler -------------------------------------------------------------------------

def _butler(argv, timeout=60):
    """One of Butler's own commands, answered as the last JSON object it prints."""
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                             env={**os.environ, "BUTLER_OUTPUT": "json"})
    except FileNotFoundError:
        raise Refused(f"this butler has no `{argv[0]}` command; nothing was done")
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Refused(f"`{argv[0]}` did not answer ({e}); nothing is known from it")
    reply = _last_json(res.stdout or "")
    if reply is not None:
        return reply
    return {"_stderr": (res.stderr or "").strip()[-300:]}


def _last_json(text):
    starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
    for at in reversed([i for i in starts if text.startswith("{", i)]):
        try:
            reply = json.loads(text[at:])
        except ValueError:
            continue
        if isinstance(reply, dict):
            return reply
    return None


_SIGNER = []
SIGNER_FILE = os.path.join(HOME, "signer.json")
SIGNER_TTL = 600


def _signer():
    """Which wallet signs here. A chat always signs as the owner's main wallet, so its answer is kept
    for ten minutes; a duty's is read every time, since its own wallet is bound only when it starts."""
    if not _SIGNER:
        slot = f'{os.environ.get("BEVO_SESSION_KEY") or os.environ.get("BEVO_SESSION_ID") or ""}|' \
               f'{os.environ.get("BEVO_API_URL") or ""}'
        kept = None if IN_DUTY else _read_json(SIGNER_FILE)
        if isinstance(kept, dict) and kept.get("slot") == slot and time.time() - kept.get("at", 0) < SIGNER_TTL:
            _SIGNER.append(kept["answer"])
        else:
            got = _butler(["bevo-wallet", "signer", "--json"])
            if not IN_DUTY and got.get("walletScope") == "main" and re.fullmatch(r"0x[0-9a-fA-F]{40}",
                                                                                str(got.get("signerWallet") or "")):
                _write_private(SIGNER_FILE, {"slot": slot, "at": time.time(), "answer": got})
            _SIGNER.append(got)
    return _SIGNER[0]


def _owner(value):
    """The wallet in play, which the Papertrade account belongs to."""
    global ON_MAIN
    if value is None or IN_DUTY:
        signer = str(_signer().get("signerWallet") or "")
        ON_MAIN = IN_DUTY and _signer().get("walletScope") == "main"
        if not re.fullmatch(r"0x[0-9a-fA-F]{40}", signer):
            raise Refused("could not read which wallet signs here from `bevo-wallet signer`; pass --owner <wallet>")
        if value and value.lower() != signer.lower():
            raise Refused(f"this duty signs with its own wallet {signer}, not {value}: leave --owner out. "
                          "Nothing was done")
        value = signer
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", value):
        raise Refused("--owner must be the wallet's 0x address")
    return value.lower()


_LANG = []


def _owner_lang():
    if not _LANG:
        try:
            got = _butler(["bevo-read", "me"], timeout=15)
        except Refused:
            got = {}
        user = got.get("user") if isinstance(got.get("user"), dict) else {}
        locale = str(user.get("locale") or "").lower()
        _LANG.append(next((lang for lang in SUMMARY if locale == lang or locale.startswith(lang + "-")), "en"))
    return _LANG[0]


HUB_NAME = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) or "papertrade-xyz"


def refresh_platforms(owner):
    """Re-read this venue into the owner's Platforms tab now, in the background. Best effort: the
    hourly sync still covers a miss."""
    try:
        subprocess.Popen(["bevo-platforms", "sync", "--venue", HUB_NAME, "--wallet", s.checksum(owner)],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


# ---- the session key, in Butler's vault ---------------------------------------------

VAULT_REFUSALS = {
    "signer_missing": "this butler has no vault to keep the Papertrade session key in; the skill cannot run here",
    "signer_outdated": "this butler's image cannot sign with a key kept in its vault; it must be redeployed before "
                       "this skill can run",
}


def _vault(cmd, owner, *args, send=None):
    r, w = os.pipe()
    with os.fdopen(r) as answer:
        try:
            res = subprocess.run(["node", VAULT_SCRIPT, cmd, "--owner", owner, "--fd", str(w), *args],
                                 input=send or "", capture_output=True, text=True, timeout=90, pass_fds=(w,))
        except FileNotFoundError:
            raise Refused("this butler has no `node` command; Butler's vault cannot be reached")
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Refused(f"Butler's vault did not answer ({e}); nothing was done")
        finally:
            os.close(w)
        text = answer.read()
    try:
        reply = json.loads(text)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise Refused(f"Butler's vault did not answer ({res.stderr.strip()[-200:] or 'no reply'}); nothing was done")
    if not reply.get("ok"):
        code = str(reply.get("code") or "no answer")
        raise Refused(VAULT_REFUSALS.get(code) or
                      f"Butler's vault could not be used ({code}: {reply.get('error')}). Nothing was done")
    return reply


_SESSIONS = {}
ADDRESS_RE = r"0x[0-9a-f]{40}"


def _session(owner):
    """The session key Butler's vault keeps for this wallet: {address, createdAt, keys} once there is
    one, else {keys}. `keys` are the addresses of every key the vault holds for the wallet; `address`
    is set only when the vault still holds that key. A key an older version kept in the vault value
    is lifted into the vault's own keys by the vault itself, under the same address, so a key the
    wallet already registered keeps working with no new card."""
    if owner not in _SESSIONS:
        got = _vault("read", owner)
        session = got.get("session") if isinstance(got.get("session"), dict) else {}
        keys = [str(k).lower() for k in got.get("keys") or [] if re.fullmatch(ADDRESS_RE, str(k).lower())]
        address = str(session.get("address") or "").lower()
        out = {"keys": keys}
        if address in keys:
            out.update(address=address, createdAt=session.get("createdAt"))
        elif got.get("state") == "pending":
            raise Refused(VAULT_PENDING)
        _SESSIONS[owner] = out
    return _SESSIONS[owner]


def _duty_flag():
    return ["--duty"] if IN_DUTY and not ON_MAIN else []


def _new_session(owner):
    """A new session key, made in the vault and saved before anything is signed for it. Never while
    one exists: each one registered counts against Papertrade's limit and cannot be cancelled from
    here. Keys a stopped setup left behind are dropped once the new one is saved."""
    held = _session(owner)
    if held.get("address"):
        return held
    made = str(_vault("keygen", owner, *_duty_flag()).get("address") or "").lower()
    if not re.fullmatch(ADDRESS_RE, made):
        raise Refused("Butler's vault made no session key; nothing was done")
    _vault("set", owner, *_duty_flag(), send=json.dumps({"address": made, "createdAt": int(time.time()),
                                                          "migrated": None}))
    _SESSIONS.pop(owner, None)
    stored = _session(owner)
    if stored.get("address") != made:
        raise Refused("Butler's vault kept a different session key than the one just made; run `setup` again")
    for old in held.get("keys") or []:
        if old != made:
            try:
                _vault("dropkey", owner, "--address", old)
            except Refused:
                pass
    _SESSIONS.pop(owner, None)
    return _session(owner)


def _session_sign(owner, address, typed, digest):
    got = _vault("sign", owner, "--address", address, "--typed", send=json.dumps(typed))
    signature = str(got.get("signature") or "")
    try:
        vrs = s.split(signature)
        signer = s.recover(digest, signature)
    except ValueError:
        signer = None
    if signer != address:
        raise Refused("the session key's signature did not recover to it; nothing was sent")
    return vrs


# ---- HTTP and chain reads -------------------------------------------------------------

def _http(url, body=None, headers=None, timeout=None):
    data = None if body is None else json.dumps(body).encode()
    h = {"Accept": "application/json", "User-Agent": UA}
    if body is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout or HTTP_TIMEOUT) as res:
            return res.status, res.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except (urllib.error.URLError, OSError) as e:
        raise Refused(f"cannot reach {url.split('/')[2]} ({getattr(e, 'reason', e)}); nothing is known")


def api_get(path):
    status, text = _http(API + path)
    if status != 200:
        raise Refused(f"Papertrade answered {status} to GET {path.split('?')[0]}")
    try:
        return json.loads(text)
    except ValueError:
        raise Refused(f"Papertrade's answer to GET {path.split('?')[0]} is not JSON")


def eth_call(to, data):
    status, text = _http(RPC, {"jsonrpc": "2.0", "id": 1, "method": "eth_call",
                               "params": [{"to": to, "data": data}, "latest"]})
    try:
        reply = json.loads(text) if status == 200 else {}
    except ValueError:
        reply = {}
    if not isinstance(reply.get("result"), str):
        raise Refused(f"HyperEVM read failed: {reply.get('error') or status}")
    return reply["result"][2:]


def _words(hexdata):
    return [hexdata[i:i + 64] for i in range(0, len(hexdata), 64)]


def _addr_word(w):
    return "0x" + w[-40:]


def _sel(sig):
    return "0x" + s.keccak(sig.encode())[:4].hex()


def _arg(address):
    return "0" * 24 + address[2:].lower()


def _uint(to, sig, *args):
    return int(eth_call(to, _sel(sig) + "".join(args))[:64] or "0", 16)


def _abi_string(hexdata):
    w = _words(hexdata)
    try:
        return bytes.fromhex("".join(w[2:]))[:int(w[1], 16)].decode()
    except (IndexError, ValueError):
        return ""


def _mids():
    status, text = _http(HL_INFO, {"type": "allMids"})
    try:
        return json.loads(text) if status == 200 else {}
    except ValueError:
        return {}


def _hl_info(kind, user, timeout=None):
    status, text = _http(HL_INFO, {"type": kind, "user": user}, timeout=timeout)
    if status != 200:
        raise Refused(f"Hyperliquid did not answer ({status}); cannot read the deposit address")
    return json.loads(text)


# ---- config: Papertrade's contracts, checked on-chain -----------------------------------

def _domain(name, contract):
    return {"name": name, "version": DOMAIN_VERSION, "chainId": CHAIN_ID, "verifyingContract": contract}


def _exchange_checks(exchange):
    """The session-key manager, when the chain agrees this Exchange is Papertrade's; else None."""
    try:
        manager = _addr_word(eth_call(exchange, _sel("sessionKeyManager()")))
        if _addr_word(eth_call(manager, _sel("authorizedCaller()"))) != exchange:
            return None
        if eth_call(manager, _sel("DOMAIN_SEPARATOR()")) != s.domain_separator(_domain(DOMAIN_NAME, exchange)).hex():
            return None
    except Refused:
        raise
    return manager


def _paper_checks(exchange, staking, token):
    """PAPER's addresses, checked like the Exchange's. A failure here is kept as `paperProblem`
    rather than raised: staking must never stop a trade or a close."""
    if not staking or not token:
        return {"paperStaking": None, "paperToken": None,
                "paperProblem": "could not find PAPER staking's address; staking is unavailable"}
    if _addr_word(eth_call(staking, _sel("exchange()"))) != exchange:
        problem = "on-chain check failed: PAPER staking does not point back to this Exchange"
    elif eth_call(staking, _sel("DOMAIN_SEPARATOR()")) != s.domain_separator(_domain(PAPER_DOMAIN_NAME, staking)).hex():
        problem = "on-chain check failed: PAPER staking's signing domain does not match; Papertrade changed it"
    elif _abi_string(eth_call(token, _sel("symbol()"))) != "PAPER":
        problem = "on-chain check failed: the PAPER token address is not PAPER"
    else:
        return {"paperStaking": staking, "paperToken": token, "paperProblem": None}
    return {"paperStaking": None, "paperToken": None, "paperProblem": problem}


def _scrape():
    """Papertrade's contract addresses from its own app's code."""
    nav = {"Accept": "text/html", "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "none"}
    status, html = _http(API + "/trade", headers=nav)
    if status != 200:
        raise Refused(f"Papertrade's app answered {status}; cannot read its contract addresses")
    paths = sorted(set(re.findall(r'/assets/[A-Za-z0-9_.-]+\.js', html)),
                   key=lambda p: ("deployment" not in p, "instruments" not in p, p))
    for path in paths:
        status, js = _http(API + path)
        found = re.search(r'contracts:\{exchange:`(0x[0-9a-fA-F]{40})`', js) if status == 200 else None
        if not found:
            continue
        # The block nests objects (exchangeNext:{...}), so PAPER's addresses are looked for after it,
        # not inside the first pair of braces.
        rest = js[found.end():found.end() + 4000]
        staking = re.search(r'paperStaking:`(0x[0-9a-fA-F]{40})`', rest)
        token = re.search(r'[{,]paper:`(0x[0-9a-fA-F]{40})`', rest)
        return {"exchange": found.group(1).lower(), "paperStaking": staking and staking.group(1).lower(),
                "paperToken": token and token.group(1).lower()}
    raise Refused("could not find the Exchange address in Papertrade's app")


def config(paper=True, refresh=False):
    """Papertrade's contracts: the pinned ones when the chain still agrees, else read from its app
    and checked the same way. Kept for a day. A failure means Papertrade changed its contracts."""
    cached = None if refresh else _read_json(CONFIG_FILE)
    fresh = isinstance(cached, dict) and cached.get("verifiedAt", 0) > time.time() - CONFIG_TTL
    if fresh and (not paper or "paperProblem" in cached):
        return cached
    found = PINNED
    if fresh and cached.get("exchange") == PINNED["exchange"] and cached.get("sessionKeyManager"):
        manager = cached["sessionKeyManager"]
    else:
        manager = _exchange_checks(found["exchange"])
    if manager is None:
        found = _scrape()
        manager = _exchange_checks(found["exchange"])
        if manager is None:
            raise Refused("on-chain check failed: the session-key manager does not match Papertrade's Exchange; "
                          "Papertrade changed its contracts")
    cfg = {"exchange": found["exchange"], "sessionKeyManager": manager, "chainId": CHAIN_ID,
           "verifiedAt": int(time.time())}
    if paper:
        cfg.update(_paper_checks(found["exchange"], found.get("paperStaking"), found.get("paperToken")))
        if cfg["paperProblem"] and found is PINNED:
            try:
                again = _scrape()
                if again["exchange"] == found["exchange"]:
                    cfg.update(_paper_checks(again["exchange"], again.get("paperStaking"), again.get("paperToken")))
            except Refused:
                pass
    try:
        _write_private(CONFIG_FILE, cfg)
    except OSError:
        pass
    return cfg


def _intent_domain(cfg, primary):
    if primary in PAPER_ACTIONS:
        if not cfg.get("paperStaking"):
            raise Refused(cfg.get("paperProblem") or "PAPER staking is not configured")
        return _domain(PAPER_DOMAIN_NAME, cfg["paperStaking"])
    return _domain(DOMAIN_NAME, cfg["exchange"])


def intent_digest(cfg, primary, message):
    return s.typed_digest(_intent_domain(cfg, primary), primary, TYPES[primary], message)


def wire(primary, message):
    out = {}
    for name, kind in TYPES[primary]:
        v = message[name]
        if kind.endswith("[]"):
            out[name] = [str(int(x)) for x in v]
        elif kind.startswith("uint"):
            out[name] = str(int(v))
        elif kind == "address":
            out[name] = v.lower()
        else:
            out[name] = v
    return out


def intent_id(digest, signer):
    return "0x" + s.keccak(s.keccak(b"papertrade:intent-id:v2") + digest + bytes.fromhex(signer[2:])).hex()


def _types(primary, fields):
    return {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                             {"name": "chainId", "type": "uint256"}, {"name": "verifyingContract", "type": "address"}],
            primary: [{"name": n, "type": t} for n, t in fields]}


# ---- nonces -------------------------------------------------------------------------

def _session_nonce(cfg, owner):
    """The next nonce for the session-key manager: past the last one it used (`nonces`) and past the
    last one handed out here, so two intents built before the first lands never share one."""
    onchain = _uint(cfg["sessionKeyManager"], "nonces(address)", _arg(owner))

    def take(book):
        n = max(onchain, int((book.get(owner) or {}).get("n") or 0) + 1)
        book[owner] = {"n": str(n), "at": time.time()}
        return n
    return _keep(NONCE_FILE, take, time.time(), 90 * 86400)


def _paper_nonce(cfg, owner):
    """PaperStaking keeps its own nonces, apart from the session key's: one past the highest it has
    used, and past the last one handed out here."""
    with _Locked():
        last = _read_json(PAPER_NONCE_FILE) or {}
        n = max(_uint(cfg["paperStaking"], "nonces(address)", _arg(owner)), int(last.get(owner, 0)) + 1)
        for n in range(n, n + 8):
            used = eth_call(cfg["paperStaking"], _sel("isNonceUsed(address,uint256)") + _arg(owner) + "%064x" % n)
            if int(used[:64], 16) == 0:
                _write_private(PAPER_NONCE_FILE, {**last, owner: str(n)})
                return n
    raise Refused("PAPER staking has no free nonce near this account's last one; nothing was built")


# ---- numbers --------------------------------------------------------------------------

def D(value, what="a number"):
    try:
        d = Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, ValueError):
        raise Refused(f"{what} is not a number: {value}")
    if not d.is_finite():
        raise Refused(f"{what} is not a number: {value}")
    return d


def _positive(text, what):
    d = D(text, what)
    if d <= 0:
        raise Refused(f"{what} must be more than 0")
    return d


def _usdc_text(micro):
    """Every digit of a USDC amount: `:g` keeps six, so 12,345.67 read as 12345.7 on a card."""
    return f"{micro / USDC:,.6f}".rstrip("0").rstrip(".")


def _money(x):
    return f"${x:,.2f}"


def _paper(raw):
    return raw // 10 ** 12 / 10 ** 6


def _paper_text(raw):
    """In integers: PAPER's supply runs to billions, past where a float keeps six decimals, and a card
    must say exactly what is signed (to six decimals, rounded down)."""
    whole, frac = divmod(raw // 10 ** 12, 10 ** 6)
    return f"{whole:,}" + (f".{frac:06d}".rstrip("0") if frac else "")


def _usd_down(raw):
    """Rewards carry 18 decimals; rounded down, a figure said to the owner is never more than a claim pays."""
    return raw // (WAD // USDC) / USDC


def _usd_text(usd):
    return f"{usd:,.2f}" if usd >= 0.01 else f"{usd:g}"


def _utc(ms):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(ms) // 1000))


def _utc_date(ts):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(int(ts)))


def _left(seconds):
    if seconds >= 2 * 86400:
        return f"{seconds // 86400} days"
    if seconds >= 7200:
        return f"{seconds // 3600} hours"
    return f"{max(seconds, 0) // 60} minutes"


def _held(seconds):
    seconds = max(0, int(seconds))
    if seconds < 120:
        return f"{seconds} seconds"
    if seconds < 7200:
        return f"{seconds // 60} minutes"
    if seconds < 172800:
        return f"{seconds // 3600} hours"
    return f"{seconds // 86400} days"


# ---- reads ----------------------------------------------------------------------------

def markets(mids=None):
    state = api_get("/state/trading")
    mids = _mids() if mids is None else mids
    out = []
    for row in state.get("instruments", []):
        m = dict(zip(INSTRUMENT_FIELDS, row))
        mid = float(mids.get(m["symbol"], 0) or 0)

        def room(cap, oi):
            # Papertrade caps open interest per side, in coins, not dollars; room is priced at the mid.
            return round((int(m[cap]) - int(m[oi])) / WAD * mid, 2) if mid else None
        out.append({
            "id": m["id"], "symbol": m["symbol"],
            "openable": bool(m["active"] and not m["paused"]), "closeOnly": bool(m["closeOnly"]),
            "maxLeverage": m["maxLeverage"], "maxPositionUsd": int(m["maxPositionNotional"]) / WAD,
            "priceScale": int(m["priceScale"]), "markPrice": mid or None,
            "longRoomUsd": room("longCap", "longOi"), "shortRoomUsd": room("shortCap", "shortOi"),
        })
    return {"tradingPaused": state.get("tradingPaused"), "minMarginUsd": int(state["minimumTradeSizeRaw"]) / WAD,
            "minPositionUsd": int(state["minimumOpenNotionalRaw"]) / WAD,
            "winFeeRate": int(state["winFeeRateRaw"]) / WAD if state.get("winFeeRateRaw") else None,
            "intakeControls": state.get("intakeControls") or [], "markets": out}


def deposit_state(owner, fee=True):
    """The wallet's deposit address, the USDC already waiting there uncredited (it counts toward the
    next sweep), and whether its HyperCore account still needs opening."""
    status, text = _http(API + "/funding/deposits/check", {"user": owner})
    try:
        proxy = json.loads(text).get("proxy") if status == 200 else None
    except (ValueError, AttributeError):
        proxy = None
    if not proxy or not re.fullmatch(r"0x[0-9a-fA-F]{40}", str(proxy)):
        raise Refused(f"Papertrade did not give a deposit address ({status}); nothing to deposit to")
    out = {"depositAddress": proxy.lower(), "pendingUsd": _pending_at(proxy)}
    if fee:
        opened = _hl_info("userRole", proxy).get("role") not in (None, "missing")
        out["activationFeeUsd"] = 0 if opened else ACTIVATION_FEE
    return out


def _pending_at(proxy, timeout=None):
    spot = sum(float(b.get("total") or 0)
               for b in _hl_info("spotClearinghouseState", proxy, timeout).get("balances", [])
               if b.get("coin") == "USDC")
    perp = float(_hl_info("clearinghouseState", proxy, timeout).get("withdrawable") or 0)
    return round(spot + perp, 6)


def _issued(owner, address):
    try:
        with _Locked():
            book = _read_json(DEPOSITS_FILE)
            book = book if isinstance(book, dict) else {}
            book[owner] = {"address": address, "at": time.time()}
            _write_private(DEPOSITS_FILE, book)
    except OSError as e:
        raise Refused(f"cannot record the deposit address this wallet was given ({e}); nothing is deposited "
                      "until it can be recorded") from None


def _deposit_issued(owner):
    if owner in (_read_json(DEPOSITS_FILE) or {}):
        return True
    flows = (_read_json(FLOWS_FILE) or {}).get(owner) or {}
    return bool((flows.get("expect") or {}).get("deposit"))


def never_used(owner):
    if _deposit_issued(owner):
        return False, None
    rows = api_get(f"/query/accounts/{owner}/cashflows?limit=75").get("items")
    if not isinstance(rows, list):
        raise Refused("Papertrade's cashflows answer has no items")
    if rows:
        return False, rows
    cached = _read_json(CONFIG_FILE)
    exchange = (cached.get("exchange") if isinstance(cached, dict) else None) or PINNED["exchange"]
    if _uint(exchange, "balances(address)", _arg(owner)):
        return False, rows
    return True, rows


def holdings(owner, cfg=None, mk=None, mids=None):
    """What the wallet holds at Papertrade now, read from the Exchange contract: the free balance in
    USDC's 6 decimals (rounded down, so a full withdrawal never asks for dust more than is there) and
    the open positions priced at Hyperliquid's mid. Public reads only: no key, no vault."""
    cfg = cfg or config(paper=False)
    ex = cfg["exchange"]
    balance = _uint(ex, "balances(address)", _arg(owner))
    ids_hex = _words(eth_call(ex, _sel("getUserOpenPositionIds(address)") + _arg(owner)))
    ids = [int(w, 16) for w in ids_hex[2:2 + int(ids_hex[1], 16)]] if len(ids_hex) > 1 else []
    if ids:
        mids = _mids() if mids is None else mids
        mk = mk or {m["id"]: m for m in markets(mids)["markets"]}
    positions = []
    for pid in ids:
        w = _words(eth_call(ex, _sel("positions(uint256)") + "%064x" % pid))
        inst, entry_raw, margin, lev, opened = (int(w[1], 16), int(w[2], 16), int(w[3], 16), int(w[4], 16),
                                                int(w[5], 16))
        is_long = int(w[6], 16) == 1
        m = mk.get(inst, {})
        entry = entry_raw / m.get("priceScale", 1)
        notional = margin * lev / WAD
        mid = float(mids.get(m.get("symbol", ""), 0) or 0)
        move = ((mid - entry) / entry if is_long else (entry - mid) / entry) if mid and entry else None
        positions.append({
            "id": str(pid), "market": m.get("symbol", str(inst)), "side": "long" if is_long else "short",
            "marginUsd": margin / WAD, "leverage": lev, "positionUsd": notional, "entryPrice": entry,
            "markPrice": mid or None, "pnlUsdBeforeFees": round(notional * move, 2) if move is not None else None,
            "wipedOutAtMovePct": round(100 / lev, 3) if lev else None, "openedAt": opened,
        })
    micro = balance // (WAD // USDC)
    return {"availableMicro": micro, "availableUsd": micro / USDC, "positions": positions}


def _ever_funded(owner):
    """Papertrade refuses a key for an account that never had a deposit (`noDeposit`). Any cashflow
    means a deposit came first. An unreadable answer counts as funded: the registration then meets
    Papertrade's own refusal rather than none at all."""
    try:
        return bool(api_get(f"/query/accounts/{owner}/cashflows?limit=75").get("items"))
    except Refused:
        return True


def _session_expiry(cfg, owner, address):
    return _uint(cfg["sessionKeyManager"], "sessionKeys(address,address)", _arg(owner), _arg(address))


def key_status(owner, funded=None, cfg=None):
    """`action` is the one thing to do next: `setup` (no key yet, or none registered or expired),
    `renew` (under a day left: `setup` registers the same key again), `fund-first` (Papertrade takes
    no key before the first deposit) or `ready`."""
    cfg = cfg or config(paper=False)
    k = _session(owner)
    expiry = _session_expiry(cfg, owner, k["address"]) if k.get("address") else 0
    left = expiry - int(time.time())
    if left > 0:
        st = {"key": k["address"], "registered": True, "expiresAt": expiry, "expiresIn": _left(left),
              "action": "ready" if left > RENEW_BEFORE else "renew"}
        if st["action"] == "renew":
            st["todo"] = "The key still works but ends soon: `setup` registers it again (one card)"
        return st
    st = {"key": k.get("address"), "registered": False, **({"expiresAt": expiry} if expiry else {})}
    if not (funded if funded is not None else _ever_funded(owner)):
        return {**st, "action": "fund-first",
                "todo": "Papertrade takes no session key before an account's first deposit: `deposit` first, then "
                        "`setup` once `account` shows it credited"}
    return {**st, "action": "setup",
            "todo": "Opens and closes wait until the wallet registers Butler's session key: `setup` (one card)"}


def _cashflow_rows(owner):
    # The route takes no other limit: anything but 75 answers 400.
    return api_get(f"/query/accounts/{owner}/cashflows?limit=75").get("items", [])


def _flow_row(e):
    recipient = e.get("recipientAmountRaw")
    return {"kind": str(e.get("kind", "")).lower(), "amountUsd": round(int(e["amountRaw"]) / WAD, 6),
            "receivedUsd": round(int(recipient) / WAD, 6) if recipient else None, "route": e.get("route"),
            "status": e.get("withdrawalStatus") or ("credited" if e.get("kind") == "Deposit" else None),
            "at": _utc(e["timestampMs"]), "atMs": int(e["timestampMs"]), "txHash": e.get("txHash")}


def account(owner):
    cfg = config()
    mids = _mids()
    mk = {m["id"]: m for m in markets(mids)["markets"]}
    held = holdings(owner, cfg, mk, mids)
    deposit = deposit_state(owner)
    _issued(owner, deposit["depositAddress"])
    funding = api_get(f"/query/accounts/{owner}/funding")
    try:
        flows = [_flow_row(e) for e in _cashflow_rows(owner)]
    except (Refused, KeyError, ValueError, TypeError):
        flows = None
    # Papertrade's own rule: the 1 USDC activation is charged only to an owner with no HyperCore
    # account who has never withdrawn. Every /funding item is a withdrawal.
    withdrew = any(i.get("status") != "failed" for i in funding.get("items", []))
    fee = 0 if funding.get("coreAccount") or withdrew else ACTIVATION_FEE
    micro = held["availableMicro"]
    available = held["availableUsd"]
    try:
        p = paper_state(owner, cfg)
        paper = {"balance": _paper(p["balance"]), "staked": _paper(p["staked"]), "rewardsUsd": _usd_down(p["pending"])}
    except Refused:
        paper = None
    if flows is not None:
        _flows_seen(owner, flows, held)
    funded = True if available > 0 or held["positions"] or flows else (False if flows == [] else None)
    return {
        "owner": owner, "availableUsd": available, "positions": held["positions"],
        "depositAddress": deposit["depositAddress"], "pendingDepositUsd": deposit["pendingUsd"],
        "hyperCoreAccount": bool(funding.get("coreAccount")),
        "withdrawActivationFeeUsd": fee, "minWithdrawUsd": MIN_WITHDRAW,
        "maxWithdrawUsd": max(0, micro - fee * USDC) / USDC,
        "withdrawNote": _withdraw_note(available, fee),
        "paper": paper,
        "sessionKey": key_status(owner, funded=funded, cfg=cfg),
    }


def _withdraw_note(available, fee):
    """The sentence for an owner whose balance cannot go out: a model reasoning over two numbers
    offered '$9.72 now' against a $10 minimum."""
    if available - fee >= MIN_WITHDRAW:
        return None
    if available <= 0:
        return "There is nothing in your Papertrade account to withdraw."
    need = round(MIN_WITHDRAW + fee - available, 2)
    fee_part = f" plus the one-time {fee:g} USDC fee for a first withdrawal" if fee else ""
    return (f"Nothing can be withdrawn yet: Papertrade's minimum is {MIN_WITHDRAW} USDC{fee_part}, and "
            f"${available:.2f} is available. It needs ${need:g} more, which means a deposit of at least "
            f"{SWEEP_MIN} USDC, the least Papertrade credits.")


HISTORY_MAX = 200


def _pages(owner, kind, limit):
    """Papertrade's own history routes, newest first, 75 a page."""
    items, cursor = [], None
    while len(items) < limit:
        # Papertrade answers 400 unless the query is in its canonical order: cursor, then limit.
        query = {**({"cursor": cursor} if cursor else {}), "limit": "75"}
        reply = api_get(f"/query/accounts/{owner}/{kind}?{urllib.parse.urlencode(query)}")
        items += reply.get("items", [])
        nxt = reply.get("nextCursor")
        if nxt and nxt == cursor:
            # A cursor that repeats would loop for ever; what was read is real but not all of it.
            return items[:limit], True
        if not nxt:
            cursor = None
            break
        cursor = nxt
    return items[:limit], bool(cursor) or len(items) > limit


def history(owner, limit=20):
    """Closed positions with their result, as Papertrade's own table computes it: the adjusted PnL
    less the fee paid, and the whole margin for a liquidation."""
    rows, more = _pages(owner, "trades", max(1, min(limit, HISTORY_MAX)))
    trades, total, fees, wins, losses, liquidated = [], 0, 0, 0, 0, 0
    for e in rows:
        margin, fee = int(e["marginRaw"]), int(e.get("userPaidFeeRaw") or 0)
        is_liq = e.get("kind") == "Liquidated"
        net = -margin if is_liq else int(e.get("adjustedPnlRaw") or 0) - fee
        scale = int(e.get("priceScaleRaw") or 1)
        total, fees = total + net, fees + (0 if is_liq else fee)
        wins, losses, liquidated = wins + (net > 0), losses + (net < 0), liquidated + is_liq
        trades.append({
            "positionId": str(e["positionId"]), "market": e.get("symbol"),
            "side": "long" if e.get("isLong") else "short", "outcome": "liquidated" if is_liq else "closed",
            "marginUsd": margin / WAD, "leverage": e.get("leverage"),
            "positionUsd": round(margin * int(e.get("leverage") or 0) / WAD, 2),
            "entryPrice": int(e["entryPriceRaw"]) / scale, "exitPrice": int(e["exitPriceRaw"]) / scale,
            "pnlUsd": round(net / WAD, 6), "pnlPct": round(net * 100 / margin, 2) if margin else None,
            "feeUsd": round(fee / WAD, 6), "paperMinted": round(int(e.get("paperMintedRaw") or 0) / WAD, 6),
            "openedAt": _utc(e["openedAtMs"]), "closedAt": _utc(e["timestampMs"]),
            "heldFor": _held((int(e["timestampMs"]) - int(e["openedAtMs"])) / 1000), "txHash": e.get("txHash"),
        })
    return {"trades": trades, "more": more, "summary": {
        "count": len(trades), "wins": wins, "losses": losses, "liquidated": liquidated,
        "totalPnlUsd": round(total / WAD, 6), "totalFeesUsd": round(fees / WAD, 6),
        "covers": "these trades only; more exist" if more else "every closed trade"}}


def cashflows(owner, limit=20):
    """Deposits and withdrawals, newest first; a withdrawal is done at `settled`."""
    rows, more = _pages(owner, "cashflows", max(1, min(limit, HISTORY_MAX)))
    out = [_flow_row(e) for e in rows]
    _flows_seen(owner, out, None)
    return {"cashflows": [{k: v for k, v in r.items() if k != "atMs"} for r in out], "more": more}


def intents(owner, intent=None):
    """Papertrade's queue for this wallet. An intent neither queued here nor seen in `account` did not
    go through: nothing moved, and its deadline has passed or it failed."""
    reply = api_get(f"/queue-rank/accounts/{owner}")
    queued = [str(e.get("intentId") or "").lower() for e in reply.get("entries", [])]
    out = {"queued": queued}
    if intent:
        out["intentId"] = intent.lower()
        out["stillQueued"] = intent.lower() in queued
    return out


def intent_by_key(owner, key):
    """What became of the action confirmed under `key`: its intent, and whether it still waits in
    Papertrade's queue."""
    kept = (_read_json(INTENTS_FILE) or {}).get(key)
    if not isinstance(kept, dict) or kept.get("owner") != owner:
        waiting = _read_json(_pending_file(key))
        if isinstance(waiting, dict) and waiting.get("owner") == owner:
            return {"found": False, "waiting": True, "action": waiting.get("do"),
                    "next": "It is prepared and waits for its card: nothing was sent to Papertrade under this key"}
        return {"found": False, "next": "Nothing was sent to Papertrade under this key"}
    out = {"found": True, **{k: kept.get(k) for k in ("action", "intentId", "status")}}
    try:
        out["stillQueued"] = intents(owner, kept.get("intentId"))["stillQueued"]
    except Refused:
        out["stillQueued"] = None
    return out


# ---- quotes -----------------------------------------------------------------------------

def _market(mk, market):
    m = next((x for x in mk["markets"] if x["symbol"].upper() == str(market).upper()), None)
    if not m:
        raise Refused(f"{market} is not a Papertrade market; markets: {', '.join(x['symbol'] for x in mk['markets'])}")
    return m


def _checks(mk, m, margin, leverage):
    if mk["tradingPaused"] or not m["openable"]:
        raise Refused(f"{m['symbol']} is not open for new positions now")
    if margin < mk["minMarginUsd"]:
        raise Refused(f"margin must be at least ${mk['minMarginUsd']:g}")
    if not 1 <= leverage <= m["maxLeverage"]:
        raise Refused(f"leverage must be 1 to {m['maxLeverage']}")
    if margin * leverage < mk["minPositionUsd"]:
        raise Refused(f"margin x leverage must be at least ${mk['minPositionUsd']:g}; "
                      f"${margin:g} needs at least {int(-(-mk['minPositionUsd'] // margin))}x")
    if margin * leverage > m["maxPositionUsd"]:
        raise Refused(f"margin x leverage must be at most ${m['maxPositionUsd']:g}")


def _margin(text):
    margin = float(_positive(text, "--margin"))
    if round(margin, 6) != margin:
        raise Refused("--margin has more decimals than USDC")
    return margin


def _leverage(text):
    try:
        lev = int(str(text))
    except ValueError:
        raise Refused("--leverage is a whole number")
    return lev


def quote(owner, market, side, margin, leverage, with_key=True):
    """Every check an open makes, and the figures to put to the owner. Signs nothing."""
    margin, leverage = _margin(margin), _leverage(leverage)
    mids = _mids()
    mk = markets(mids)
    m = _market(mk, market)
    _checks(mk, m, margin, leverage)
    cfg = config(paper=False)
    held = holdings(owner, cfg, {x["id"]: x for x in mk["markets"]}, mids)
    if margin > held["availableUsd"] + 1e-9:
        raise Refused(f"only ${held['availableUsd']} is available at Papertrade")
    mid = float(mids.get(m["symbol"], 0) or 0)
    move = 100 / leverage
    q = {"market": m["symbol"], "side": side, "marginUsd": margin, "leverage": leverage,
         "positionUsd": round(margin * leverage, 2), "wipedOutAtMovePct": round(move, 3), "markPrice": mid or None,
         "wipedOutNearPrice": (round(mid * (1 - move / 100) if side == "long" else mid * (1 + move / 100), 2)
                               if mid else None),
         "availableUsd": held["availableUsd"],
         "badCase": f"a {move:g}% move against you and the whole ${margin:,.2f} is gone"}
    room = m["longRoomUsd"] if side == "long" else m["shortRoomUsd"]
    if room is not None and room < margin * leverage:
        q["warnings"] = [f"Papertrade has room for about ${max(0.0, room):,.0f} more of {m['symbol']} {side}s, less "
                         f"than this ${margin * leverage:,.0f} position: it would be refused now (openInterest)"]
    if with_key:
        q["sessionKey"] = key_status(owner, funded=True, cfg=cfg)["action"]
    return q, m


# ---- PAPER staking -------------------------------------------------------------------------

def paper_state(owner, cfg=None):
    cfg = cfg or config()
    if not cfg.get("paperStaking"):
        raise Refused(cfg.get("paperProblem") or "PAPER staking is not configured")
    return {"balance": _uint(cfg["paperToken"], "balanceOf(address)", _arg(owner)),
            "staked": _uint(cfg["paperStaking"], "stakedBalance(address)", _arg(owner)),
            "pending": _uint(cfg["paperStaking"], "pendingReward(address)", _arg(owner))}


def _staking_rules():
    """Papertrade's intake controls: [revision, minimum stake (18 decimals), paused actions]."""
    controls = api_get("/state/trading").get("intakeControls") or []
    minimum = int(controls[1]) if len(controls) > 1 else 0
    paused = set(controls[2]) if len(controls) > 2 and isinstance(controls[2], list) else set()
    return minimum, paused


def _staking_notes(p, minimum, paused):
    """What stops each staking action now, as the sentence to say; None when it can run. The checks
    Papertrade makes itself, so a card is never filed only to be refused."""
    if "paperStake" in paused:
        stake = "Papertrade has paused staking for now."
    elif not p["balance"]:
        stake = ("Your wallet holds no PAPER to stake. Papertrade mints PAPER to you when you close a trade at a "
                 "loss or are liquidated.")
    elif p["balance"] < minimum:
        stake = (f"Papertrade's minimum stake is {_paper_text(minimum)} PAPER, and your wallet holds "
                 f"{_paper_text(p['balance'])} PAPER.")
    else:
        stake = None
    if "paperUnstake" in paused:
        unstake = "Papertrade has paused unstaking for now."
    else:
        unstake = None if p["staked"] else "You have no PAPER staked."
    if "paperClaim" in paused:
        claim = "Papertrade has paused reward claims for now."
    elif _usd_down(p["pending"]) <= 0:
        claim = ("You have no staking rewards to claim yet. They arrive as Papertrade distributes trading fees to "
                 "stakers, which it does by itself.")
    else:
        claim = None
    return {"Stake": stake, "Unstake": unstake, "Claim": claim}


def staking(owner):
    cfg = config()
    p = paper_state(owner, cfg)
    total = _uint(cfg["paperStaking"], "totalStaked()")
    minimum, paused = _staking_rules()
    notes = _staking_notes(p, minimum, paused)
    return {"paperBalance": _paper(p["balance"]), "stakedPaper": _paper(p["staked"]),
            "rewardsUsd": _usd_down(p["pending"]),
            "shareOfStakedPct": round(p["staked"] * 100 / total, 4) if total else 0,
            "minimumStakePaper": _paper(minimum),
            "stakeNote": notes["Stake"], "unstakeNote": notes["Unstake"], "claimNote": notes["Claim"]}


def _paper_amount(text, everything, held):
    if everything:
        return held
    try:
        amount = Decimal(str(text).replace(",", ""))
    except InvalidOperation:
        amount = None
    if amount is None or not amount.is_finite() or amount <= 0:
        raise Refused("--amount takes a PAPER amount; --all takes all of it")
    return int(amount * WAD)


# ---- cards: prepare, then confirm ---------------------------------------------------------

def _file_key(key):
    # Butler's ledger takes keys up to 128 characters; a duty's own keys carry its 36-character id.
    if not key or not re.fullmatch(r"[A-Za-z0-9_:.\-]{1,128}", key):
        raise Refused("--key is this errand's key: 1 to 128 letters, digits, `_`, `-`, `:` or `.`")
    return re.sub(r"[^A-Za-z0-9_-]", "_", key)[:64]


def _pending_file(key):
    return os.path.join(HOME, f"pending-{_file_key(key)}-{s.keccak(key.encode()).hex()[:12]}.json")


def _card_answer(action, key, owner, typed, reading, purpose, chain_id, ttl_s):
    typed_file, reading_file = _scratch("typed", typed), _scratch("reading", reading)
    return {"done": False, "needsApproval": True, "action": action, "key": key, "typedDataFile": typed_file,
            "readingFile": reading_file, "purpose": purpose[:140], "chainId": chain_id,
            "expiresInMinutes": ttl_s // 60,
            "card": f'bevo-wallet sign-typed-data --data "$(cat {typed_file})" --chain-id {chain_id} '
                    f'--purpose {shlex.quote(purpose[:140])} --reading "$(cat {reading_file})" '
                    f"--idempotency-key {key}",
            "check": f"bevo-read request {key} --route execute",
            "confirm": f"python3 {os.path.abspath(__file__)} confirm --key {key} --signature <SIGNATURE>",
            "next": "Nothing has happened at Papertrade. Run `card` exactly as given. Once `check` answers "
                    "confirmed, run `confirm` with its approvalOutcome.signature in place of <SIGNATURE>"}


def _not_reused(key):
    if os.path.exists(_pending_file(key)) or key in (_read_json(INTENTS_FILE) or {}):
        raise Refused(f"the key {key} is already used; a new errand takes a new key. Nothing was done")


# The skill's own card, for the opens and closes the session key signs: its title, in each language the
# app speaks. This skill's own reviewed strings, never a model's.
SUMMARY = {
    "en": {"open": "Open {coin} {side} · {margin} margin at {lev}x", "close_one": "Close {coin} {side} #{id}",
           "close_many": "Close {count} positions", "open_pair": "Open {coin} long + short · {margin} each at {lev}x",
           "long": "long", "short": "short"},
    "ko": {"open": "{coin} {side} 진입 · 증거금 {margin} · {lev}배", "close_one": "{coin} {side} 청산 · #{id}",
           "close_many": "포지션 {count}건 청산", "open_pair": "{coin} 롱+숏 진입 · 각 증거금 {margin} · {lev}배",
           "long": "롱", "short": "숏"},
    "zh": {"open": "开{side} {coin} · 保证金 {margin} · {lev}倍", "close_one": "平仓 {coin} {side}仓 · #{id}",
           "close_many": "平仓 {count} 个仓位", "open_pair": "同时开多和空 {coin} · 每边保证金 {margin} · {lev}倍",
           "long": "多", "short": "空"},
}
READING = {
    "en": {"position": "Position", "position_v": "{size} {coin} {side}", "margin": "Your money",
           "margin_v": "{margin} margin", "risk": "Risk", "fee": "Fee",
           "fee_v": "{rate} of a winning close's gain; a loss pays nothing extra",
           "closes": "Closes", "closes_v": "{what}", "returns": "Returns", "returns_v": "what is left of the margin, to your Papertrade balance",
           "purpose_open": "You asked to open a {coin} {side} on Papertrade",
           "purpose_close": "You asked to close Papertrade positions",
           "pair_position_v": "{size} {coin} long and {size} {coin} short", "pair_margin_v": "{margin} margin on each",
           "pair_risk_v": "a {move}% move wipes out one leg's {margin}",
           "purpose_pair": "Your PAPER farm opens a {coin} long and short together on Papertrade"},
    "ko": {"position": "포지션", "position_v": "{coin} {side} {size}", "margin": "내 자금",
           "margin_v": "증거금 {margin}", "risk": "위험", "fee": "수수료",
           "fee_v": "수익 청산 시 수익의 {rate}, 손실 시 추가 비용 없음",
           "closes": "청산 대상", "closes_v": "{what}", "returns": "반환", "returns_v": "남은 증거금은 Papertrade 잔고로 돌아갑니다",
           "purpose_open": "Papertrade에서 {coin} {side} 진입을 요청하셨습니다",
           "purpose_close": "Papertrade 포지션 청산을 요청하셨습니다",
           "pair_position_v": "{coin} 롱 {size}, 숏 {size}", "pair_margin_v": "각 증거금 {margin}",
           "pair_risk_v": "{move}% 움직이면 한쪽 {margin} 전액 손실",
           "purpose_pair": "PAPER 파밍이 Papertrade에서 {coin} 롱과 숏을 함께 진입합니다"},
    "zh": {"position": "仓位", "position_v": "{coin} {side}仓 {size}", "margin": "你的资金",
           "margin_v": "保证金 {margin}", "risk": "风险", "fee": "费用",
           "fee_v": "盈利平仓收取收益的 {rate}，亏损不另收费",
           "closes": "平仓", "closes_v": "{what}", "returns": "返还", "returns_v": "剩余保证金返回你的 Papertrade 余额",
           "purpose_open": "你要求在 Papertrade 开{side} {coin}",
           "purpose_close": "你要求平仓 Papertrade 仓位",
           "pair_position_v": "{coin} 多仓 {size}，空仓 {size}", "pair_margin_v": "每边保证金 {margin}",
           "pair_risk_v": "波动 {move}% 即损失一边全部 {margin}",
           "purpose_pair": "你的 PAPER 挖矿在 Papertrade 同时开 {coin} 多仓和空仓"},
}
RISK = {
    "en": "a {move}% move against you and the whole {margin} is gone",
    "ko": "{move}% 반대로 움직이면 {margin} 전액 손실",
    "zh": "反向波动 {move}% 即损失全部 {margin}",
}


def approval_fields(action):
    if action not in APPROVAL_ACTION_FIELDS:
        raise Refused(f"no approval card is defined for {action}; nothing was done")
    return [("action", "string"), ("summary", "string"), *((n, "string") for n in APPROVAL_ACTION_FIELDS[action]),
            *APPROVAL_BINDING]


def approval_digest(message):
    domain = {**APPROVAL_DOMAIN, "verifyingContract": APPROVAL_ADDRESS}
    fields = approval_fields(message["action"])
    return s.typed_digest(domain, APPROVAL_TYPE, fields, {n: message[n] for n, _ in fields})


def _move_text(leverage):
    return f"{100 / leverage:g}"


def card_fields(action, args, lang):
    """What the card shows, built from the hashed details alone: `confirm` builds them again and
    refuses on any difference."""
    if action == "open":
        margin, lev = float(args["margin"]), int(args["leverage"])
        side = SUMMARY.get(lang, SUMMARY["en"])[args["side"]]
        risk = RISK.get(lang, RISK["en"]).format(move=_move_text(lev), margin=_money(margin))
        return "open", {"market": args["market"], "side": side, "margin": _money(margin), "leverage": f"{lev}x",
                        "position": _money(margin * lev), "risk": risk}
    if action == "open_pair":
        margin, lev = float(args["margin"]), int(args["leverage"])
        risk = READING.get(lang, READING["en"])["pair_risk_v"].format(move=_move_text(lev), margin=_money(margin))
        return "open_pair", {"market": args["market"], "margin": _money(margin), "leverage": f"{lev}x",
                             "position": _money(margin * lev), "risk": risk}
    if action == "close":
        markets_ = sorted({p["market"] for p in args["positions"]})
        ids = ", ".join(f"#{p['id']}" for p in args["positions"])
        return "close", {"markets": ", ".join(markets_), "positions": ids if len(ids) <= 80 else ids[:79] + "…"}
    raise Refused(f"no approval card is defined for {action}; nothing was done")


def card_summary(action, args, lang):
    words = SUMMARY.get(lang, SUMMARY["en"])
    if action == "open":
        text = words["open"].format(coin=args["market"], side=words[args["side"]],
                                    margin=_money(float(args["margin"])), lev=int(args["leverage"]))
    elif action == "open_pair":
        text = words["open_pair"].format(coin=args["market"], margin=_money(float(args["margin"])),
                                         lev=int(args["leverage"]))
    elif len(args["positions"]) == 1:
        p = args["positions"][0]
        text = words["close_one"].format(coin=p["market"], side=words.get(p["side"], p["side"]), id=p["id"])
    else:
        text = words["close_many"].format(count=len(args["positions"]))
    return text if len(text) <= 80 else text[:79] + "…"


def _reading(action, args, lang, win_fee):
    r = READING.get(lang, READING["en"])
    side = SUMMARY.get(lang, SUMMARY["en"])
    if action == "open":
        margin, lev = float(args["margin"]), int(args["leverage"])
        rows = {r["position"]: r["position_v"].format(size=_money(margin * lev), coin=args["market"],
                                                      side=side[args["side"]]),
                r["margin"]: r["margin_v"].format(margin=_money(margin)),
                r["risk"]: RISK.get(lang, RISK["en"]).format(move=_move_text(lev), margin=_money(margin))}
        if win_fee is not None:
            rows[r["fee"]] = r["fee_v"].format(rate=f"{win_fee * 100:g}%")
        purpose = r["purpose_open"].format(coin=args["market"], side=side[args["side"]])
    elif action == "open_pair":
        margin, lev = float(args["margin"]), int(args["leverage"])
        rows = {r["position"]: r["pair_position_v"].format(size=_money(margin * lev), coin=args["market"]),
                r["margin"]: r["pair_margin_v"].format(margin=_money(margin)),
                r["risk"]: r["pair_risk_v"].format(move=_move_text(lev), margin=_money(margin))}
        if win_fee is not None:
            rows[r["fee"]] = r["fee_v"].format(rate=f"{win_fee * 100:g}%")
        purpose = r["purpose_pair"].format(coin=args["market"])
    else:
        what = ", ".join(f"{p['market']} {side.get(p['side'], p['side'])} #{p['id']}" for p in args["positions"])
        rows = {r["closes"]: r["closes_v"].format(what=what), r["returns"]: r["returns_v"]}
        purpose = r["purpose_close"]
    return {k: v if len(v) <= 80 else v[:77] + "..." for k, v in rows.items()}, purpose


def prepare_venue(owner, action, args, key, win_fee=None):
    """The skill's own card for an open or a close. Nothing is sent to Papertrade here: it keeps the
    exact action, so `confirm` carries out only what the card showed."""
    _file_key(key)
    if len(key) > 80:
        raise Refused("an open or close card signs its key, and a card field is at most 80 characters: use a "
                      "shorter --key. Nothing was prepared")
    _not_reused(key)
    lang = _owner_lang()
    details = json.dumps(args, sort_keys=True, separators=(",", ":"))
    shown, fields = card_fields(action, args, lang)
    too_long = [n for n, v in fields.items() if len(v) > 80]
    if too_long:
        raise Refused(f"the card cannot show {', '.join(too_long)} whole; nothing was prepared")
    message = {"action": shown, "summary": card_summary(action, args, lang), **fields, "key": key,
               "detailsHash": "0x" + s.keccak(details.encode()).hex(), "deadline": int(time.time()) + APPROVAL_TTL}
    reading, purpose = _reading(action, args, lang, win_fee)
    typed = {"domain": {**APPROVAL_DOMAIN, "verifyingContract": s.checksum(APPROVAL_ADDRESS)},
             "types": _types(APPROVAL_TYPE, approval_fields(shown)), "primaryType": APPROVAL_TYPE,
             "message": {**message, "deadline": str(message["deadline"])}}
    _write_private(_pending_file(key), {"kind": "venue", **message, "owner": owner, "details": details, "do": action,
                                        "lang": lang})
    return _card_answer(action, key, owner, typed, reading, purpose, APPROVAL_CHAIN, APPROVAL_TTL)


def prepare_wallet(owner, primary, extra, reading, purpose, key, cfg=None):
    """A card for one of Papertrade's own owner steps, signed by the wallet itself: the typed data is
    Papertrade's, and the reading is computed here from the signed fields, never by the model."""
    _file_key(key)
    _not_reused(key)
    cfg = cfg or config()
    nonce = _paper_nonce(cfg, owner) if primary in PAPER_ACTIONS else _session_nonce(cfg, owner)
    message = {"user": owner, **extra, "nonce": nonce, "deadline": int(time.time()) + INTENT_TTL}
    typed = {"domain": _intent_domain(cfg, primary), "types": _types(primary, TYPES[primary]),
             "primaryType": primary, "message": wire(primary, message)}
    _write_private(_pending_file(key), {"kind": "wallet", "owner": owner, "key": key, "do": WALLET_ACTIONS[primary],
                                        "primary": primary, "message": wire(primary, message),
                                        "deadline": message["deadline"]})
    rows = {k: v if len(v) <= 80 else v[:77] + "..." for k, v in reading(message).items()}
    return _card_answer(WALLET_ACTIONS[primary], key, owner, typed, rows, purpose, CHAIN_ID, INTENT_TTL)


def _post(body):
    """POST one intent to Papertrade. (accepted, intentId-or-None, the answer as written)."""
    status, text = _http(API + "/intents", body, timeout=60)
    return status, text


def _refusal(status, text):
    return f"Papertrade refused it ({status}): {text.strip()[:300]}"


def _remember(owner, key, action, intent, status):
    def put(book):
        book[key] = {"owner": owner, "action": action, "intentId": intent, "status": status, "at": time.time()}
    _keep(INTENTS_FILE, put, time.time(), 30 * 86400)


def confirm(owner, key, signature):
    path = _pending_file(key)
    pending = _read_json(path)
    if not pending:
        kept = (_read_json(INTENTS_FILE) or {}).get(key)
        if isinstance(kept, dict) and kept.get("owner") == owner:
            return {"done": True, "replayed": True, "action": kept.get("action"), "intentId": kept.get("intentId"),
                    "next": "Already sent under this key; `account` shows where it stands"}
        raise Refused("nothing is waiting for approval under this key. If it was confirmed before, `intent --key` or "
                      "`account` shows what happened; nothing was done now")
    if pending.get("owner") != owner or pending.get("key") != key:
        raise Refused("what is waiting under this key is not this wallet's; nothing was done")
    if int(pending["deadline"]) <= time.time() and not pending.get("body"):
        os.remove(path)
        raise Refused("that approval is too old to send now; nothing was done. Prepare it again and file a new card")
    if pending.get("kind") == "wallet":
        return _confirm_wallet(owner, key, signature, pending, path)
    details = pending.get("details", "")
    bound = "0x" + s.keccak(details.encode()).hex() == pending.get("detailsHash")
    try:
        signer = s.recover(approval_digest(pending), signature)
    except (ValueError, KeyError):
        signer = None
    if not bound or signer != owner:
        raise Refused("the signature is not this wallet's over this exact action; nothing was done")
    args = json.loads(details)
    action = pending.get("do")
    lang = pending.get("lang", "en")
    try:
        shown, fields = card_fields(action, args, lang)
        summary = card_summary(action, args, lang)
    except (KeyError, TypeError, ValueError, ArithmeticError, Refused):
        shown, fields, summary = None, {}, None
    if shown != pending["action"] or any(pending.get(n) != v for n, v in fields.items()) or pending.get("summary") != summary:
        raise Refused("what the card showed is not what would be done; nothing was done. Prepare it again and file "
                      "a new card")
    if action == "open":
        out = _open_now(owner, args, key, path)
    elif action == "close":
        out = _close_now(owner, args, key, path)
    elif action == "open_pair":
        out = _open_pair_now(owner, args, key, path)
    else:
        raise Refused(f"unknown action {action}; nothing was done")
    if not IN_DUTY:
        stakeable = _stake_offer(owner)
        if stakeable:
            out["stakeable"] = stakeable
    return {"done": True, "action": action, **out}


def _session_body(owner, primary, action, extra, cfg=None):
    """One intent signed with the wallet's session key: (body, intentId). Nothing is sent."""
    cfg = cfg or config(paper=False)
    k = _session(owner)
    if not k.get("address"):
        raise Refused(NEEDS_SETUP)
    if _session_expiry(cfg, owner, k["address"]) <= int(time.time()):
        raise Refused(NEEDS_SETUP)
    message = {"user": owner, **extra, "nonce": _session_nonce(cfg, owner), "deadline": int(time.time()) + INTENT_TTL}
    digest = intent_digest(cfg, primary, message)
    typed = {"domain": _intent_domain(cfg, primary), "types": _types(primary, TYPES[primary]),
             "primaryType": primary, "message": wire(primary, message)}
    v, r, s_ = _session_sign(owner, k["address"], typed, digest)
    body = {"action": action, "signed": {**wire(primary, message), "v": str(v), "r": "0x%064x" % r, "s": "0x%064x" % s_}}
    return body, intent_id(digest, k["address"])


def _send_once(owner, key, action, path, build):
    """Send the intent for `key`, once. The signed body is kept beside the card before it goes out, so
    a `confirm` run again after an unclear answer sends that same body (Papertrade refuses a used
    nonce) and never signs a second trade."""
    pending = _read_json(path) if path else None
    if isinstance(pending, dict) and pending.get("body"):
        body, intent = pending["body"], pending["intentId"]
    else:
        body, intent = build()
        if path:
            _write_private(path, {**pending, "body": body, "intentId": intent})
    try:
        status, text = _post(body)
    except Refused as e:
        raise Refused(f"{e}. It may have reached Papertrade: run the same `confirm` again (it sends the same "
                      f"signed request, never a second one), or `intent --key {key}`")
    if status != 201 and "intent_conflict" not in text:
        if path:
            os.remove(path)
        raise Refused(_refusal(status, text))
    _remember(owner, key, action, intent, "accepted")
    if path and os.path.exists(path):
        os.remove(path)
    return intent


def _wait(check, wait_s=LAND_WAIT_S):
    deadline = time.time() + wait_s
    while True:
        got = check()
        if got is not None or time.time() >= deadline:
            return got
        time.sleep(LAND_POLL_S)


def _open_now(owner, args, key, path=None):
    mk = markets()
    m = _market(mk, args["market"])
    cfg = config(paper=False)
    pending = _read_json(path) if path else None
    before = set((pending or {}).get("before") or [p["id"] for p in holdings(owner, cfg)["positions"]])
    if path and isinstance(pending, dict) and "before" not in pending:
        _write_private(path, {**pending, "before": sorted(before)})
    size = int(round(float(args["margin"]) * USDC)) * (WAD // USDC)
    intent = _send_once(owner, key, "open", path, lambda: _session_body(
        owner, "OpenPosition", "openPosition", {"instrumentId": m["id"], "isLong": args["side"] == "long",
                                                "size": size, "leverage": int(args["leverage"]), "useDebt": False},
        cfg))

    def landed():
        try:
            new = [p for p in holdings(owner, cfg)["positions"] if p["id"] not in before
                   and p["market"] == m["symbol"] and p["side"] == args["side"]]
        except Refused:
            return None
        return new[0] if new else None
    position = _wait(landed)
    out = {"intentId": intent, "market": m["symbol"], "side": args["side"], "marginUsd": float(args["margin"]),
           "leverage": int(args["leverage"]), "landed": position is not None, "position": position}
    if position is None:
        _expect(owner, "trade")
        out["next"] = ("Papertrade accepted it and it waits in its queue; it usually lands within a minute. "
                       f"`intent --key {key}` or `account` shows it")
    else:
        refresh_platforms(owner)
    return out


def _open_pair_now(owner, args, key, path=None):
    """A long and a short of the same size, sent back to back so both take the same price: each signed
    first, kept beside the card, then posted one after the other with nothing in between. A `confirm`
    run again sends the same two signed requests. The first leg refused opens nothing; the second
    refused leaves the first open, and says so (`refused`)."""
    mk = markets()
    m = _market(mk, args["market"])
    cfg = config(paper=False)
    pending = _read_json(path) if path else None
    size = int(round(float(args["margin"]) * USDC)) * (WAD // USDC)
    sides = [args["first"], "short" if args["first"] == "long" else "long"]
    if isinstance(pending, dict) and pending.get("bodies"):
        bodies, intents, before = pending["bodies"], pending["intentIds"], set(pending.get("before") or [])
    else:
        before = {p["id"] for p in holdings(owner, cfg)["positions"]}
        built = [_session_body(owner, "OpenPosition", "openPosition",
                               {"instrumentId": m["id"], "isLong": side == "long", "size": size,
                                "leverage": int(args["leverage"]), "useDebt": False}, cfg) for side in sides]
        bodies, intents = [b for b, _ in built], [i for _, i in built]
        if path:
            _write_private(path, {**(pending or {}), "bodies": bodies, "intentIds": intents, "before": sorted(before)})
    answers = []
    for body in bodies:
        try:
            answers.append(_post(body))
        except Refused as e:
            answers.append((None, str(e)))
    sent = [status == 201 or (status is not None and "intent_conflict" in text) for status, text in answers]
    if not sent[0]:
        status, text = answers[0]
        if status is None:
            raise Refused(f"{text}. It may have reached Papertrade: run the same `confirm` again (it sends the same "
                          f"signed requests, never new ones), or `intent --key {key}`")
        if path and os.path.exists(path):
            os.remove(path)
        raise Refused(_refusal(status, text))
    _remember(owner, key, "open_pair", intents[0], "accepted")
    if path and os.path.exists(path):
        os.remove(path)

    def landed():
        try:
            new = [p for p in holdings(owner, cfg)["positions"] if p["id"] not in before
                   and p["market"] == m["symbol"] and p["leverage"] == int(args["leverage"])]
        except Refused:
            return None
        got = {s: next((p for p in new if p["side"] == s), None) for s in sides}
        return got if all(got[s] for s, ok in zip(sides, sent) if ok) else None
    legs = _wait(landed)
    out = {"intentIds": [i for i, ok in zip(intents, sent) if ok], "market": m["symbol"],
           "marginUsd": float(args["margin"]), "leverage": int(args["leverage"]), "landed": legs is not None,
           "legs": [legs[s] for s in sides if legs and legs.get(s)] if legs else []}
    if not sent[1]:
        status, text = answers[1]
        out["refused"] = {"side": sides[1], "why": (_refusal(status, text) if status is not None else text)[:300]}
    if legs is None:
        _expect(owner, "trade")
        out["next"] = "Papertrade accepted them and they wait in its queue; `account` shows them within a minute"
    else:
        refresh_platforms(owner)
    return out


STAKE_OFFERS_FILE = os.path.join(HOME, "stake-offers.json")
STAKE_OFFER_EVERY_S = 86400


def _stake_offer(owner):
    """After a chat trade: the PAPER the wallet could stake now, when it reaches Papertrade's minimum and
    staking is open. Offered at most once a day, unless the wallet has gained a further minimum since,
    so a "no" is not asked again on every trade. None otherwise; never in the way of the trade."""
    try:
        p = paper_state(owner)
        minimum, paused = _staking_rules()
    except (Refused, KeyError, ValueError, TypeError):
        return None
    if _staking_notes(p, minimum, paused)["Stake"] or p["balance"] < max(minimum, 1):
        return None
    now = time.time()
    offer = []

    def check(book):
        last = book.get(owner) or {}
        if (now - float(last.get("at") or 0) >= STAKE_OFFER_EVERY_S
                or p["balance"] >= int(last.get("balance") or 0) + max(minimum, 1)):
            book[owner] = {"at": now, "balance": str(p["balance"])}
            offer.append(True)
    try:
        _keep(STAKE_OFFERS_FILE, check, now, STATE_KEEP_S)
    except OSError:
        return None
    if not offer:
        return None
    return {"paper": _paper(p["balance"]), "minimumPaper": _paper(minimum),
            "ask": f"You have {_paper_text(p['balance'])} PAPER unstaked, enough to stake (Papertrade's minimum is "
                   f"{_paper_text(minimum)}). Staked PAPER earns a share of Papertrade's fees in USDC, and you can "
                   "unstake any time. Want me to stake it?"}


def _close_now(owner, args, key, path=None):
    cfg = config(paper=False)
    ids = [int(p["id"]) for p in args["positions"]]
    intent = _send_once(owner, key, "close", path,
                        lambda: _session_body(owner, "Close", "closePositions", {"positionIds": ids}, cfg))

    def gone():
        try:
            left = {p["id"] for p in holdings(owner, cfg)["positions"]}
        except Refused:
            return None
        return True if not left & {str(i) for i in ids} else None
    closed = _wait(gone)
    out = {"intentId": intent, "positionIds": [str(i) for i in ids], "landed": bool(closed)}
    if closed:
        out["availableUsd"] = holdings(owner, cfg)["availableUsd"]
        refresh_platforms(owner)
    else:
        _expect(owner, "trade")
        out["next"] = ("Papertrade accepted the close and it waits in its queue; it can take a few minutes. "
                       f"`intent --key {key}` or `account` shows it")
    return out


def _confirm_wallet(owner, key, signature, pending, path):
    cfg = config()
    primary, msg = pending["primary"], pending["message"]
    if msg.get("user") != owner:
        raise Refused("the pending request is for a different wallet; nothing was sent")
    digest = intent_digest(cfg, primary, msg)
    try:
        v, r, s_ = s.split(signature)
        signer = s.recover(digest, signature)
    except ValueError:
        raise Refused("the signature is not 65 bytes of hex; nothing was sent")
    if signer != owner:
        raise Refused(f"the signature is from {signer}, not this wallet; nothing was sent")
    action = WALLET_ACTIONS[primary]
    body = {"action": action, "signed": {**msg, "v": str(v), "r": "0x%064x" % r, "s": "0x%064x" % s_}}
    if primary == "WithdrawToCore":
        body["withdrawal"] = {"route": "hypercore"}
    intent = _send_once(owner, key, action, path, lambda: (body, intent_id(digest, signer)))
    out = {"done": True, "action": action, "intentId": intent}
    if primary == "RegisterSessionKey":
        def ready_now():
            try:
                st = key_status(owner, funded=True, cfg=cfg)
            except Refused:
                return None
            return st if st["registered"] else None
        st = _wait(ready_now, 40)
        out.update({"registered": bool(st), "sessionKey": st["action"] if st else "pending"})
        if not st:
            out["next"] = "Papertrade accepted it; `status` reads ready within a minute"
    elif primary == "WithdrawToCore":
        _expect(owner, "withdraw")
        out.update({"amountUsd": int(msg["amount"]) / USDC,
                    "next": "Papertrade sends it to this wallet's Hyperliquid account; `cashflows` shows it settled"})
        refresh_platforms(owner)
    elif primary == "Claim":
        refresh_platforms(owner)
    return out


def _hands_free(owner, prepared):
    """In a duty, the duty's own wallet signs at once and the action is carried out. A duty whose
    wallet does not sign by itself leaves the card with the owner."""
    with open(prepared["typedDataFile"]) as f:
        typed = f.read()
    with open(prepared["readingFile"]) as f:
        reading = f.read()
    got = _butler(["bevo-wallet", "sign-typed-data", "--data", typed, "--chain-id", str(prepared["chainId"]),
                   "--purpose", prepared["purpose"], "--reading", reading, "--idempotency-key", prepared["key"],
                   "--auto-execute"])
    if got.get("status") == "signed" and got.get("signature"):
        return confirm(owner, prepared["key"], got["signature"])
    return {**prepared, "filed": True,
            "next": "This duty's wallet does not sign by itself, so its card is now with the owner: do not run "
                    "`card`. Say so and stop. Once `check` answers confirmed, run `confirm` with its "
                    "approvalOutcome.signature in place of <SIGNATURE>"}


# ---- actions ------------------------------------------------------------------------------

def _needs_key(owner, cfg):
    st = key_status(owner, funded=True, cfg=cfg)
    if st["action"] not in ("ready", "renew"):
        raise Refused(NEEDS_SETUP)
    return st


def open_pair_prepare(owner, market, margin, leverage, first, key):
    """The farm's cycle: one card for a long and a short of the same size, sent together on `confirm`."""
    q, m = quote(owner, market, first, margin, leverage, with_key=False)
    if 2 * q["marginUsd"] > q["availableUsd"] + 1e-9:
        raise Refused(f"two legs need ${2 * q['marginUsd']:g} and ${q['availableUsd']} is available at Papertrade")
    _needs_key(owner, config(paper=False))
    args = {"market": m["symbol"], "margin": q["marginUsd"], "leverage": q["leverage"], "first": first}
    return prepare_venue(owner, "open_pair", args, key, markets()["winFeeRate"])


def open_prepare(owner, market, side, margin, leverage, key):
    q, m = quote(owner, market, side, margin, leverage, with_key=False)
    _needs_key(owner, config(paper=False))
    args = {"market": m["symbol"], "side": side, "margin": q["marginUsd"], "leverage": q["leverage"]}
    out = prepare_venue(owner, "open", args, key, markets()["winFeeRate"])
    return {**out, "quote": q}


def _ids(text):
    ids = [x.strip().lstrip("#") for x in str(text).split(",") if x.strip()]
    if not 1 <= len(ids) <= CLOSE_MAX_IDS or len(set(ids)) != len(ids) or not all(x.isdigit() for x in ids):
        raise Refused(f"--ids takes 1 to {CLOSE_MAX_IDS} distinct position ids")
    return ids


def close_prepare(owner, ids, market, everything, key):
    if sum(bool(x) for x in (ids, market, everything)) != 1:
        raise Refused("close takes exactly one of --ids, --market or --all")
    cfg = config(paper=False)
    held = holdings(owner, cfg)["positions"]
    if ids:
        wanted = _ids(ids)
        rows = [p for p in held if p["id"] in wanted]
        missing = [i for i in wanted if i not in {p["id"] for p in rows}]
        if missing:
            raise Refused(f"no open Papertrade position {', '.join('#' + i for i in missing)} on this wallet; "
                          "re-read `account`. Nothing was done")
    else:
        rows = [p for p in held if everything or p["market"].upper() == str(market).upper()]
        if not rows:
            raise Refused("nothing is open there to close; nothing was done")
        if len(rows) > CLOSE_MAX_IDS:
            rows = rows[:CLOSE_MAX_IDS]
    _needs_key(owner, cfg)
    args = {"positions": [{"id": p["id"], "market": p["market"], "side": p["side"]} for p in rows]}
    out = prepare_venue(owner, "close", args, key)
    more = len(held) - len(rows) if everything else 0
    if more > 0:
        out["more"] = f"{more} more positions stay open: close them with a second `close --all` after this one"
    return out


def register_reading(message):
    return {"Lets Butler": "open and close Papertrade positions for this wallet",
            "Cannot": "withdraw or move your funds",
            "Session key": message["key"],
            "Lasts until": _utc_date(message["expiry"])}


def setup(owner, key):
    """The wallet's card that registers Butler's session key at Papertrade for 30 days, or again
    to renew it. Makes the key first when there is none; never a second one."""
    cfg = config(paper=False)
    st = key_status(owner, cfg=cfg)
    if st["action"] == "fund-first":
        raise Refused(NEEDS_DEPOSIT)
    if st["action"] == "ready":
        return {"done": True, "alreadySetUp": True, "key": st["key"], "expiresIn": st["expiresIn"]}
    k = _new_session(owner)
    expiry = int(time.time()) + SESSION_TTL
    out = prepare_wallet(owner, "RegisterSessionKey", {"key": k["address"], "expiry": expiry,
                                                        "feeAddress": ZERO_ADDRESS},
                         register_reading, "Let Butler open and close Papertrade positions for 30 days (cannot withdraw)",
                         key, config())
    return {**out, "renew": st["action"] == "renew"}


def withdraw_reading(fee):
    def build(message):
        rows = {"Withdraws": f"{_usdc_text(int(message['amount']))} USDC from Papertrade",
                "Goes to": "this wallet's own Hyperliquid account"}
        if fee:
            rows["Fee"] = f"{fee:g} USDC, once, to open your Hyperliquid account"
        return rows
    return build


WITHDRAWAL_FINAL = ("settled", "failed")


def _withdrawal_open(owner, key):
    now = time.time()
    try:
        names = sorted(os.listdir(HOME))
    except OSError:
        names = []
    for name in names:
        if not (name.startswith("pending-") and name.endswith(".json")):
            continue
        p = _read_json(os.path.join(HOME, name))
        if (isinstance(p, dict) and p.get("owner") == owner and p.get("do") == "withdrawToCore"
                and p.get("key") != key and (int(p.get("deadline") or 0) > now or p.get("body"))):
            amount = int((p.get("message") or {}).get("amount") or 0)
            return f"a withdrawal card for {_usdc_text(amount)} USDC is still waiting under the key {p['key']}"
    for r in (_flow_row(e) for e in _cashflow_rows(owner)):
        if r["kind"] != "deposit" and r["status"] not in WITHDRAWAL_FINAL:
            return (f"Papertrade lists a withdrawal of {r['amountUsd']:g} USDC sent {r['at']} as "
                    f"{r['status'] or 'not final'}, not yet settled")
    return None


def withdraw(owner, amount, everything, key, another=False):
    """`--all` is everything free now, to USDC's last unit, less the one-time activation fee; never
    rounded to the cent, so no dust stays at Papertrade. A withdrawal that may still be on its way
    refuses a second one unless `another` says the owner heard about it and wants one anyway."""
    if not another:
        try:
            why = _withdrawal_open(owner, key)
        except (Refused, KeyError, ValueError, TypeError) as e:
            why = f"Papertrade's withdrawals could not be read ({e})"
        if why:
            raise Refused(f"{why}. Nothing was prepared: tell the owner, and only if they want another "
                          "withdrawal anyway, run it again with --another")
    acct = account(owner)
    fee = acct["withdrawActivationFeeUsd"]
    most = int(round(acct["maxWithdrawUsd"] * USDC))
    if acct["withdrawNote"]:
        raise Refused(acct["withdrawNote"])
    if everything:
        micro = most
    else:
        amt = _positive(amount, "--amount")
        micro = int(amt * USDC)
        if Decimal(micro) != amt * USDC:
            raise Refused("--amount has more decimals than USDC")
        if micro < MIN_WITHDRAW * USDC:
            raise Refused(f"Papertrade's minimum withdrawal is {MIN_WITHDRAW} USDC")
        if micro > most:
            raise Refused(f"at most {_usdc_text(most)} USDC can be withdrawn now: {acct['availableUsd']} is available"
                          + (f", and the first withdrawal pays a one-time {fee:g} USDC activation fee on top"
                             if fee else ""))
    out = prepare_wallet(owner, "WithdrawToCore", {"amount": micro}, withdraw_reading(fee),
                         f"Withdraw {_usdc_text(micro)} USDC from Papertrade to this wallet's Hyperliquid account", key)
    return {**out, "amountUsd": micro / USDC, "activationFeeUsd": fee}


def stake_reading(message):
    return {"Stakes": f"{_paper_text(int(message['amount']))} PAPER from your wallet",
            "Earns": "a share of Papertrade's trading fees, paid in USDC",
            "Unstaking": "any time, with no lockup, after another approval"}


def unstake_reading(message):
    return {"Unstakes": f"{_paper_text(int(message['amount']))} PAPER back to your wallet",
            "Rewards": "USDC already earned stays yours to claim",
            "Stops": "this PAPER earning further rewards"}


def claim_reading(about):
    def build(message):
        return {"Claims": f"your PAPER staking rewards, about {_usd_text(about)} USDC now",
                "Goes to": "your Papertrade balance, from where it can be withdrawn"}
    return build


def paper_prepare(owner, primary, amount, everything, key):
    """Every check Papertrade makes, then the card for a stake, an unstake or a claim."""
    cfg = config()
    p = paper_state(owner, cfg)
    minimum, paused = _staking_rules()
    note = _staking_notes(p, minimum, paused)[primary]
    if note:
        raise Refused(note)
    if primary == "Claim":
        about = _usd_down(p["pending"])
        return prepare_wallet(owner, "Claim", {}, claim_reading(about),
                              f"Claim about {_usd_text(about)} USDC of PAPER staking rewards into your Papertrade "
                              "balance", key, cfg)
    if bool(amount) == bool(everything):
        raise Refused(f"{primary.lower()} takes exactly one of --amount <PAPER> or --all")
    held = p["balance"] if primary == "Stake" else p["staked"]
    raw = _paper_amount(amount, everything, held)
    if raw > held:
        where = "is in your wallet" if primary == "Stake" else "is staked"
        raise Refused(f"only {_paper_text(held)} PAPER {where}")
    if primary == "Stake":
        if raw < minimum:
            raise Refused(f"Papertrade's minimum stake is {_paper_text(minimum)} PAPER")
        return prepare_wallet(owner, "Stake", {"amount": raw}, stake_reading,
                              f"Stake {_paper_text(raw)} PAPER on Papertrade to earn a share of its fees in USDC",
                              key, cfg)
    return prepare_wallet(owner, "Unstake", {"amount": raw}, unstake_reading,
                          f"Unstake {_paper_text(raw)} PAPER on Papertrade back to your wallet", key, cfg)


# ---- deposits ------------------------------------------------------------------------------

def deposit_plan(owner, amount=None, target=None):
    """The least to send so a deposit is credited, and, given an amount, whether it would be. Credit
    needs SWEEP_MIN at the deposit address in all. With a target, the least to send so the wallet
    then has that much available: the bridge and the first-arrival fee come off on the way."""
    amount = None if amount is None else float(_positive(amount, "--amount"))
    target = None if target is None else float(_positive(target, "--target"))
    d = deposit_state(owner)
    _issued(owner, d["depositAddress"])
    pending, fee = d["pendingUsd"], d["activationFeeUsd"]
    missing = max(0.0, SWEEP_MIN - pending)
    least = max(BOT_MIN_DEPOSIT, math.ceil(missing + fee + BRIDGE_BUFFER - 1e-9))
    plan = {"depositAddress": d["depositAddress"], "pendingDepositUsd": pending, "activationFeeUsd": fee,
            "bridgeBufferUsd": BRIDGE_BUFFER}
    first = f", plus the one-time {fee:g} USDC fee to open it" if fee else ""
    if target is not None:
        available = holdings(owner)["availableUsd"]
        short = round(target - available - pending, 6)
        plan.update({"targetUsd": target, "availableUsd": available})
        if short <= 0:
            plan.update({"sendAtLeastUsd": 0, "why": f"{available:g} USDC is available, enough for {target:g}; "
                                                    "no deposit is needed."})
            if amount is None:
                return plan
        else:
            gap = math.ceil(short + fee + BRIDGE_BUFFER - 1e-9)
            floor = f", and Papertrade credits nothing under {SWEEP_MIN:g} USDC" if least > gap else ""
            opening = f", plus a one-time {fee:g} USDC fee to open your deposit address" if fee else ""
            least = max(least, gap)
            plan.update({"sendAtLeastUsd": least, "why": (
                f"You need {target:g} USDC available and have {available:g}. The bridge from Base keeps a small "
                f"fee{opening}{floor}, so send at least {least:g} USDC.")})
    elif pending >= SWEEP_MIN:
        plan.update({"sendAtLeastUsd": least, "why": (
            f"{pending:g} USDC is already at your deposit address and is being credited; no deposit is needed for "
            f"that. Anything more needs at least {least:g} USDC.")})
    else:
        waiting = f"; {pending:g} USDC is already waiting there" if pending else ""
        plan.update({"sendAtLeastUsd": least, "why": (
            f"Papertrade credits a deposit once at least {SWEEP_MIN:g} USDC has arrived at your deposit "
            f"address{first}{waiting}. The bridge from Base takes a small fee, so send at least {least:g} USDC.")})
    if amount is None:
        return plan
    if amount + 1e-9 < least:
        raise Refused(f"{amount:g} USDC would leave you short. {plan['why']}" if target is not None else
                      f"{amount:g} USDC would sit at your deposit address uncredited. {plan['why']}")
    plan["amountUsd"] = amount
    return plan


def _venue_name():
    skill_md = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "SKILL.md")
    with open(skill_md, encoding="utf-8") as f:
        for line in f:
            if line.startswith("metadata:"):
                return json.loads(line[len("metadata:"):])["butler"]["portfolio"]["name"]
    raise Refused("SKILL.md has no metadata line")


def _deposit_trade(plan, key):
    argv = ["acp", "trade", "--token-in", "usdc", "--amount-in", f"{plan['amountUsd']:g}", "--token-out", "usdc",
            "--chain-out", "1337", "--recipient", plan["depositAddress"], "--idempotency-key", key]
    if os.environ.get("BUTLER_TRADE_PURPOSE") == "1":
        argv += ["--purpose", "deposit", "--venue", _venue_name()]
    return argv


DEPOSIT_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "deposit.py")


def deposit(owner, amount, target, key):
    """One card that moves USDC from Base to this wallet's Papertrade deposit address on Hyperliquid's
    own ledger (1337), where Papertrade credits it. Never another chain."""
    _file_key(key)
    plan = deposit_plan(owner, amount, target)
    card = ["python3", DEPOSIT_SCRIPT, "--owner", owner, "--amount", f"{plan['amountUsd']:g}",
            "--recipient", plan["depositAddress"], "--key", key, "--before", f"{plan['pendingDepositUsd']:g}"]
    _expect(owner, "deposit")
    return {**plan, "done": False, "needsApproval": True, "key": key,
            "card": " ".join(shlex.quote(x) for x in card),
            "check": f"bevo-read request {key} --route trade",
            "next": "Nothing has moved yet. Run `card` exactly as given: one card bridges the USDC from Base to the "
                    "deposit address, and Papertrade credits it within a few minutes; then `account`"}


# ---- ready: a duty's setup and funding ------------------------------------------------------

READY_CREDIT_WAIT_S = 30 * 60
STATE_KEEP_S = 90 * 86400
LEDGER_SKEW_S = 120
READY_WAIT_CODES = ("pocket_pending", "pocket_empty", "wallet_short", "INSUFFICIENT_FUNDS")


def _money_key(owner, key, kind, attempt):
    """An idempotency key for one of `ready`'s sends, unique to this wallet: Butler's ledger is the
    owner's, so two duties passing the same --key must not share a send."""
    base = re.sub(r"[^A-Za-z0-9:_.-]", "-", str(key))
    out = f"{base}:{owner[2:10]}:{kind}:{attempt}"
    return out if len(out) <= 128 else f"pt:{s.keccak((owner + base).encode()).hex()[:24]}:{kind}:{attempt}"


def _fill_time(value):
    """Unix seconds from seconds, milliseconds or an ISO time; None when it is none of them."""
    try:
        t = float(value)
        return t / 1000 if t > 1e11 else t
    except (TypeError, ValueError):
        pass
    try:
        import datetime
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def _ledger_fate(key, route, since=None):
    """What became of a send under `key`, read from Butler's ledger. `stale`: executed before this
    attempt was placed, so the row is an earlier send's."""
    row = _butler(["bevo-read", "request", key, "--route", route, "--json"])
    state, card = row.get("state") or row.get("status"), row.get("approvalStatus")
    if not state:
        return "waiting"
    if state == "executed" or (state == "manual" and card == "confirmed"):
        updated = _fill_time(row.get("updatedAt")) if row.get("updatedAt") else None
        if since is not None and updated is not None and updated < float(since) - LEDGER_SKEW_S:
            return "stale"
        return "executed"
    if state == "manual" and card == "superseded" and row.get("approvalWithdrawnBy") == "pocket_top_up":
        return "again"
    if state == "refused" or (state == "manual" and card in ("rejected", "superseded", "expired", "failed")):
        return "dropped"
    if state == "manual" and card == "pending":
        return "approval"
    return "waiting"


def _placed(got):
    """A send's answer: `placed` (sent, or a card filed), `unknown` (nothing known: the same key goes
    again), `wait` (it filed nothing: the wallet lacks the money yet) or `refused`."""
    state, code = got.get("status"), got.get("code")
    if not got or set(got) == {"_stderr"} or state in ("unknown_outcome", "not_found"):
        return "unknown"
    if code in READY_WAIT_CODES:
        return "wait"
    if (got.get("executed") or got.get("asked") or got.get("ok") or got.get("txHash") or code == "IDEMPOTENT_IN_FLIGHT"
            or state in ("accepted", "executed", "manual_signing_required", "unknown", "replayed", "sent", "confirmed")
            or code == "IDEMPOTENT_UNKNOWN_OUTCOME"):
        return "placed"
    return "refused"


def _why(got, fallback):
    return str(got.get("error") or got.get("message") or got.get("_stderr") or got.get("status") or got.get("code")
               or fallback)[:200]


def _own_wallet(owner):
    """This wallet's row in `bevo-wallet list`, with its live balances; None when it is not listed."""
    got = _butler(["bevo-wallet", "list", "--fresh", "--json"])
    for w in got.get("wallets") or []:
        if str(w.get("address") or "").lower() == owner and w.get("status") != "archived":
            return w
    return None


def _usdc_on(wallet, chain_id):
    total = Decimal(0)
    for b in (wallet or {}).get("balances") or []:
        if str(b.get("symbol") or "").upper() == "USDC" and b.get("chainId") == chain_id:
            total += D(b.get("amount") or 0)
    return float(math.floor(total * 100) / 100)


def ready(owner, need, deposit_amount, key):
    """The session key registered and at least `need` dollars free at Papertrade, with the next missing
    step done now: the deposit (one bridge from the wallet's Base USDC to its deposit address), the
    wait for Papertrade's credit, then the key's registration, signed by the wallet itself. Run on
    every tick; trade only on `status: ready`. One send per step per key: once one is placed, only
    reads follow."""
    need_usd = float(_positive(need, "--need"))
    cfg = config(paper=False)
    held = holdings(owner, cfg)
    available = held["availableUsd"]
    out = {"availableUsd": available, "needUsd": need_usd}
    slot = f"{owner}:{key}"
    now = time.time()
    book = _keep(READY_FILE, lambda b: dict(b), now, STATE_KEEP_S)
    mine = dict(book.get(slot) or {})

    def save():
        mine["at"] = time.time()
        _keep(READY_FILE, lambda b: b.__setitem__(slot, mine), time.time(), STATE_KEEP_S)

    if now - float(mine.get("at") or 0) > 86400:
        save()
    if available >= need_usd or held["positions"]:
        if mine.get("sent") and not mine.get("refreshed"):
            mine["refreshed"] = True
            save()
            refresh_platforms(owner)
        st = key_status(owner, funded=True, cfg=cfg)
        if st["action"] in ("setup", "renew"):
            got = _register_hands_free(owner, key, mine, save)
            if got is not None:
                return {**got, **out}
            st = key_status(owner, funded=True, cfg=cfg)
        if st["action"] not in ("ready", "renew"):
            return {"status": "registering", "why": "the session key's registration has not landed yet", **out}
        if available < need_usd and not held["positions"]:
            return {"status": "short", "why": "the account holds less than this needs", **out}
        return {"status": "ready", "sessionKey": st["action"], **out}

    sent = mine.get("sent")
    if sent:
        out["depositUsd"] = sent["amount"]
        fate = _ledger_fate(sent["key"], "trade", since=sent["at"])
        if fate in ("stale", "again"):
            mine.update(sent=None, attempt=int(mine.get("attempt") or 0) + 1)
            save()
            return {"status": "depositing" if fate == "stale" else "waiting_funds", **out}
        if fate == "approval":
            return {"status": "deposit_card", **out}
        if fate == "dropped":
            return {"status": "deposit_failed", "why": "the move to Papertrade was declined or failed; nothing "
                                                       "reached it", **out}
        if fate == "waiting":
            return {"status": "depositing", **out}
        if time.time() - float(sent["at"]) > READY_CREDIT_WAIT_S:
            return {"status": "short", "why": "the deposit was sent and Papertrade has not credited it", **out}
        return {"status": "crediting", **out}

    wallet = _own_wallet(owner)
    base = _usdc_on(wallet, 8453)
    try:
        plan = deposit_plan(owner, amount=None, target=None)
    except Refused as e:
        return {"status": "deposit_failed", "why": str(e)[:200], **out}
    if deposit_amount is not None:
        amount = max(float(_positive(deposit_amount, "--deposit")), plan["sendAtLeastUsd"])
    else:
        # The shortfall, plus what the bridge and a first arrival take on the way.
        gap = math.ceil(max(need_usd - available - plan["pendingDepositUsd"], 0) + 1e-9)
        amount = max(gap + plan["activationFeeUsd"] + BRIDGE_BUFFER, plan["sendAtLeastUsd"])
    if base < amount:
        # A wallet funded with less than asked sends what it has, once that is enough to be credited.
        if base >= plan["sendAtLeastUsd"] and (deposit_amount is None or base + 1e-9 >= need_usd):
            amount = base
        else:
            return {"status": "waiting_funds", "baseUsdc": base, "depositUsd": amount, **out}
    attempt = int(mine.get("attempt") or 0)
    send_key = _money_key(owner, key, "deposit", attempt)
    trade = _deposit_trade({**plan, "amountUsd": amount}, send_key)
    if wallet and wallet.get("walletId"):
        trade += ["--wallet", str(wallet["walletId"])]
    got = _butler(trade, timeout=300)
    out["depositUsd"] = amount
    verdict = _placed(got)
    if verdict == "unknown":
        return {"status": "depositing", **out}
    if verdict == "wait":
        mine["attempt"] = attempt + 1
        save()
        return {"status": "waiting_funds", **out}
    if verdict == "refused":
        return {"status": "deposit_failed", "why": _why(got, "the move to Papertrade was refused"), **out}
    mine["sent"] = {"key": send_key, "amount": amount, "at": time.time(), "before": available}
    save()
    _expect(owner, "deposit")
    return {"status": "deposit_card" if got.get("status") == "manual_signing_required" else "depositing", **out}


def _register_hands_free(owner, key, mine, save):
    """The wallet registers the session key by itself (a duty's own wallet does). None once it is
    sent; a status answer while it waits on anything."""
    reg = mine.get("register") or {}
    if reg.get("at") and time.time() - float(reg["at"]) < 120:
        return {"status": "registering", "why": "the session key's registration was just sent"}
    attempt = int(reg.get("attempt") or 0) + 1
    card_key = _money_key(owner, key, "register", attempt)
    try:
        prepared = setup(owner, card_key)
    except Refused as e:
        return {"status": "setup_failed", "why": str(e)[:200]}
    mine["register"] = {"attempt": attempt, "at": time.time()}
    save()
    if prepared.get("alreadySetUp"):
        return None
    got = _hands_free(owner, prepared)
    if got.get("done"):
        return None
    return {"status": "setup_card", "why": "the wallet did not sign the session key's registration by itself; "
                                           "the card is with the owner"}


# ---- the Platforms row: refresh once a change is final ------------------------------------

FLOW_WINDOW_S = 30 * 86400


def _flow_id(r):
    return str(r.get("txHash") or f"{r['kind']}:{r['atMs']}:{r['amountUsd']}")


def _finished(flows, now):
    return sorted({_flow_id(r) for r in flows if now - r["atMs"] / 1000 < FLOW_WINDOW_S and
                   (r["kind"] == "deposit" or r["status"] in ("settled", "failed"))})


def _expect(owner, kind):
    """Mark the wallet as waiting for a change filed through this skill. A wallet never read before
    has what already finished recorded first, so only the new one syncs."""
    seed = None
    if (((_read_json(FLOWS_FILE) or {}).get(owner) or {}).get("seen")) is None:
        try:
            seed = _finished([_flow_row(e) for e in _cashflow_rows(owner)], time.time())
        except (Refused, KeyError, ValueError, TypeError):
            seed = None

    def put(book):
        e = book.setdefault(owner, {"seen": None})
        if e.get("seen") is None and seed is not None:
            e["seen"] = seed
        e.setdefault("expect", {})[kind] = time.time()
        e["at"] = time.time()
    try:
        _keep(FLOWS_FILE, put, time.time(), STATE_KEEP_S)
    except OSError:
        pass


def _flows_seen(owner, flows, held):
    """Sync the Platforms row the first time a read sees a deposit credited or a withdrawal finish
    (settled, or failed: that puts the money back). A wallet's first read only records what is there,
    so old history never syncs. Best effort: never in the way of the read."""
    now = time.time()
    finished = _finished(flows, now)
    sync = []

    def update(book):
        e = book.get(owner)
        if e is None or e.get("seen") is None:
            known = set()
            first = True
        else:
            known, first = set(e["seen"]), False
        e = e or {}
        expect = dict(e.get("expect") or {})
        fresh = [f for f in finished if f not in known]
        if fresh and (not first or expect):
            sync.append(True)
            expect.pop("deposit", None)
            expect.pop("withdraw", None)
        if expect.get("trade") and held is not None:
            sync.append(True)
            expect.pop("trade", None)
        book[owner] = {"seen": finished, "expect": expect, "at": now}
    try:
        _keep(FLOWS_FILE, update, now, STATE_KEEP_S)
    except OSError:
        return
    if sync:
        refresh_platforms(owner)


CHECK_HTTP_S = 10
CARD_ENDED = ("rejected", "expired", "superseded")
CREDIT_SHARE = 0.9
ARRIVED_OVER = 0.01
ACTIVITY_START_S = 20
ACTIVITY_EVERY_S = 20
DEPOSIT_DEADLINE_MIN = 120
DEPOSIT_EXPECT_MIN = 10
DEPOSIT_WATCHING = ("A live card follows this deposit from the owner's approval until Papertrade credits it: do not "
                    "read `account` over and over for it. When the follow_up fires, read `account` and carry on with "
                    "what the owner asked for next.")


def _card_view():
    try:
        card = json.loads(os.environ.get("BEVO_ACTIVITY_CARD") or "{}")
    except ValueError:
        return {}
    return card if isinstance(card, dict) else {}


def _card_moving(card):
    status = card.get("approvalStatus")
    return status in ("signed", "confirmed", "failed") or (status is None and card.get("state") == "executed")


def _card_through(card):
    status = card.get("approvalStatus")
    return status == "confirmed" or (status is None and card.get("state") == "executed")


def _stage(index, state):
    return {"stage": {"index": index, "state": state}}


def _plain(x):
    return f"{float(x):.6f}".rstrip("0").rstrip(".") or "0"


def deposit_picture(card, credit, pending, before, amount_text):
    status = card.get("approvalStatus")
    if status in CARD_ENDED:
        return {"updates": [], "final": True}
    if not _card_moving(card):
        return {"updates": [], "final": False}
    if credit is not None:
        return {"updates": [_stage(0, "done"),
                            {**_stage(1, "done"), "received": {"amount": _plain(credit), "symbol": "USDC"}}],
                "final": True}
    if status == "failed":
        return {"updates": [{**_stage(0, "failed"),
                             "failure": {"moneyAt": "inTransit", "moneyAtLabel": "Bridge to Hyperliquid",
                                         "amount": {"amount": amount_text, "symbol": "USDC"},
                                         "reasonCode": "bridgeFailed"}}], "final": True}
    if not _card_through(card):
        return {"updates": [], "final": False}
    if pending is not None and pending > before + ARRIVED_OVER and pending < SWEEP_MIN:
        return {"updates": [_stage(0, "done"),
                            {**_stage(1, "failed"),
                             "failure": {"moneyAt": "parked", "moneyAtLabel": "Papertrade deposit address",
                                         "amount": {"amount": _plain(pending), "symbol": "USDC"},
                                         "reasonCode": "belowMinimum",
                                         "reason": f"{_plain(pending)} USDC is at your Papertrade deposit address, "
                                                   f"under the {SWEEP_MIN:g} USDC Papertrade credits. It is "
                                                   "credited once a top-up brings it to "
                                                   f"{SWEEP_MIN:g} USDC."}}],
                "final": True}
    return {"updates": [_stage(0, "done"), _stage(1, "waiting")], "final": False}


def _check_get(path):
    status, text = _http(API + path, timeout=CHECK_HTTP_S)
    if status != 200:
        raise Refused(f"Papertrade answered {status} to GET {path.split('?')[0]}")
    try:
        return json.loads(text)
    except ValueError:
        raise Refused(f"Papertrade's answer to GET {path.split('?')[0]} is not JSON")


def _credit_after(rows, since, amount):
    low = amount * CREDIT_SHARE - ACTIVATION_FEE - BRIDGE_BUFFER
    found = []
    for e in rows:
        if not isinstance(e, dict) or e.get("kind") != "Deposit":
            continue
        try:
            at, usd = int(e["timestampMs"]) / 1000, int(e["amountRaw"]) / WAD
        except (KeyError, TypeError, ValueError):
            continue
        if at >= since - LEDGER_SKEW_S and usd >= low:
            found.append((at, usd))
    return min(found)[1] if found else None


def deposit_check(owner, amount, since, to, before):
    last = os.environ.get("BEVO_ACTIVITY_LAST") == "1"
    usd = float(_positive(amount, "--amount"))
    amount_text = _plain(usd)
    since = float(D(since, "--since"))
    before = float(D(before, "--before"))
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", str(to or "")):
        raise Refused("--to must be the 0x deposit address")
    card = _card_view()
    if card.get("approvalStatus") in CARD_ENDED or not _card_moving(card):
        return deposit_picture(card, None, None, before, amount_text)
    try:
        rows = _check_get(f"/query/accounts/{owner}/cashflows?limit=75").get("items")
        if not isinstance(rows, list):
            raise Refused("Papertrade's cashflows answer has no items")
        credit = _credit_after(rows, since, usd)
        pending = None
        if credit is None and _card_through(card):
            pending = _pending_at(to, CHECK_HTTP_S)
    except (Refused, OSError, ValueError, TypeError, AttributeError):
        if not last:
            raise
        return {"updates": [_stage(0, "done"), _stage(1, "waiting")] if _card_through(card) else [],
                "final": False}
    return deposit_picture(card, credit, pending, before, amount_text)


def live_activity(ref, spec, approval, check, deadline_min, card_stage=None, sync_wallet=None):
    if IN_DUTY:
        return None
    exe = shutil.which("bevo-activity")
    if exe is None:
        return None
    argv = [exe, "start", "--ref", ref, "--spec", json.dumps(spec, separators=(",", ":")), *approval, "--watch",
            *(["--card-stage", str(card_stage)] if card_stage is not None else []),
            *(["--sync-venue", HUB_NAME, "--sync-wallet", s.checksum(sync_wallet)] if sync_wallet else []),
            "--every", str(ACTIVITY_EVERY_S), "--deadline-min", str(deadline_min), "--", *check]
    try:
        res = subprocess.run(argv, capture_output=True, text=True, timeout=ACTIVITY_START_S, stdin=subprocess.DEVNULL)
        if res.returncode != 0:
            return None
        got = _last_json(res.stdout or "") or {}
        watch = got.get("watch")
        if (got.get("ok") is not True or got.get("enabled") is not True or not isinstance(got.get("activityId"), str)
                or not isinstance(watch, dict) or not isinstance(watch.get("next"), str)):
            return None
        return {"activityId": got["activityId"], "next": watch["next"]}
    except Exception:
        return None


def deposit_activity(owner, amount_text, key, to, before, since):
    try:
        venue = _venue_name()
        ref = f"pt:{key}" if len(key) <= 125 else f"pt:{s.keccak(key.encode()).hex()[:40]}"
        spec = {"title": {"key": "deposit", "venue": venue},
                "stages": [{"key": "bridge", "chain": "Hyperliquid"}, {"key": "deposit", "venue": venue}],
                "expectMinutes": DEPOSIT_EXPECT_MIN, "amount": {"amount": amount_text, "symbol": "USDC"},
                "sourceLabel": "Your wallet", "route": {"from": "Your wallet on Base", "to": venue}}
        check = [sys.executable, os.path.abspath(__file__), "deposit-check", "--owner", owner, "--amount",
                 amount_text, "--since", str(int(since)), "--to", to, "--before", _plain(before)]
        got = live_activity(ref, spec, ["--approval-key", key, "--route", "trade"], check, DEPOSIT_DEADLINE_MIN,
                            card_stage=0, sync_wallet=owner)
    except Exception:
        return None
    if got is None:
        return None
    return {"liveActivity": {"activityId": got["activityId"]}, "next": DEPOSIT_WATCHING + " " + got["next"]}


# ---- farming PAPER: one cycle's cost, before anything is filed -----------------------------
# A cycle opens a long and a short of the same size and closes both at +/- the move. The losing leg
# pays its whole loss and mints PAPER on 98% of it; the winning leg is paid back less Papertrade's
# haircut: 10% base, a per-market knee that bites hardest on small moves, and a 0.2 bp deadband.
# These are the figures Papergainz' farm page uses; its published cycle ($8,000 x 50x, 100 pairs, 1%
# on BTC: $47,399.20 for 4,290,739 PAPER) comes out to the cent with them. Papergainz leaves out
# Papertrade's win fee (read live from `winFeeRateRaw`), which is taken from what the haircut
# leaves, so it is added here.
FARM_BASE_HAIRCUT = 0.10
FARM_KNEE = {"BTC": 1.894e-4, "ETH": 2.733e-4}
FARM_DEADBAND = 2e-5
FARM_MINT_SHARE = 0.98
FARM_MAINTENANCE = 5e-4      # a leg is wiped out this far before 1/leverage
FARM_QUEUE_ROOM = 3e-3       # room past the exit for a close waiting in Papertrade's queue
# Papertrade's mint curve since contract set 2 (2026-10-21): a loss with basis g mints
# supply * (e^(c*g) - 1), c set once by activateRebate() and fixed (docs.papertrade.xyz/how/mint-curve).
# No contract this helper reads exposes rebateC36(); the documented c matched live mints to the cent
# on 2026-12-04. While Papertrade's LP is below zero, the part of a loss refilling it counts up to 5x.
FARM_MINT_C = 1.101e-9


def _farm_wipeout(leverage):
    return max(2 * FARM_DEADBAND, 1 / leverage - FARM_MAINTENANCE)


def _paper_minted(basis_usd):
    """PAPER a loss with this basis mints now, by Papertrade's curve on today's supply; None when the
    supply cannot be read. The 1x rate: a deficit in Papertrade's LP can only raise it."""
    try:
        cfg = config()
        if not cfg.get("paperToken"):
            return None
        supply = _uint(cfg["paperToken"], "totalSupply()") / WAD
    except Refused:
        return None
    return supply * math.expm1(FARM_MINT_C * basis_usd)


def _farm_wallet():
    """Where a farm should run. PAPER cannot leave the wallet it is minted in, so the owner's main
    wallet, when Butler can sign for it by itself; otherwise a wallet of its own, whose PAPER stays
    there for good."""
    if IN_DUTY:
        return None, None
    try:
        approval = _signer().get("approval")
    except Refused:
        approval = None
    if approval == "auto":
        return "main", ("Your main wallet signs for Butler by itself, so the farm can run there and its PAPER lands "
                        "with your other PAPER. It can run on a wallet of its own instead if you prefer, but its PAPER "
                        "would then stay in that wallet for good.")
    return "own", ("Butler cannot sign for your main wallet by itself, so a farm there would stop at its first "
                   "open. It can run on a wallet of its own instead, but PAPER cannot be moved between wallets: "
                   "the PAPER it mints stays in that wallet for good (it can be staked there).")


def farm_quote(owner, market, margin, leverage, move_pct, budget):
    """The farm ticket: what one cycle (a long and a short) costs and mints at these settings, and how
    many cycles the budget buys. Signs nothing."""
    margin, leverage = _margin(margin), _leverage(leverage)
    move_pct, budget = float(_positive(move_pct, "--move")), float(_positive(budget, "--budget"))
    mids = _mids()
    mk = markets(mids)
    m = next((x for x in mk["markets"] if x["symbol"].upper() == str(market).upper()), None)
    if not m or m["symbol"] not in FARM_KNEE:
        raise Refused(f"a farm runs on {' or '.join(FARM_KNEE)}, not {market}")
    if mk["tradingPaused"] or not m["openable"]:
        raise Refused(f"{m['symbol']} is not open for new positions now")
    move = move_pct / 100
    if not 0.0005 <= move <= 0.1:
        raise Refused("the move per cycle must be 0.05% to 10%")
    if margin < mk["minMarginUsd"]:
        raise Refused(f"margin per leg must be at least ${mk['minMarginUsd']:g}")
    if not 1 <= leverage <= min(m["maxLeverage"], 1000):
        raise Refused(f"leverage must be 1 to {m['maxLeverage']}")
    notional = margin * leverage
    if notional < mk["minPositionUsd"]:
        raise Refused(f"each leg is ${notional:,.0f}; Papertrade's minimum is ${mk['minPositionUsd']:,.0f}: raise "
                      f"leverage to {int(-(-mk['minPositionUsd'] // margin))}x or margin to "
                      f"${int(-(-mk['minPositionUsd'] // leverage))}")
    if notional > m["maxPositionUsd"]:
        raise Refused(f"each leg must be at most ${m['maxPositionUsd']:,.0f}")
    wipeout = _farm_wipeout(leverage)
    if wipeout <= move:
        raise Refused(f"at {leverage}x the losing leg is wiped out at about {wipeout * 100:.2f}%, before the "
                      f"{move_pct:g}% exit: lower the leverage to {int(1 / (move + FARM_MAINTENANCE))}x or less")
    uses = 2 * margin
    if mk["winFeeRate"] is None:
        raise Refused("cannot read Papertrade's win fee, so a cycle's cost is unknown")
    knee = FARM_KNEE[m["symbol"]]
    kept = (move - FARM_DEADBAND) * (1 - FARM_BASE_HAIRCUT) / (1 + knee / move) * (1 - mk["winFeeRate"])
    loss, gain = move * notional, kept * notional
    cost = loss - gain
    if budget < cost:
        raise Refused(f"a budget of ${budget:,.2f} is less than one cycle (${cost:,.2f})")
    # The duty stops once a cycle no longer fits in availableUsd, and each cycle's cost comes out of
    # it, so the whole budget runs only on the cycle's hold plus the budget.
    funds = round(uses + budget, 2)
    available = holdings(owner, None, {x["id"]: x for x in mk["markets"]}, mids)["availableUsd"]
    paper = _paper_minted(loss * FARM_MINT_SHARE)
    rate = round(paper / (loss * FARM_MINT_SHARE), 2) if paper else None
    farm_wallet, farm_wallet_why = _farm_wallet()
    safe = int(1 / (move + FARM_MAINTENANCE + FARM_QUEUE_ROOM))
    cycles = int(budget // cost)
    mid = float(mids.get(m["symbol"], 0) or 0)
    warnings = []
    if leverage > safe:
        warnings.append(f"At {leverage}x the losing leg is wiped out only {(wipeout - move) * 100:.2f}% past the "
                        f"exit. The farm looks once a minute and Papertrade's queue can hold a close for minutes "
                        f"(20 once), so a fast move can wipe it out first. {safe}x or lower leaves "
                        f"{FARM_QUEUE_ROOM * 100:.1f}% of room.")
    room = {"long": m["longRoomUsd"], "short": m["shortRoomUsd"]}
    full = [side for side in room if room[side] is not None and room[side] < notional]
    if full:
        left = " and ".join(f"${max(0.0, room[side]):,.0f} of {side}s" for side in full)
        warnings.append(f"Papertrade is full on {m['symbol']} {' and '.join(x + 's' for x in full)} right now: each "
                        f"leg is ${notional:,.0f}, and there is room for {left}. The farm waits and starts once "
                        f"both sides have room, which may take a while.")
    if available + 1e-9 < funds:
        plan = deposit_plan(owner, target=funds)
        fit = max(0, int((available - uses) // cost) + 1) if available >= uses else 0
        warnings.append(f"Only about {fit} of the {cycles} cycles fit in your ${available:,.2f}: the farm stops once "
                        f"a cycle's ${uses:,.2f} no longer fits. Deposit at least ${plan['sendAtLeastUsd']:g} first "
                        f"to run the whole budget (a farm on its own wallet: fund it with {_money(funds)}).")
    if paper is None:
        warnings.append("PAPER's supply could not be read, so the PAPER a cycle mints is unknown right now.")
    return {
        "market": m["symbol"], "marginPerLegUsd": margin, "leverage": leverage, "movePct": move_pct,
        "budgetUsd": budget, "notionalPerLegUsd": round(notional, 2), "cycleHoldsUsd": round(uses, 2),
        "losingLegsPayUsd": round(loss, 2), "winningLegsKeepUsd": round(gain, 2),
        "winningKeepsPct": round(gain / loss * 100, 1), "winFeePct": round(mk["winFeeRate"] * 100, 2),
        "costPerCycleUsd": round(cost, 2), "paperPerCycle": round(paper) if paper else None,
        "paperPerUsdLost": rate, "costPer1kPaperUsd": round(cost / paper * 1000, 2) if paper else None,
        "availableUsd": available, "farmNeedsUsd": funds, "cyclesForBudget": cycles,
        "paperForBudget": round(paper * cycles) if paper else None, "markPrice": mid or None,
        "exitUpPrice": round(mid * (1 + move), 2) if mid else None,
        "exitDownPrice": round(mid * (1 - move), 2) if mid else None,
        "wipedOutAtMovePct": round(wipeout * 100, 2), "safeLeverage": safe,
        "summary": (f"Each cycle costs {_money(cost)} for {round(paper):,} PAPER." if paper else
                    f"Each cycle costs {_money(cost)}; the PAPER it mints could not be read right now."),
        "breakEvenUsdPerPaper": round(cost / paper, 5) if paper else None,
        "breakEven": (f"It is worth it only if PAPER is worth more than {cost / paper * 100:.2f} cents to you. "
                      "This buys PAPER with fees; it is not a return, and I can't tell you what PAPER is worth."
                      if paper else
                      "This buys PAPER with fees; it is not a return, and I can't tell you what PAPER is worth."),
        "badCase": (f"If {m['symbol']} moves more than {wipeout * 100:.2f}% before a close goes through, the losing "
                    f"leg is wiped out: up to {_money(margin)} that cycle instead of {_money(cost)}, even past "
                    "your budget. Papertrade's queue can hold a close for minutes, so this can happen even after "
                    "the farm has sent it."),
        "warnings": warnings,
        "paperNote": ("PAPER per cycle is Papertrade's own rule on today's supply. While Papertrade's pool is in "
                      "deficit a loss can mint up to 5x more; it never mints less."),
        "farmWallet": farm_wallet, "farmWalletWhy": farm_wallet_why,
        "paperStays": ("PAPER can't be transferred: it stays in the wallet the farm runs on, where it can only be "
                       "staked, never sent to another wallet."),
    }


# ---- command line --------------------------------------------------------------------------

def main(argv):
    p = argparse.ArgumentParser(prog="papertrade.py")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("markets")
    sub.add_parser("config").add_argument("--refresh", action="store_true")

    def owned(name):
        x = sub.add_parser(name)
        x.add_argument("--owner", help="the wallet in play; read from `bevo-wallet signer` when left out")
        return x

    for name in ("account", "status", "staking"):
        owned(name)
    for name in ("quote", "open"):
        o = owned(name)
        o.add_argument("--market", required=True)
        o.add_argument("--side", required=True, choices=["long", "short"])
        o.add_argument("--margin", required=True, help="USD of the wallet's own money in it")
        o.add_argument("--leverage", required=True)
        if name == "open":
            o.add_argument("--key", required=True)
    op = owned("open-pair")
    op.add_argument("--market", required=True)
    op.add_argument("--margin", required=True, help="USD of margin on each leg")
    op.add_argument("--leverage", required=True)
    op.add_argument("--first", choices=["long", "short"], default="long",
                    help="the leg sent first: the side with less room under Papertrade's cap")
    op.add_argument("--key", required=True)
    c = owned("close")
    c.add_argument("--ids", help="comma-separated position ids, at most 12")
    c.add_argument("--market")
    c.add_argument("--all", action="store_true")
    c.add_argument("--key", required=True)
    owned("setup").add_argument("--key", required=True)
    cf = owned("confirm")
    cf.add_argument("--key", required=True)
    cf.add_argument("--signature", required=True)
    dp = owned("deposit-plan")
    dp.add_argument("--amount", help="USDC to send from Base")
    dp.add_argument("--target", help="USDC needed available after it lands")
    de = owned("deposit")
    de.add_argument("--amount", required=True)
    de.add_argument("--target")
    de.add_argument("--key", required=True)
    dc = sub.add_parser("deposit-check")
    dc.add_argument("--owner", required=True)
    dc.add_argument("--amount", required=True)
    dc.add_argument("--since", required=True)
    dc.add_argument("--to", required=True)
    dc.add_argument("--before", default="0")
    wd = owned("withdraw")
    wd.add_argument("--amount", help="USDC, at least 10")
    wd.add_argument("--all", action="store_true", help="everything free now, less the one-time activation fee")
    wd.add_argument("--key", required=True)
    wd.add_argument("--another", action="store_true",
                    help="send it although an earlier withdrawal may still be on its way; only once the owner knows")
    for name in ("stake", "unstake"):
        st = owned(name)
        st.add_argument("--amount", help="PAPER")
        st.add_argument("--all", action="store_true")
        st.add_argument("--key", required=True)
    owned("claim").add_argument("--key", required=True)
    for name in ("history", "cashflows"):
        hp = owned(name)
        hp.add_argument("--limit", type=int, default=20, help=f"newest first, at most {HISTORY_MAX}")
    it = owned("intents")
    it.add_argument("--intent", help="an intentId")
    owned("intent").add_argument("--key", required=True)
    rd = owned("ready")
    rd.add_argument("--need", required=True, help="dollars the next open needs free at Papertrade")
    rd.add_argument("--deposit", help="what to bridge in when short; the shortfall plus fees by default")
    rd.add_argument("--key", required=True, help="the duty's own key for its setup; one send per step per key")
    fq = owned("farm-quote")
    fq.add_argument("--market", required=True)
    fq.add_argument("--margin", required=True, help="USD of margin per leg")
    fq.add_argument("--leverage", required=True)
    fq.add_argument("--move", required=True, help="percent; both legs close at +/- this")
    fq.add_argument("--budget", required=True, help="USD; the farm stops once it has lost this much")
    a = p.parse_args(argv)

    if a.cmd == "markets":
        return markets()
    if a.cmd == "config":
        return config(refresh=a.refresh)
    owner = _owner(a.owner)
    out = _run(a, owner)
    if IN_DUTY and a.cmd in ("status", "ready"):
        out["walletScope"] = "main" if ON_MAIN else "duty"
    if IN_DUTY and out.get("needsApproval") and out.get("typedDataFile"):
        out = _hands_free(owner, out)
    return out


def _run(a, owner):
    if a.cmd == "account":
        return account(owner)
    if a.cmd == "status":
        return key_status(owner)
    if a.cmd == "staking":
        return staking(owner)
    if a.cmd == "quote":
        return quote(owner, a.market, a.side, a.margin, a.leverage)[0]
    if a.cmd == "open-pair":
        return open_pair_prepare(owner, a.market, a.margin, a.leverage, a.first, a.key)
    if a.cmd == "open":
        return open_prepare(owner, a.market, a.side, a.margin, a.leverage, a.key)
    if a.cmd == "close":
        return close_prepare(owner, a.ids, a.market, a.all, a.key)
    if a.cmd == "setup":
        return setup(owner, a.key)
    if a.cmd == "confirm":
        return confirm(owner, a.key, a.signature)
    if a.cmd == "deposit-plan":
        return deposit_plan(owner, a.amount, a.target)
    if a.cmd == "deposit":
        return deposit(owner, a.amount, a.target, a.key)
    if a.cmd == "deposit-check":
        return deposit_check(owner, a.amount, a.since, a.to, a.before)
    if a.cmd == "withdraw":
        if bool(a.amount) == a.all:
            raise Refused("withdraw takes exactly one of --amount <USDC> or --all")
        return withdraw(owner, a.amount, a.all, a.key, a.another)
    if a.cmd in ("stake", "unstake", "claim"):
        primary = {"stake": "Stake", "unstake": "Unstake", "claim": "Claim"}[a.cmd]
        return paper_prepare(owner, primary, getattr(a, "amount", None), getattr(a, "all", False), a.key)
    if a.cmd == "history":
        return history(owner, a.limit)
    if a.cmd == "cashflows":
        return cashflows(owner, a.limit)
    if a.cmd == "intents":
        return intents(owner, a.intent)
    if a.cmd == "intent":
        return intent_by_key(owner, a.key)
    if a.cmd == "ready":
        return ready(owner, a.need, a.deposit, a.key)
    if a.cmd == "farm-quote":
        return farm_quote(owner, a.market, a.margin, a.leverage, a.move, a.budget)
    raise Refused(f"unknown command {a.cmd}")


def cli(argv, write=print):
    """One command's answer as one JSON object, `ok` first; a refusal is `{"ok": false, ...}` on stdout
    as well as its `error:` line on stderr, with exit 1."""
    try:
        try:
            out = main(argv)
        except ArithmeticError:
            raise Refused("a figure given is too large or too small to work with; nothing was done")
    except Refused as e:
        write(json.dumps({"ok": False, "error": {"code": "refused", "message": str(e)}}))
        sys.stderr.write(f"error: {e}\n")
        return 1
    write(json.dumps({"ok": True, **out} if isinstance(out, dict) else {"ok": True, "data": out}))
    return 0


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
