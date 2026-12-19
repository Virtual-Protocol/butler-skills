"""What every paradex.py command shares: Butler's own commands, Paradex's REST API, the trading key
in Butler's vault, the owner's approval card and the run that finishes it.

The account: the owner's EVM wallet owns its Paradex account (an `eip191` Argent account Paradex
derives from the wallet, the very account Butler's server used before this skill). Paradex takes
orders only from a Stark-curve SUBKEY. This skill makes one per wallet, registers it once with the
owner's sign-in cards (`acp wallet sign-message`), and keeps it in Butler's vault as
`paradex.<wallet>` (session.mjs), never in a file. A subkey cannot withdraw, transfer or manage
keys: money leaves Paradex only on a transaction the owner's wallet signs.

The approval card: each trade or cancel is typed data (`VenueAction`) the owner's wallet signs on a
card. It is signed by nothing on-chain; this skill checks the signature recovers to the wallet over
exactly the action it stored before acting.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import base64
import hashlib
import hmac
import http.client
import io
import ssl
import threading
import urllib.error
import urllib.parse
import urllib.request

import stark

USER_AGENT = "butler-paradex-trade/0.1"
BASE = 8453
ADDRESS = re.compile(r"^0x[0-9a-fA-F]{40}$")
#: Set by --auto-execute: a duty's own wallet signs its cards hands-free.
AUTO_EXECUTE = False


class Unreadable(RuntimeError):
    """A read failed; nothing was filed."""


class Refused(RuntimeError):
    """This cannot be done as asked; nothing was filed."""


class Unsigned(Refused):
    """The owner's card was rejected or expired unsigned: nothing was done, and nobody needs telling."""


class SignRefused(Refused):
    """The server would not put a message on a card for the wallet to sign: nothing was filed."""


class OptionUnknown(Unreadable):
    """The Butler runtime refused an option it does not know, itself, before anything reached the server."""


class ServerRefused(Unreadable):
    """The server answered a command with an HTTP error; `body` is the runtime's JSON for it."""

    def __init__(self, message, body):
        super().__init__(message)
        self.body = body


class Unsupported(Refused):
    """This Butler's runtime or server does not know the request yet: nothing was filed."""


_URLOPEN = urllib.request.urlopen
_IDLE = {}
_IDLE_LOCK = threading.Lock()
#: A connection idle longer than this is not reused for a request that is not a GET: the venue may have
#: dropped it, and a request that fails on a dropped connection is never sent twice.
REUSE_SEND_SEC = 5


class _Answer(io.BytesIO):
    def __init__(self, body, status, headers):
        super().__init__(body)
        self.status, self.headers = status, headers


def urlopen(req, timeout=20):
    """`urllib.request.urlopen` over kept-alive HTTPS connections: a venue's TLS handshake once a run,
    not once a call (about 0.45 s a call cold, half that warm)."""
    if urllib.request.urlopen is not _URLOPEN or not req.full_url.startswith("https://"):
        # A test's fake, or a plain-HTTP harness.
        return urllib.request.urlopen(req, timeout=timeout)
    parts = urllib.parse.urlsplit(req.full_url)
    path = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    method = req.get_method()
    headers = dict(req.header_items())
    for attempt in (0, 1):
        with _IDLE_LOCK:
            idle = _IDLE.setdefault(parts.netloc, [])
            conn, used = idle.pop() if idle else (None, 0)
        if conn is not None and method != "GET" and time.time() - used > REUSE_SEND_SEC:
            conn.close()
            conn = None
        reused = conn is not None
        if conn is None:
            conn = http.client.HTTPSConnection(parts.netloc, timeout=timeout, context=ssl.create_default_context())
        try:
            conn.timeout = timeout
            conn.request(method, path, body=req.data, headers=headers)
            answer = conn.getresponse()
            body = answer.read()
        except (http.client.HTTPException, OSError) as exc:
            conn.close()
            if reused and method == "GET":
                continue
            raise urllib.error.URLError(exc)
        if answer.will_close:
            conn.close()
        else:
            with _IDLE_LOCK:
                _IDLE[parts.netloc].append((conn, time.time()))
        if answer.status >= 400:
            raise urllib.error.HTTPError(req.full_url, answer.status, answer.reason, answer.headers, io.BytesIO(body))
        return _Answer(body, answer.status, answer.headers)


#: The server's answer to a message it will not put on a card (a `0x` hash, while its raw-hash path is
#: off): refused before anything was filed.
SIGN_REFUSED = "SIGN_MESSAGE_REFUSED"


def run_json(argv, what):
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("could not run %s: %s" % (what, exc))
    if done.returncode != 0:
        if SIGN_REFUSED in (done.stdout or "") + (done.stderr or ""):
            raise SignRefused("the server would not file the %s card (%s); nothing was signed" % (what, SIGN_REFUSED))
        try:
            body = json.loads(done.stdout)
        except ValueError:
            body = None
        # The runtime's own refusal carries no HTTP status: the request never left it.
        if (isinstance(body, dict) and body.get("code") == "VALIDATION_ERROR" and "httpStatus" not in body
                and str(body.get("error") or "").startswith("unknown option:")):
            raise OptionUnknown("%s: %s" % (what, body["error"]))
        if isinstance(body, dict) and "httpStatus" in body:
            raise ServerRefused("%s failed: %s" % (what, str(body.get("error") or body.get("code"))[:300]), body)
        raise Unreadable("%s failed: %s" % (what, (done.stderr or done.stdout).strip()[:300]))
    # `bevo-read request` prints a status line ("approval 7: approved and done") before its JSON.
    text = done.stdout
    start = text.find("{") if not text.lstrip().startswith("{") else 0
    try:
        return json.loads(text[start:] if start >= 0 else text)
    except ValueError:
        raise Unreadable("%s did not answer JSON" % what)


def http_json(url, body=None, headers=None, not_found=None):
    """One keyless call: GET, or POST `body` as JSON."""
    sent = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if body is not None:
        sent["Content-Type"] = "application/json"
    request = urllib.request.Request(url, headers=sent, data=None if body is None else json.dumps(body).encode())
    host = urllib.parse.urlsplit(url).netloc
    try:
        with urlopen(request, timeout=20) as response:
            text = response.read().decode()
            return json.loads(text) if text.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")[:300]
        exc.close()
        if exc.code == 404 and not_found is not None:
            return not_found
        raise Unreadable("%s answered HTTP %d: %s" % (host, exc.code, detail))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Unreadable("could not reach %s: %s" % (host, exc))


#: The least a deposit takes (as Butler's server held Paradex to Derive's): below it the bridges'
#: fixed costs are not worth paying.
MIN_DEPOSIT_USD = 11


def finish(argv):
    """File an `acp trade`; its answer."""
    try:
        return run_json(argv + ["--json"], "acp trade")
    except Unreadable:
        # A card filed for manual signing answers in plain text: the ledger says what was filed.
        read = read_request(argv[argv.index("--idempotency-key") + 1], "trade")
        if not read.get("approvalId"):
            raise
        return {"status": "pending_approval", "approvalId": read["approvalId"]}



_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
       0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
       0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
       0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
       0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M = (1 << 64) - 1


def _rol(v, n):
    return ((v << n) | (v >> (64 - n))) & _M if n else v


def _keccak_f(a):
    for rc in _RC:
        c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
        a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rol(a[x][y], _ROT[x][y])
        a = [[b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
        a[0][0] ^= rc
    return a


def keccak256(data):
    rate = 136
    msg = bytearray(data) + b"\x01"
    msg += b"\x00" * ((-len(msg)) % rate)
    msg[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            x, y = i % 5, i // 5
            a[x][y] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        a = _keccak_f(a)
    out = b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))
    return out


P = 2 ** 256 - 2 ** 32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % P == 0:
        return None
    if p == q:
        lam = 3 * p[0] * p[0] * pow(2 * p[1], P - 2, P) % P
    else:
        lam = (q[1] - p[1]) * pow(q[0] - p[0], P - 2, P) % P
    x = (lam * lam - p[0] - q[0]) % P
    return x, (lam * (p[0] - x) - p[1]) % P


def _jdouble(p):
    x, y, z = p
    if not y:
        return (0, 0, 0)
    ysq = y * y % P
    s = 4 * x * ysq % P
    m = 3 * x * x % P
    nx = (m * m - 2 * s) % P
    return nx, (m * (s - nx) - 8 * ysq * ysq) % P, 2 * y * z % P


def _jadd(p, q):
    if not p[2]:
        return q
    if not q[2]:
        return p
    z1z1, z2z2 = p[2] * p[2] % P, q[2] * q[2] % P
    u1, u2 = p[0] * z2z2 % P, q[0] * z1z1 % P
    s1, s2 = p[1] * q[2] * z2z2 % P, q[1] * p[2] * z1z1 % P
    if u1 == u2:
        return _jdouble(p) if s1 == s2 else (0, 0, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    h2 = h * h % P
    h3 = h * h2 % P
    nx = (r * r - h3 - 2 * u1 * h2) % P
    return nx, (r * (u1 * h2 - nx) - s1 * h3) % P, h * p[2] * q[2] % P


def _mul(k, point=G):
    """k x point, in Jacobian coordinates (one inversion, not one per step); None at infinity."""
    out, add = (0, 0, 0), (point[0], point[1], 1)
    while k:
        if k & 1:
            out = _jadd(out, add)
        add = _jdouble(add)
        k >>= 1
    if not out[2]:
        return None
    zinv = pow(out[2], P - 2, P)
    return out[0] * zinv * zinv % P, out[1] * zinv * zinv * zinv % P


def checksummed(address):
    """EIP-55: a SIWE message names its address only so."""
    raw = address[2:].lower()
    digest = keccak256(raw.encode()).hex()
    return "0x" + "".join(c.upper() if c.isalpha() and int(digest[i], 16) >= 8 else c for i, c in enumerate(raw))


def address_of(key):
    """The checksummed address of a private key (int)."""
    x, y = _mul(key)
    return checksummed("0x" + keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[-20:].hex())


def _nonce(key, digest):
    """RFC 6979 with HMAC-SHA256: the same k every signer uses for this key and hash."""
    x = key.to_bytes(32, "big")
    h = (int.from_bytes(digest, "big") % N).to_bytes(32, "big")
    k, v = b"\x00" * 32, b"\x01" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        n = int.from_bytes(v, "big")
        if 1 <= n < N:
            return n
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def eip191_digest(text):
    data = text.encode()
    return keccak256(b"\x19Ethereum Signed Message:\n" + str(len(data)).encode() + data)


def sign_digest(key, digest):
    """ECDSA over a 32-byte digest by a private key (int): 0x + r, s, v (27/28), low-s."""
    k = _nonce(key, digest)
    rx, ry = _mul(k)
    r = rx % N
    s = pow(k, N - 2, N) * (int.from_bytes(digest, "big") + r * key) % N
    recid = (ry & 1) | (2 if rx >= N else 0)
    if s > N // 2:
        s, recid = N - s, recid ^ 1
    return "0x" + r.to_bytes(32, "big").hex() + s.to_bytes(32, "big").hex() + "%02x" % (27 + recid)


def sign_message(key, text):
    """EIP-191 personal_sign of `text` by a private key (int)."""
    return sign_digest(key, eip191_digest(text))


def recover_address(digest, signature):
    """The checksummed address that made `signature` over `digest`, or None when it recovers nothing."""
    raw = str(signature or "")
    if not re.match(r"^0x[0-9a-fA-F]{130}$", raw):
        return None
    r, s, v = int(raw[2:66], 16), int(raw[66:130], 16), int(raw[130:], 16)
    v = v - 27 if v >= 27 else v
    if not (0 < r < N and 0 < s < N) or v not in (0, 1):
        return None
    y2 = (pow(r, 3, P) + 7) % P
    y = pow(y2, (P + 1) // 4, P)
    if y * y % P != y2:
        return None
    if y & 1 != v:
        y = P - y
    e = int.from_bytes(digest, "big") % N
    r_inv = pow(r, N - 2, N)
    point = _add(_mul(s * r_inv % N, (r, y)), _mul((-e * r_inv) % N))
    if point is None:
        return None
    x, y = point
    return checksummed("0x" + keccak256(x.to_bytes(32, "big") + y.to_bytes(32, "big"))[-20:].hex())


def _word(value):
    return (value % (1 << 256)).to_bytes(32, "big")



def recover_public_key(digest, signature):
    """The uncompressed public key (0x04 + x + y) that made `signature` over `digest`, or None.
    Paradex's onboarding takes the wallet's public key, which Butler never hands out: it is
    recovered from the onboarding signature itself and checked to be the wallet's."""
    raw = str(signature or "")
    if not re.match(r"^0x[0-9a-fA-F]{130}$", raw):
        return None
    r, s, v = int(raw[2:66], 16), int(raw[66:130], 16), int(raw[130:], 16)
    v = v - 27 if v >= 27 else v
    if not (0 < r < N and 0 < s < N) or v not in (0, 1):
        return None
    y2 = (pow(r, 3, P) + 7) % P
    y = pow(y2, (P + 1) // 4, P)
    if y * y % P != y2:
        return None
    if y & 1 != v:
        y = P - y
    e = int.from_bytes(digest, "big") % N
    r_inv = pow(r, N - 2, N)
    point = _add(_mul(s * r_inv % N, (r, y)), _mul((-e * r_inv) % N))
    if point is None:
        return None
    return "0x04" + point[0].to_bytes(32, "big").hex() + point[1].to_bytes(32, "big").hex()


# --- Paradex's REST API -----------------------------------------------------------------------------

PARADEX_API = "https://api.prod.paradex.trade"
#: The SIWE domain and URI Paradex accepts on mainnet.
SIWE_DOMAIN = "app.paradex.trade"
#: Every subkey this skill registers carries this name. Butler's server named its own `butler`; that
#: one is left alone (a new key takes a slot of its own).
SUBKEY_NAME = "butler-skill"
#: Interactive: Paradex then treats the orders as Retail, the only flow that may take the RPI quotes
#: that are most of an options book.
INTERACTIVE = "interactive"
#: A subkey's sign-in may be used for this long; its JWT itself lives 5 minutes.
AUTH_SIGNATURE_SEC = 24 * 3600
JWT_MARGIN_SEC = 90
#: A sign-in message is good this long. Paradex refuses one whose expirationTime is more than 300 s
#: after issuedAt (401 EVM_SIGNATURE_VERIFICATION_FAILED), so its card must be approved within it.
SIWE_TTL_SEC = 5 * 60
RATE_RETRIES = 3


class ParadexError(Unreadable):
    """Paradex answered with an error (`answered`: it refused, nothing it was asked happened) or could
    not be reached (`status` 0, or 5xx: it may have)."""

    def __init__(self, method, path, status, code, message):
        super().__init__("Paradex %s %s: %s%s" % (method, path.split("?")[0], "%d " % status if status else "",
                                                  ("%s %s" % (code or "", message)).strip()))
        self.status, self.code, self.detail = status, code, message
        self.answered = 400 <= status < 500


def paradex_request(method, path, jwt=None, headers=None, body=None, query=None):
    """One Paradex call; JSON back. A GET Paradex asks to slow down (429) is retried; nothing else is."""
    url = PARADEX_API + path + ("?" + urllib.parse.urlencode(query) if query else "")
    sent = {"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    if body is not None:
        sent["Content-Type"] = "application/json"
    if jwt:
        sent["Authorization"] = "Bearer " + jwt
    for attempt in range(RATE_RETRIES + 1):
        request = urllib.request.Request(url, headers=sent, method=method,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urlopen(request, timeout=20) as response:
                text = response.read().decode()
                return json.loads(text) if text.strip() else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            exc.close()
            try:
                parsed = json.loads(detail)
            except ValueError:
                parsed = {}
            code = parsed.get("error") if isinstance(parsed, dict) and isinstance(parsed.get("error"), str) else None
            message = parsed.get("message") if isinstance(parsed, dict) and isinstance(parsed.get("message"), str) \
                else detail[:200]
            if exc.code == 429 and method == "GET" and attempt < RATE_RETRIES:
                time.sleep(1.0 + attempt)
                continue
            raise ParadexError(method, path, exc.code, code, message)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise ParadexError(method, path, 0, None, "could not reach Paradex (%s)" % exc)


_CONFIG = {}


def paradex_config():
    """Paradex's chain ids, its node and Paraclear, read once a run."""
    if "value" not in _CONFIG:
        value = paradex_request("GET", "/v1/system/config")
        if not value.get("starknet_chain_id") or not value.get("l1_chain_id"):
            raise Unreadable("Paradex sent no chain ids")
        _CONFIG["value"] = value
    return _CONFIG["value"]


class ForeignAccount(Refused):
    """The wallet already has a Paradex account of another kind (a Stark key derived in Paradex's own
    app), which Butler did not open and cannot reach."""


def onboarding(wallet):
    """Keyless: the Paradex account an EVM wallet owns, and whether Paradex has opened it."""
    try:
        body = paradex_request("GET", "/v1/onboarding",
                               query={"account_signer_type": "eip191", "eth_address": wallet})
    except ParadexError as exc:
        if exc.status == 400 and "already linked" in str(exc.detail):
            raise ForeignAccount("this wallet already has a Paradex account opened in Paradex's own app (a Stark "
                                 "key it derived), which Butler cannot reach")
        raise
    address = str(body.get("address") or "")
    if not re.match(r"^0x[0-9a-fA-F]+$", address):
        raise Unreadable("Paradex returned no account address")
    return {"address": address, "exists": body.get("exists") is True}


def _iso(sec):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(sec))


def siwe_message(wallet, statement, l1_chain_id, now=None, expires=True):
    """A SIWE (ERC-4361) message for Paradex. `Paradex Onboarding` carries no expiry, as Paradex's
    own SDK sends it; Paradex refuses any message it has already seen."""
    now = int(time.time() if now is None else now)
    lines = ["%s wants you to sign in with your Ethereum account:" % SIWE_DOMAIN, checksummed(wallet), "",
             statement, "", "URI: https://%s" % SIWE_DOMAIN, "Version: 1", "Chain ID: %s" % l1_chain_id,
             "Nonce: %s" % os.urandom(16).hex(), "Issued At: %s" % _iso(now)]
    if expires:
        lines.append("Expiration Time: %s" % _iso(now + SIWE_TTL_SEC))
    return "\n".join(lines)


def siwe_expired(message, now=None):
    found = re.search(r"^Expiration Time: (\S+)$", message, re.M)
    if not found:
        return False
    import calendar
    at = calendar.timegm(time.strptime(found.group(1), "%Y-%m-%dT%H:%M:%SZ"))
    return (time.time() if now is None else now) >= at


def siwe_headers(account, message, signature):
    return {"PARADEX-STARKNET-ACCOUNT": account, "PARADEX-EVM-SIGNATURE": signature,
            "PARADEX-SIWE-MESSAGE": base64.b64encode(message.encode()).decode()}


# --- the trading key, in Butler's vault ------------------------------------------------------------

#: What this skill keeps on disk: approvals waiting for the owner and their locks. Never a key.
#: Where an order was placed from, kept so an expiry notice can say so; one file per wallet and option.
PLACED_FROM_CAP = 2000
DUTY_SESSION = re.compile(r"^agent:main:bevo:duty:([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$")


def placed_from():
    """Where this run was started from, read only from the environment: a duty's run is
    {"dutyId": uuid}, a chat's {"sessionKey": key}, anything else None."""
    duty = DUTY_SESSION.match(os.environ.get("BEVO_SESSION_ID") or "")
    if duty:
        return {"dutyId": duty.group(1).lower()}
    key = (os.environ.get("BEVO_TURN_SESSION_KEY") or "").strip()
    return {"sessionKey": key} if key and len(key) <= 200 else None


def _placed_dir():
    base = os.environ.get("BEVO_SKILL_DATA_DIR")
    return os.path.join(base, "paradex-trade", "placed-from") if base else None


def _placed_path(directory, wallet, instrument):
    name = hashlib.sha256(("%s|%s" % (str(wallet).lower(), instrument)).encode()).hexdigest()[:32]
    return os.path.join(directory, name + ".json")


def remember_placed_from(wallet, instrument, until):
    """Keep where an order for `instrument` came from, one file per wallet and instrument, until
    `until` (unix seconds). Expired files are pruned and at most PLACED_FROM_CAP are kept. Nothing
    happens without BEVO_SKILL_DATA_DIR or a known source; a failure to write never fails the trade."""
    directory, source = _placed_dir(), placed_from()
    if not directory or not source:
        return
    now = time.time()
    try:
        os.makedirs(directory, mode=0o700, exist_ok=True)
        path = _placed_path(directory, wallet, instrument)
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w") as f:
            json.dump({"placedFrom": source, "at": now, "until": until}, f)
        os.replace(tmp, path)
        kept = []
        for entry in os.listdir(directory):
            if not entry.endswith(".json"):
                continue
            full = os.path.join(directory, entry)
            try:
                with open(full) as f:
                    row = json.load(f)
                if float(row["until"]) < now:
                    os.remove(full)
                else:
                    kept.append((float(row["at"]), full))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        for _, full in sorted(kept)[:max(0, len(kept) - PLACED_FROM_CAP)]:
            os.remove(full)
    except OSError:
        return


def placed_from_of(wallet, instrument):
    directory = _placed_dir()
    if not directory:
        return None
    try:
        with open(_placed_path(directory, wallet, instrument)) as f:
            row = json.load(f)
        source = row["placedFrom"]
        if float(row["until"]) >= time.time() and isinstance(source, dict) and len(source) == 1:
            return source
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return None


STATE_DIR = os.environ.get("PARADEX_TRADE_HOME") or os.path.expanduser("~/.paradex-trade")
SESSION_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session.mjs")
#: In a duty, the vault item is labelled as a duty wallet's.
IN_DUTY = False
VAULT_REFUSALS = {
    "signer_missing": "this Butler's vault cannot be reached (no BEVO_SIGNER); nothing was done",
    "signer_outdated": "this Butler's image keeps no venue credentials in its vault; it must be redeployed. "
                       "Nothing was done",
    "vault_forbidden": "Butler's vault refused it here (a teardown reads only); nothing was done",
    "vault_full": "Butler's vault is full; nothing was done",
}


#: A Butler wallet other than the owner's main one (a duty's own), set by --wallet.
WALLET = {"override": None}


#: How long the owner's wallet, read once from `bevo-read me`, is reused: a stale one fails safe,
#: since every approval is checked against the wallet that signed it.
OWNER_TTL_SEC = 24 * 3600


def duty_signer():
    """In a duty's run, the wallet Butler's server signs with there: (its address, "duty" for the duty's own
    or "main" for the owner's). None outside a duty. An answer that does not say stops the command, so
    nothing acts on a guess."""
    if not os.environ.get("BEVO_SERVICE_ID"):
        return None
    got = run_json(["bevo-wallet", "signer", "--json"], "bevo-wallet signer")
    address, scope = str(got.get("signerWallet") or ""), got.get("walletScope")
    if not ADDRESS.match(address) or scope not in ("duty", "main"):
        raise Unreadable("Butler did not say which wallet this duty signs with; nothing was done")
    return checksummed(address), scope


def wallet_of_owner():
    """The owner's own EVM wallet, the one Paradex knows them by, or --wallet's."""
    if WALLET["override"]:
        return checksummed(WALLET["override"])
    return checksummed(owner_profile()["wallet"])


def owner_profile():
    """`bevo-read me`'s wallet and app language, kept a day: a stale wallet fails safe, since every
    approval is checked against the wallet that signed it."""
    path = os.path.join(STATE_DIR, "owner.json")
    try:
        with open(path) as fh:
            kept = json.load(fh)
        if time.time() - kept["at"] < OWNER_TTL_SEC and ADDRESS.match(kept["wallet"]) and "locale" in kept:
            return kept
    except (OSError, ValueError, KeyError, TypeError):
        pass
    body = run_json(["bevo-read", "me"], "bevo-read me")
    user = body.get("user") or {}
    wallet = str(user.get("agentWalletAddress") or "")
    if not ADDRESS.match(wallet):
        raise Unreadable("bevo-read me named no wallet")
    kept = {"wallet": wallet, "locale": user.get("locale"), "at": time.time()}
    try:
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        with open(path, "w") as fh:
            json.dump(kept, fh)
    except OSError:
        pass
    return kept


_LANG = {}


def lang():
    """en, ko or zh: the owner's app language for the words on a card or a note; English when unknown.
    Read once a run: a failed read is English for the rest of it, not a read per word."""
    if STATE_DIR not in _LANG:
        try:
            code = str(owner_profile().get("locale") or "en").lower()
        except Exception:  # noqa: BLE001 - an unread language is English, never a lost card or note
            code = "en"
        _LANG[STATE_DIR] = code[:2] if code[:2] in WORDS else "en"
    return _LANG[STATE_DIR]


#: Every word the owner reads on a card or in a background note, by app language. A card's signed
#: field names stay English (the server takes ASCII names only); what they say is the owner's.
WORDS = {
    "en": {
        "act_open": "Sell {amount} {name} (opens a put)", "act_buy": "Buy {amount} {name}",
        "act_sellback": "Sell back {amount} {name}", "act_buyback": "Buy back {amount} {name}",
        "act_cancel": "Cancel resting order {id}",
        "order_rfq": "RFQ: the best maker quote inside the bound, all or nothing",
        "order_sell": "{kind} limit sell {amount} at {price} or more per contract{ro}",
        "order_buy": "{kind} limit buy {amount} at {price} or less per contract{ro}",
        "reduce_only": ", reduce-only",
        "recv_min": "At least {usd} after fees", "recv_price": "${price} per contract or more, before fees",
        "pay_max": "At most {usd}, fees included",
        "pay_price": "${price} per contract or less, before fees (up to {usd})",
        "coll_usdc": "{usd} USDC locked until it settles",
        "platform_fee": "None (Virtuals)", "account": "Paradex account {short}",
        "cancel_order": "{side} {size} {instrument} at {price}, {filled} filled",
        "side_BUY": "Buy", "side_SELL": "Sell",
        "purpose_open": "Approve this Paradex sale", "purpose_buy": "Approve this Paradex buy",
        "purpose_close": "Approve closing this Paradex option", "purpose_cancel": "Approve cancelling a Paradex order",
        "purpose_onboard": "Open your Paradex account (Paradex onboarding; no money moves)",
        "purpose_auth": "Sign in to Paradex to set up option trading (no money moves)",
        "purpose_exit_auth": "Sign in to Paradex to bring this wallet's money home (no money moves)",
        "purpose_register": "Let Butler trade options on Paradex (a trading key that cannot withdraw)",
        "purpose_rfq": "Sign in to Paradex to turn on RFQ for your account (no money moves)",
        "purpose_withdraw": "Withdraw {amount} USDC from Paradex to your wallet {to} on Base, via Layerswap "
                            "(fee about {fee})",
        "purpose_deposit": "Deposit to Paradex",
        "purpose_withdraw_nofee": "Withdraw {amount} USDC from Paradex to your wallet {to} on Base, via "
                                  "Layerswap (a few cents' fee)",
        "L:Venue": "Venue", "L:Order": "Order", "L:You receive": "You receive", "L:You pay": "You pay",
        "L:Collateral": "Collateral", "L:Platform fee": "Platform fee", "L:Account": "Account",
        "L:Amount": "Amount", "L:To": "To", "L:Network": "Network", "L:Route": "Route", "L:Fee": "Fee",
        "n_cancelled": "Done: your {name} order on Paradex is cancelled.",
        "n_sold": "Done: Sold {size} {name} on Paradex", "n_bought": "Done: Bought {size} {name} on Paradex",
        "n_sold_back": "Done: Sold back {size} {name} on Paradex",
        "n_bought_back": "Done: Bought back {size} {name} on Paradex",
        "n_at": " at {price} each", "n_received": "; you received {usd} after fees",
        "n_cost": "; it cost {usd} with fees",
        "n_resting": "Placed on Paradex: your order for {size} {name} is on the book at your price.",
        "n_rest_left": " The other {size} is on the book at your price.",
        "n_withdrawn": "Done: {usd} left Paradex; it arrives in your wallet on Base in about a minute.",
        "n_withdrawn_arrived": "Done: {usd} left Paradex and {received} arrived in your wallet on Base.",
        "n_left": " {usd} is still on Paradex: Layerswap takes at most {max} USDC a withdrawal, so it needs "
                  "another withdrawal.",
        "n_done": "Done: what you approved on Paradex went through.",
        "n_maybe": "Stop: what you approved on Paradex may have gone through, but its outcome could not be "
                   "confirmed. Ask me to check before doing anything else.",
        "n_nothing": "Nothing was done: {why}",
        "n_unfinished": "I could not finish what you approved yet ({why}). Ask me and I will try again.",
    },
    "ko": {
        "act_open": "{name} {amount} 매도 (풋 신규)", "act_buy": "{name} {amount} 매수",
        "act_sellback": "{name} {amount} 되팔기", "act_buyback": "{name} {amount} 되사기",
        "act_cancel": "대기 주문 {id} 취소",
        "order_rfq": "RFQ: 한도 안의 최우선 마켓메이커 호가, 전량 체결 아니면 미체결",
        "order_sell": "{kind} 지정가 매도 {amount}, 계약당 {price} 이상{ro}",
        "order_buy": "{kind} 지정가 매수 {amount}, 계약당 {price} 이하{ro}",
        "reduce_only": ", 포지션 축소 전용",
        "recv_min": "수수료 후 최소 {usd}", "recv_price": "계약당 ${price} 이상, 수수료 전",
        "pay_max": "수수료 포함 최대 {usd}",
        "pay_price": "계약당 ${price} 이하, 수수료 전 (최대 {usd})",
        "coll_usdc": "{usd} USDC, 정산 시까지 묶임",
        "platform_fee": "없음 (Virtuals)", "account": "Paradex 계정 {short}",
        "cancel_order": "{instrument} {size} {side}, 가격 {price}, 체결 {filled}",
        "side_BUY": "매수", "side_SELL": "매도",
        "purpose_open": "이 Paradex 매도 승인", "purpose_buy": "이 Paradex 매수 승인",
        "purpose_close": "이 Paradex 옵션 청산 승인", "purpose_cancel": "Paradex 주문 취소 승인",
        "purpose_onboard": "Paradex 계정 개설 (Paradex 온보딩, 자금 이동 없음)",
        "purpose_auth": "옵션 거래 설정을 위한 Paradex 로그인 (자금 이동 없음)",
        "purpose_exit_auth": "이 지갑의 자금을 되돌리기 위한 Paradex 로그인 (자금 이동 없음)",
        "purpose_register": "Butler가 Paradex에서 옵션을 거래하도록 허용 (출금할 수 없는 거래 키)",
        "purpose_rfq": "계정의 RFQ를 켜기 위한 Paradex 로그인 (자금 이동 없음)",
        "purpose_withdraw": "Paradex에서 Base의 내 지갑 {to}(으)로 {amount} USDC 출금, Layerswap 경유 "
                            "(수수료 약 {fee})",
        "purpose_deposit": "Paradex에 입금",
        "purpose_withdraw_nofee": "Paradex에서 Base의 내 지갑 {to}(으)로 {amount} USDC 출금, Layerswap 경유 "
                                  "(수수료 몇 센트)",
        "L:Venue": "거래소", "L:Order": "주문", "L:You receive": "받는 금액", "L:You pay": "내는 금액",
        "L:Collateral": "담보", "L:Platform fee": "플랫폼 수수료", "L:Account": "계정",
        "L:Amount": "금액", "L:To": "받는 주소", "L:Network": "네트워크", "L:Route": "경로", "L:Fee": "수수료",
        "n_cancelled": "완료: Paradex의 {name} 주문이 취소되었습니다.",
        "n_sold": "완료: Paradex에서 {name} {size} 매도", "n_bought": "완료: Paradex에서 {name} {size} 매수",
        "n_sold_back": "완료: Paradex에서 {name} {size} 되팔기",
        "n_bought_back": "완료: Paradex에서 {name} {size} 되사기",
        "n_at": ", 개당 {price}", "n_received": ", 수수료 후 {usd} 수령", "n_cost": ", 수수료 포함 {usd} 지출",
        "n_resting": "Paradex에 주문: {name} {size} 주문이 지정한 가격으로 호가창에 있습니다.",
        "n_rest_left": " 나머지 {size}만큼은 지정한 가격으로 호가창에 있습니다.",
        "n_withdrawn": "완료: {usd}가 Paradex에서 출금되었습니다. 약 1분 후 Base의 지갑에 도착합니다.",
        "n_withdrawn_arrived": "완료: {usd}가 Paradex에서 출금되어 Base의 지갑에 {received}가 도착했습니다.",
        "n_left": " Paradex에 {usd}가 남아 있습니다. Layerswap은 출금 한 번에 최대 {max} USDC까지 받으므로 "
                  "한 번 더 출금해야 합니다.",
        "n_done": "완료: Paradex에서 승인한 작업이 처리되었습니다.",
        "n_maybe": "중지: Paradex에서 승인한 작업이 처리되었을 수 있지만 결과를 확인할 수 없습니다. "
                   "다른 작업 전에 확인을 요청해 주세요.",
        "n_nothing": "처리된 것이 없습니다: {why}",
        "n_unfinished": "승인한 작업을 아직 마치지 못했습니다 ({why}). 요청하시면 다시 시도하겠습니다.",
    },
    "zh": {
        "act_open": "卖出 {amount} {name}（开仓看跌期权）", "act_buy": "买入 {amount} {name}",
        "act_sellback": "卖回 {amount} {name}", "act_buyback": "买回 {amount} {name}",
        "act_cancel": "取消挂单 {id}",
        "order_rfq": "RFQ：限额内最优做市商报价，全部成交或不成交",
        "order_sell": "{kind} 限价卖出 {amount}，每张不低于 {price}{ro}",
        "order_buy": "{kind} 限价买入 {amount}，每张不高于 {price}{ro}",
        "reduce_only": "，仅减仓",
        "recv_min": "扣费后至少 {usd}", "recv_price": "每张不低于 ${price}，未扣费",
        "pay_max": "含费最多 {usd}",
        "pay_price": "每张不高于 ${price}，未含费（最多 {usd}）",
        "coll_usdc": "{usd} USDC，锁定至结算",
        "platform_fee": "无（Virtuals）", "account": "Paradex 账户 {short}",
        "cancel_order": "{side} {size} {instrument}，价格 {price}，已成交 {filled}",
        "side_BUY": "买入", "side_SELL": "卖出",
        "purpose_open": "批准此 Paradex 卖出", "purpose_buy": "批准此 Paradex 买入",
        "purpose_close": "批准平仓此 Paradex 期权", "purpose_cancel": "批准取消 Paradex 订单",
        "purpose_onboard": "开立您的 Paradex 账户（Paradex 开户，不涉及资金）",
        "purpose_auth": "登录 Paradex 以设置期权交易（不涉及资金）",
        "purpose_exit_auth": "登录 Paradex 以取回此钱包的资金（不涉及资金）",
        "purpose_register": "允许 Butler 在 Paradex 交易期权（交易密钥无法提现）",
        "purpose_rfq": "登录 Paradex 为您的账户开启 RFQ（不涉及资金）",
        "purpose_withdraw": "经 Layerswap 从 Paradex 提现 {amount} USDC 到您在 Base 上的钱包 {to}（费用约 {fee}）",
        "purpose_deposit": "存入 Paradex",
        "purpose_withdraw_nofee": "经 Layerswap 从 Paradex 提现 {amount} USDC 到您在 Base 上的钱包 {to}（费用几美分）",
        "L:Venue": "交易所", "L:Order": "订单", "L:You receive": "您收到", "L:You pay": "您支付",
        "L:Collateral": "抵押", "L:Platform fee": "平台费", "L:Account": "账户",
        "L:Amount": "金额", "L:To": "收款地址", "L:Network": "网络", "L:Route": "路径", "L:Fee": "费用",
        "n_cancelled": "完成：您在 Paradex 的 {name} 订单已取消。",
        "n_sold": "完成：在 Paradex 卖出 {size} {name}", "n_bought": "完成：在 Paradex 买入 {size} {name}",
        "n_sold_back": "完成：在 Paradex 卖回 {size} {name}", "n_bought_back": "完成：在 Paradex 买回 {size} {name}",
        "n_at": "，每张 {price}", "n_received": "；扣费后您收到 {usd}", "n_cost": "；含费共花费 {usd}",
        "n_resting": "已在 Paradex 挂单：您的 {size} {name} 订单以您的价格挂在订单簿上。",
        "n_rest_left": " 其余 {size} 以您的价格挂在订单簿上。",
        "n_withdrawn": "完成：{usd} 已从 Paradex 提出，约一分钟后到达您在 Base 上的钱包。",
        "n_withdrawn_arrived": "完成：{usd} 已从 Paradex 提出，{received} 已到达您在 Base 上的钱包。",
        "n_left": " 仍有 {usd} 留在 Paradex：Layerswap 每次提现最多 {max} USDC，需要再提现一次。",
        "n_done": "完成：您在 Paradex 批准的操作已执行。",
        "n_maybe": "请停止：您在 Paradex 批准的操作可能已执行，但无法确认结果。请先让我核实再做其他操作。",
        "n_nothing": "未执行任何操作：{why}",
        "n_unfinished": "我还没能完成您批准的操作（{why}）。告诉我，我会再试。",
    },
}


def say(key, **values):
    """One string in the owner's language (English when it lacks one), its blanks filled."""
    words = WORDS.get(lang()) or WORDS["en"]
    return (words.get(key) or WORDS["en"][key]).format(**values)


def label(name):
    """A card row's label as the owner reads it; the signed field name stays the English one."""
    return say("L:" + name) if ("L:" + name) in WORDS["en"] else name


def parallel(*calls):
    """Each zero-argument call at once, in threads; their answers in order. The first to raise
    raises here, after all have finished."""
    import concurrent.futures
    if len(calls) < 2:
        return [c() for c in calls]
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(calls))) as pool:
        futures = [pool.submit(c) for c in calls]
    return [f.result() for f in futures]

def _vault(cmd, wallet, send=None):
    """One call to session.mjs, which keeps the trading key in Butler's vault; its JSON answer.
    The answer comes back on a pipe of its own, never stdout, so no key is ever printed."""
    r, w = os.pipe()
    with os.fdopen(r) as answer:
        try:
            done = subprocess.run(["node", SESSION_SCRIPT, cmd, "--owner", wallet.lower(), "--fd", str(w)]
                                  + (["--duty"] if IN_DUTY and cmd == "set" else []),
                                  input=send or "", capture_output=True, text=True, timeout=60, pass_fds=(w,))
        except FileNotFoundError:
            raise Refused("this Butler has no `node` command, so its vault cannot be reached; nothing was done")
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Unreadable("Butler's vault did not answer (%s); nothing was done" % exc)
        finally:
            os.close(w)
        text = answer.read()
    try:
        reply = json.loads(text)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise Unreadable("Butler's vault did not answer (%s); nothing was done"
                         % ((done.stderr or "").strip()[-200:] or "no reply"))
    if not reply.get("ok"):
        code = str(reply.get("code") or "no answer")
        raise Refused(VAULT_REFUSALS.get(code) or "Butler's vault could not be used (%s: %s); nothing was done"
                      % (code, reply.get("error")))
    return reply


_SESSIONS = {}
#: What the vault item's `session` holds: the Stark private key, its public key, the Paradex account
#: it trades, when it was registered, whether RFQ is on, and a setup still waiting on the owner.
CRED_FIELDS = ("key", "publicKey", "account", "registeredAt", "rfq", "pending")


def load_cred(wallet):
    """The trading key for `wallet` as the vault holds it: {key, publicKey, account, registeredAt, rfq}
    once set up, else {} or {pending}. Read once a run."""
    key = wallet.lower()
    if key not in _SESSIONS:
        got = _vault("read", wallet).get("session") or {}
        _SESSIONS[key] = {k: got[k] for k in CRED_FIELDS if got.get(k) not in (None, "")}
    return _SESSIONS[key]


def save_cred(wallet, cred):
    """Writes `cred` (load_cred's shape) over what the vault holds for `wallet`."""
    _vault("set", wallet, json.dumps({k: cred.get(k) for k in CRED_FIELDS}))
    _SESSIONS[wallet.lower()] = {k: v for k, v in cred.items() if v not in (None, "")}


def ready(cred):
    return bool(cred.get("key") and cred.get("publicKey") and cred.get("account") and cred.get("registeredAt"))


def waiting(keys, line):
    return {"venue": "paradex", "ready": False, "waiting_for": "signature", "sign_keys": keys, "card_line": line}


def file_sign_in(message, purpose, key):
    return file_signature(["acp", "wallet", "sign-message", "--message", message, "--purpose", purpose,
                           "--idempotency-key", key], "acp wallet sign-message")


def signed_by(wallet, message, outcome):
    return (recover_address(eip191_digest(message), (outcome or {}).get("signature")) or "").lower() == wallet.lower()


def gather_cards(tags):
    """("signed", outcomes), ("waiting", None) or ("refused", why) for several sign-in cards."""
    states = [card_result(t) for t in tags]
    if any(state == "refused" for state, _ in states):
        return "refused", "; ".join(str(v) for state, v in states if state == "refused")
    if any(state == "waiting" for state, _ in states):
        return "waiting", None
    return "signed", [v for _, v in states]


SETUP_CARD_LINE = ("%s ask you, once, to let Butler trade options on your Paradex account: %s. The trading key "
                   "they register cannot withdraw or send money out of Paradex, and each trade still waits for "
                   "your own approval. Approve them within 5 minutes.")


def paradex_setup(wallet):
    """The trading key for `wallet`: ready, or the owner's sign-in cards to approve.

    Setting it up: Paradex opens the wallet's account if it has none (onboarding), the wallet signs in
    for a JWT of its own, and with that JWT and one more signature registers a new Stark subkey. Each
    is one `acp wallet sign-message` card; none of them moves money, and the subkey cannot withdraw."""
    cred = load_cred(wallet)
    if ready(cred):
        try:
            subkey_jwt(cred, INTERACTIVE)
            return cred
        except KeyRefused:
            # Revoked on Paradex, or never taken: a new key is registered in its place.
            save_cred(wallet, {})
            cred = {}
    pending = cred.get("pending")
    if pending and "rfq" in pending.get("messages", {}):
        pending = None
    if pending and any(siwe_expired(m) for m in pending["messages"].values()):
        pending = None
    if not pending:
        account = onboarding(wallet)
        l1 = paradex_config()["l1_chain_id"]
        private = int.from_bytes(os.urandom(32), "big") % (stark.N - 1) + 1
        public = stark.hex_felt(stark.public_key(private))
        messages = {}
        if not account["exists"]:
            messages["onboard"] = siwe_message(wallet, "Paradex Onboarding", l1, expires=False)
        messages["auth"] = siwe_message(wallet, "Paradex Auth", l1)
        messages["register"] = siwe_message(wallet, "Paradex Subkey Registration: %s" % public.lower(), l1)
        tag = "pdx:key:%s:%d" % (wallet[2:10].lower(), int(time.time() * 1000))
        pending = {"key": hex(private), "publicKey": public, "account": account["address"], "messages": messages,
                   "tag": tag}
        # Kept before the cards are filed: a run killed in between finds the same key, not a new one.
        save_cred(wallet, {**{k: v for k, v in cred.items() if k != "pending"}, "pending": pending})
        for step in ("onboard", "auth", "register"):
            if step in messages:
                file_sign_in(messages[step], say("purpose_" + step), "%s:%s" % (tag, step))
    steps = [s for s in ("onboard", "auth", "register") if s in pending["messages"]]
    tags = ["%s:%s" % (pending["tag"], s) for s in steps]
    state, outcomes = gather_cards(tags)
    if state == "refused":
        save_cred(wallet, {k: v for k, v in cred.items() if k != "pending"})
        raise Refused("the Paradex sign-in cards were not signed (%s); run it again to ask anew" % outcomes)
    if state == "waiting":
        count = "Three cards" if len(steps) == 3 else "Two cards"
        what = ("opening your Paradex account, a sign-in, and registering a trading key" if len(steps) == 3
                else "a sign-in, and registering a trading key")
        return waiting(tags, SETUP_CARD_LINE % (count, what))
    signed = dict(zip(steps, outcomes))
    for step in steps:
        if not signed_by(wallet, pending["messages"][step], signed[step]):
            save_cred(wallet, {k: v for k, v in cred.items() if k != "pending"})
            raise Refused("the Paradex %s card was not signed by your wallet %s; nothing was done" % (step, wallet))
    if any(siwe_expired(pending["messages"][s]) for s in steps):
        save_cred(wallet, {k: v for k, v in cred.items() if k != "pending"})
        raise Refused("the Paradex sign-in cards were approved after they expired; run it again to ask anew")
    account = pending["account"]
    if "onboard" in signed:
        onboard(wallet, account, pending["messages"]["onboard"], signed["onboard"]["signature"])
    jwt = owner_jwt(account, pending["messages"]["auth"], signed["auth"]["signature"])
    try:
        paradex_request("POST", "/v1/account/keys/subkeys", jwt=jwt, body={
            "name": SUBKEY_NAME, "public_key": pending["publicKey"], "state": "active",
            "siwe_message": pending["messages"]["register"], "evm_signature": signed["register"]["signature"]})
    except ParadexError as exc:
        if exc.answered:
            save_cred(wallet, {k: v for k, v in cred.items() if k != "pending"})
            if exc.code == "TOKEN_LIMIT_REACHED" or "limit" in str(exc).lower():
                raise Refused("Paradex has no free key slot on this account; revoke an unused key on Paradex "
                              "first. Nothing was done")
            raise Refused("Paradex refused the trading key (%s); nothing was done" % exc)
        raise
    cred = {"key": pending["key"], "publicKey": pending["publicKey"], "account": account,
            "registeredAt": int(time.time())}
    save_cred(wallet, cred)
    # The key proves itself once, so a key Paradex did not take is never reported ready.
    subkey_jwt(cred)
    return cred


def onboard(wallet, account, message, signature):
    """Paradex opens the wallet's account. Its public key is recovered from the onboarding signature
    and checked to be the wallet's before it is sent."""
    public = recover_public_key(eip191_digest(message), signature)
    if not public or checksummed("0x" + keccak256(bytes.fromhex(public[4:]))[-20:].hex()) != checksummed(wallet):
        raise Refused("the wallet's onboarding signature did not match the wallet; nothing was done")
    try:
        paradex_request("POST", "/v2/onboarding", headers=siwe_headers(account, message, signature),
                        body={"public_key": public})
    except ParadexError as exc:
        if exc.code == "INSUFFICIENT_MIN_CHAIN_BALANCE":
            raise Refused("Paradex opens an account only for a wallet holding at least 5 USDC or 0.001 ETH; "
                          "nothing was moved")
        if exc.code != "EVM_ADDRESS_ALREADY_ONBOARDED":
            raise
    if not onboarding(wallet)["exists"]:
        raise Refused("Paradex did not open the account; nothing was moved. Try again shortly")


def owner_jwt(account, message, signature):
    """The wallet's own JWT, from its signed `Paradex Auth` sign-in: used once, at setup."""
    body = paradex_request("POST", "/v2/auth", headers=siwe_headers(account, message, signature))
    if not body.get("jwt_token"):
        raise Unreadable("Paradex issued no JWT")
    return body["jwt_token"]


_JWTS = {}
SUBKEY_REFUSED = ("INVALID_SUBKEY", "SUBKEY_REVOKED", "UNAUTHORIZED_ERROR")


def _jwt_expiry(jwt):
    try:
        part = jwt.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        if isinstance(claims.get("exp"), (int, float)):
            return float(claims["exp"])
    except (IndexError, ValueError, TypeError):
        pass
    return time.time() + 240


def subkey_jwt(cred, usage=None):
    """The trading key's JWT, signed in this process and kept only in it: `usage` "interactive" for
    orders (Retail), none for reads."""
    held = _JWTS.get((cred["publicKey"], usage))
    if held and held[1] - time.time() > JWT_MARGIN_SEC:
        return held[0]
    chain = paradex_config()["starknet_chain_id"]
    now = int(time.time())
    expiry = now + AUTH_SIGNATURE_SEC
    r, s = stark.sign(stark.auth_hash(chain, now, expiry, cred["account"]), int(cred["key"], 16))
    path = "/v1/auth/%s" % cred["publicKey"]
    try:
        body = paradex_request("POST", path, query={"token_usage": usage} if usage else None, headers={
            "PARADEX-STARKNET-ACCOUNT": cred["account"], "PARADEX-STARKNET-SIGNATURE": stark.signature_string(r, s),
            "PARADEX-TIMESTAMP": str(now), "PARADEX-SIGNATURE-EXPIRATION": str(expiry)})
    except ParadexError as exc:
        if exc.code in SUBKEY_REFUSED or exc.status in (401, 403):
            raise KeyRefused("Paradex no longer accepts this butler's trading key (%s); `setup` registers a new "
                             "one" % (exc.code or exc.status))
        raise
    if not body.get("jwt_token"):
        raise Unreadable("Paradex issued no JWT for the trading key")
    _JWTS[(cred["publicKey"], usage)] = (body["jwt_token"], _jwt_expiry(body["jwt_token"]))
    return body["jwt_token"]


class KeyRefused(Refused):
    """Paradex refused the trading key: it was revoked, or never registered."""


def forget_key(wallet):
    """A key Paradex refuses is dropped, so the next `setup` registers a new one."""
    save_cred(wallet, {})


RFQ_CARD_LINE = ("One card asks you, once, to sign in to Paradex so it turns RFQ on for your account (Paradex lets "
                 "only your wallet do that). It moves no money. Approve it within 5 minutes.")


def enable_rfq(wallet, cred):
    """RFQ access, once per account: the trading key asks first; Paradex lets only the wallet's own
    sign-in turn it on, so that is one card when the key is refused. Paradex then issues a delegated
    RFQ key of its own, which takes a key slot."""
    if cred.get("rfq"):
        return cred
    pending = cred.get("pending")
    if not pending or "rfq" not in pending.get("messages", {}) or siwe_expired(pending["messages"]["rfq"]):
        try:
            res = paradex_request("POST", "/v1/account/paradigm/enable", jwt=subkey_jwt(cred))
        except ParadexError as exc:
            if exc.status != 403:
                raise
            res = {}
        if res.get("status") == "ENABLED":
            cred = {**cred, "rfq": True}
            save_cred(wallet, cred)
            return cred
        message = siwe_message(wallet, "Paradex Auth", paradex_config()["l1_chain_id"])
        tag = "pdx:rfq:%s:%d" % (wallet[2:10].lower(), int(time.time() * 1000))
        pending = {"messages": {"rfq": message}, "tag": tag}
        save_cred(wallet, {**cred, "pending": pending})
        file_sign_in(message, say("purpose_rfq"), tag + ":rfq")
    state, outcomes = gather_cards([pending["tag"] + ":rfq"])
    base = {k: v for k, v in cred.items() if k != "pending"}
    if state == "refused":
        save_cred(wallet, base)
        raise Refused("the Paradex sign-in card was not signed (%s); RFQ is still off" % outcomes)
    if state == "waiting":
        return waiting([pending["tag"] + ":rfq"], RFQ_CARD_LINE)
    message = pending["messages"]["rfq"]
    if not signed_by(wallet, message, outcomes[0]) or siwe_expired(message):
        save_cred(wallet, base)
        raise Refused("the Paradex sign-in was not your wallet's, or it expired; RFQ is still off")
    try:
        res = paradex_request("POST", "/v1/account/paradigm/enable",
                              jwt=owner_jwt(cred["account"], message, outcomes[0]["signature"]))
    except ParadexError as exc:
        save_cred(wallet, base)
        if exc.code == "TOKEN_LIMIT_REACHED":
            raise Refused("Paradex RFQ needs a free key slot on the account and all are taken; revoke an unused "
                          "key on Paradex first")
        if exc.answered:
            raise Refused("Paradex would not turn RFQ on for the account (%s)" % exc)
        raise
    if res.get("status") != "ENABLED":
        save_cred(wallet, base)
        raise Refused("Paradex did not turn RFQ on for the account (%s)" % (res.get("status") or "no status"))
    cred = {**base, "rfq": True}
    save_cred(wallet, cred)
    return cred


def read_request(key, route):
    """The ledger's answer for one idempotency key. `bevo-read request` exits non-zero for a key
    nothing was filed under, with `{"state": "not_found"}` as its answer: that is an answer (a card
    the server refused to file), not an unreadable ledger."""
    try:
        done = subprocess.run(["bevo-read", "request", key, "--route", route], capture_output=True, text=True,
                              timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Unreadable("could not run bevo-read request: %s" % exc)
    for text in (done.stdout or "", done.stderr or ""):
        start = text.find("{")
        try:
            body = json.loads(text[start:]) if start >= 0 else None
        except ValueError:
            continue
        if isinstance(body, dict) and (done.returncode == 0 or body.get("state") == "not_found"):
            return body
    raise Unreadable("bevo-read request failed: %s" % (done.stderr or done.stdout).strip()[:300])


def card_result(key):
    """("signed", outcome), ("waiting", None) or ("refused", why) for one sign card."""
    for attempt in range(16):
        read = read_request(key, "execute")
        # A running duty's signature comes back at once, as the request's own answer, with no card.
        response = read.get("response") if isinstance(read.get("response"), dict) else {}
        outcome = read.get("approvalOutcome") or (response if response.get("status") == "signed" else {})
        if outcome.get("signature"):
            return "signed", outcome
        status = read.get("approvalStatus")
        # Approved but not yet signed: the signature lands a moment after the tap.
        if status not in ("approved", "signing", "executing") or attempt == 15:
            break
        time.sleep(0.5)
    if read.get("state") == "not_found" or status in ("rejected", "failed", "expired"):
        return "refused", read.get("approvalFailureReason") or status or "not found"
    return "waiting", None


#: A free Butler wallet a chat acts for (`--wallet`): every card is filed for it by its id.
FREE_WALLET = {"id": None}
FREE_WALLET_UNSUPPORTED = ("this Butler cannot sign for that wallet yet (its runtime is too old to name a wallet "
                           "on a signature); nothing was filed")


def file_signature(argv, what):
    """File one sign card (or sign hands-free in a duty); its JSON answer."""
    named = ["--wallet", FREE_WALLET["id"]] if FREE_WALLET["id"] else []
    try:
        return run_json(argv + named + (["--auto-execute"] if AUTO_EXECUTE else []) + ["--json"], what)
    except OptionUnknown as exc:
        # Never filed again without it: that card would be the main wallet's.
        if named and "--wallet" in str(exc):
            raise Refused(FREE_WALLET_UNSUPPORTED)
        raise


def butler_wallets():
    """Butler's wallet rows (`bevo-wallet list`): walletId, label, address, boundDutyId, status."""
    try:
        done = subprocess.run(["bevo-wallet", "list"], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "BUTLER_OUTPUT": "json"})
        rows = json.loads(done.stdout or "null").get("wallets")
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError) as exc:
        raise Unreadable("Butler's wallet list could not be read (%s); nothing was done" % exc)
    if not isinstance(rows, list):
        raise Unreadable("Butler's wallet list could not be read; nothing was done")
    return [r for r in rows if isinstance(r, dict) and r.get("status") != "archived"]


def butler_wallet(ref):
    """The EVM Butler wallet `ref` names (its label, id or address), or None."""
    ref = str(ref or "").strip()
    rows = [r for r in butler_wallets() if r.get("chainType") == "ethereum" and ADDRESS.match(str(r.get("address") or ""))]
    for field in ("walletId", "address", "label"):
        hits = [r for r in rows if str(r.get(field) or "").lower() == ref.lower()]
        if len(hits) == 1:
            return hits[0]
    return None


def pinned_to(wallet):
    """Whether the Butler pinned this run to `wallet` (a teardown, or a Platforms read): its vault then
    reads only that wallet's items and keeps no new key."""
    pinned = os.environ.get("BEVO_SIGNER_ADDRESS") or ""
    return bool(pinned) and pinned.lower() == str(wallet).lower()


def owner_sign_in(wallet):
    """(account, JWT) from the wallet's own `Paradex Auth` sign-in, signed hands-free by its duty: what a
    teardown reads and cancels with when this skill holds no trading key for the wallet. Nothing is kept."""
    if not (IN_DUTY and os.environ.get("BEVO_SERVICE_ID")):
        raise Refused("a wallet's own sign-in is signed only by its own duty (its teardown); nothing was signed")
    status = onboarding(wallet)
    if not status["exists"]:
        raise Refused("this wallet has no Paradex account")
    message = siwe_message(wallet, "Paradex Auth", paradex_config()["l1_chain_id"])
    tag = "pdx:exit:%s:%d:%s" % (wallet[2:10].lower(), int(time.time() * 1000), os.urandom(3).hex())
    answer = file_signature(["acp", "wallet", "sign-message", "--message", message, "--purpose",
                             say("purpose_exit_auth"), "--idempotency-key", tag], "acp wallet sign-message")
    outcome = answer if answer.get("signature") else None
    if outcome is None:
        state, got = card_result(tag)
        outcome = got if state == "signed" else None
    if outcome is None:
        raise Refused("the wallet did not sign its Paradex sign-in by itself; nothing was done")
    if not signed_by(wallet, message, outcome):
        raise Refused("the Paradex sign-in was not signed by the wallet %s; nothing was done" % wallet)
    return status["address"], owner_jwt(status["address"], message, outcome["signature"])


#: A runtime that predates a command hands it to the plain CLI, which does not know it.
_UNKNOWN_COMMAND = re.compile(r"unknown (sub)?command|unrecognized command|invalid command", re.I)


def file_starknet_invoke(tx, purpose, key):
    """One card for the wallet to sign a Starknet transaction from its fields (`acp wallet
    sign-starknet-invoke`), or the signature at once in a running duty: the server computes the
    transaction's hash itself and answers it. Unsupported when the runtime or the server does not
    know the command yet; nothing is filed then."""
    what = "acp wallet sign-starknet-invoke"
    argv = ["acp", "wallet", "sign-starknet-invoke", "--tx", json.dumps(tx), "--purpose", purpose,
            "--idempotency-key", key]
    try:
        return file_signature(argv, what)
    except OptionUnknown as exc:
        raise Unsupported("this Butler's runtime does not sign Starknet transactions yet (%s)" % exc)
    except ServerRefused as exc:
        error = str(exc.body.get("error") or "")
        # A server without the request reads it as a transaction with no `to`: a 400 naming none of it.
        if exc.body.get("httpStatus") == 400 and "starknetInvoke" not in error:
            raise Unsupported("this Butler's server does not sign Starknet transactions yet (%s)" % error[:200])
        raise Refused("the server refused the transaction: %s; nothing was filed" % error[:300])
    except Unreadable as exc:
        if _UNKNOWN_COMMAND.search(str(exc)):
            raise Unsupported("this Butler's runtime does not sign Starknet transactions yet")
        raise


# --- the owner's approval card: their signed yes to one action taken with the trading key --------
# Typed data no contract ever executes (the server's "skill's own off-chain action"): the card is titled "paradex.trade asks: {summary}" and shows every signed row.

APPROVAL_TYPE = "VenueAction"
APPROVAL_CHAIN = 8453
APPROVAL_DOMAIN = {"name": "paradex.trade", "version": "1", "chainId": APPROVAL_CHAIN}
#: 16 zero bytes, where no contract can be deployed, then this skill's own tag ("pdex"): how
#: the server tells a skill's own action from a contract's.
APPROVAL_ADDRESS = "0x" + "0" * 32 + "70646578"
APPROVAL_ROW = re.compile(r"^[A-Z][A-Za-z0-9 ()%.,'/-]{0,39}$")
#: The card holds at most 12 fields: the summary, these rows, and the three that bind it.
APPROVAL_ROWS = (2, 8)
APPROVAL_BINDING = (("key", "string"), ("detailsHash", "bytes32"), ("deadline", "uint64"))
#: The card is swept after 30 minutes; this leaves room for clock skew.
APPROVAL_TTL_SEC = 25 * 60


def _field_name(label):
    words = re.findall(r"[A-Za-z0-9]+", label)
    return words[0].lower() + "".join(w[:1].upper() + w[1:].lower() for w in words[1:])


def approval_fields(rows):
    """The typed data's fields for `rows` [(label, value)]: the first row, "Action", is the summary."""
    return [("summary", "string")] + [(_field_name(label), "string") for label, _ in rows[1:]] + list(APPROVAL_BINDING)


def approval_typed(rows, key, details_hash, deadline):
    """The card's typed data, refused unless the server would file it."""
    if not APPROVAL_ROWS[0] <= len(rows) <= APPROVAL_ROWS[1] or rows[0][0] != "Action":
        raise Refused("an approval has %d to %d rows, Action first, not %d"
                      % (APPROVAL_ROWS[0], APPROVAL_ROWS[1], len(rows)))
    seen = set()
    for label, value in rows:
        value = str(value)
        if not APPROVAL_ROW.match(label) or not 0 < len(value) <= 80 or "\n" in value or "\r" in value:
            raise Refused("approval row %r is not one the card can show" % ("%s: %s" % (label, value))[:60])
        name = _field_name(label)
        if name in seen or name in ("summary", "key", "detailsHash", "deadline"):
            raise Refused("approval row %r appears twice" % label)
        seen.add(name)
    message = {"summary": str(rows[0][1])}
    message.update({_field_name(label): str(value) for label, value in rows[1:]})
    message.update(key=key, detailsHash=details_hash, deadline=str(deadline))
    return {"domain": {**APPROVAL_DOMAIN, "verifyingContract": APPROVAL_ADDRESS},
            "types": {"EIP712Domain": [{"name": "name", "type": "string"}, {"name": "version", "type": "string"},
                                       {"name": "chainId", "type": "uint256"},
                                       {"name": "verifyingContract", "type": "address"}],
                      APPROVAL_TYPE: [{"name": n, "type": t} for n, t in approval_fields(rows)]},
            "primaryType": APPROVAL_TYPE, "message": message}


def approval_digest(typed):
    """The EIP-712 digest the owner's wallet signs for `approval_typed`'s answer."""
    domain = typed["domain"]
    separator = keccak256(keccak256(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
                          + keccak256(domain["name"].encode()) + keccak256(domain["version"].encode())
                          + _word(int(domain["chainId"])) + _word(int(domain["verifyingContract"], 16)))
    fields = [(f["name"], f["type"]) for f in typed["types"][APPROVAL_TYPE]]
    kind = keccak256(("%s(%s)" % (APPROVAL_TYPE, ",".join("%s %s" % (t, n) for n, t in fields))).encode())
    words = []
    for name, kind_of in fields:
        value = typed["message"][name]
        if kind_of == "string":
            words.append(keccak256(str(value).encode()))
        elif kind_of == "bytes32":
            words.append(bytes.fromhex(value[2:]))
        else:
            words.append(_word(int(value)))
    return keccak256(b"\x19\x01" + separator + keccak256(kind + b"".join(words)))


def details_hash(rows, payload):
    """Binds the signature to the exact action stored beside it, not only to what the card shows."""
    return "0x" + keccak256(json.dumps({"rows": rows, "payload": payload}, sort_keys=True,
                                       separators=(",", ":")).encode()).hex()


def approval_path(key):
    return os.path.join(STATE_DIR, "approval-%s.json" % hashlib.sha256(key.encode()).hexdigest()[:32])


def load_approval(key):
    try:
        with open(approval_path(key)) as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return None
    return state if state.get("key") == key else None


def save_approval(state):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    path = approval_path(state["key"])
    with open(path, "w") as fh:
        json.dump(state, fh)
    os.chmod(path, 0o600)


def drop_approval(key):
    try:
        os.remove(approval_path(key))
    except OSError:
        pass


def request_approval(key, rows, payload, purpose, now=None):
    """File the owner's approval card for `rows`, keeping `payload`, the exact action it approves,
    beside it. The waiting answer."""
    now = time.time() if now is None else now
    expires = int(now) + APPROVAL_TTL_SEC
    rows = [[label, str(value)] for label, value in rows]
    typed = approval_typed(rows, key, details_hash(rows, payload), expires)
    card_key = "%s:approve:%s" % (key, os.urandom(4).hex())
    filed = file_signature(["bevo-wallet", "sign-typed-data", "--data", json.dumps(typed),
                            "--chain-id", str(APPROVAL_CHAIN), "--purpose", purpose[:140],
                            "--reading", json.dumps({label(name): value for name, value in rows[1:]},
                                                    ensure_ascii=False),
                            "--idempotency-key", card_key], "bevo-wallet sign-typed-data")
    state = {"key": key, "card_key": card_key, "rows": rows, "typed": typed, "expires_sec": expires,
             "payload": payload, "status": "filed", "filed": filed if filed.get("status") == "signed" or filed.get("signature") else None}
    save_approval(state)
    return approval_waiting(state, filed.get("approvalId"))


def approval_waiting(state, approval_id=None):
    rows = ["%s: %s" % (label, value) for label, value in state["rows"]]
    return {"ready": False, "waiting_for": "approval", "sign_key": state["card_key"], "approval_id": approval_id,
            "approval": rows,
            "card_line": "An approval card shows exactly what I will do: %s. Approve it before %s and "
                         "run the same command again; nothing happens until then."
                         % (state["rows"][0][1], time.strftime("%H:%M UTC", time.gmtime(state["expires_sec"])))}


def verify_approval(state, wallet, outcome, now=None):
    """Refused unless `outcome` is `wallet`'s signature of exactly the typed data built, binding exactly
    the stored action, still in time."""
    now = time.time() if now is None else now
    typed = state["typed"]
    if typed["message"].get("detailsHash") != details_hash(state["rows"], state["payload"]):
        raise Refused("the stored action is not the one the card showed; nothing was done")
    signer = recover_address(approval_digest(typed), outcome.get("signature"))
    if signer is None or signer.lower() != wallet.lower():
        raise Refused("the approval was not signed by your wallet %s; nothing was done" % wallet)
    if now >= state["expires_sec"]:
        raise Refused("the approval expired at %s before it was used; nothing was done"
                      % time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(state["expires_sec"])))


def approve(rows, key, wallet, payload=None, purpose="Approve this action", now=None):
    """The owner's yes to one action. ("waiting", answer) until the card is signed; then
    ("approved", state) with the stored payload, verified to be `wallet`'s signature of exactly
    this message and unexpired. A refused, expired or forged approval is dropped and refused,
    so the next run asks anew. ("done", state) once `consume_approval` spent it."""
    state = load_approval(key)
    if state is None:
        return "waiting", request_approval(key, rows, payload, purpose, now)
    raise_if_ended(state)
    if state["status"] in ("done", "executing"):
        return state["status"], state
    if state.get("filed"):
        result, value = "signed", state["filed"]
    else:
        result, value = card_result(state["card_key"])
    if result == "waiting":
        if (time.time() if now is None else now) >= state["expires_sec"]:
            why = "the approval card expired unsigned; nothing was done"
            end_approval(key, why, unsigned=True)
            raise Unsigned(why)
        return "waiting", approval_waiting(state)
    if result == "refused":
        why = "the approval card was not signed (%s); nothing was done" % value
        end_approval(key, why, unsigned=True)
        raise Unsigned(why)
    try:
        verify_approval(state, wallet, value, now)
    except Refused as exc:
        end_approval(key, exc)
        raise
    return "approved", state


ENDED_NOTE = ("this key already ended that way, and it is never filed again: a new attempt is a new quote, "
              "a new yes and a new key")


def end_approval(key, why, unsigned=False):
    """Keep how a key's approval ended (refused, unsigned, lapsed, not filled) instead of forgetting it,
    so running the same command again says so rather than filing a new card for the owner."""
    state = load_approval(key)
    if state is not None and state.get("status") != "done":
        mark_approval(state, "ended", why=str(why), unsigned=bool(unsigned))


def raise_if_ended(state):
    if state and state.get("status") == "ended":
        why = "%s (%s)" % (str(state.get("why") or "it ended").rstrip(". "), ENDED_NOTE)
        raise (Unsigned if state.get("unsigned") else Refused)(why)


def mark_approval(state, status, **extra):
    """Single use: "executing" before the action runs (never run twice), "done" with its outcome."""
    state.update(status=status, **extra)
    save_approval(state)
    return state


class key_lock:
    """One run at a time for one idempotency key, across processes: the background run that finishes an
    approved card and a run the owner asked for wait their turn, so the second reads the first's outcome."""

    def __init__(self, key):
        self.key, self.fh = key, None

    def __enter__(self):
        if self.key:
            import fcntl
            os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
            self.fh = open(approval_path(self.key)[:-5] + ".lock", "a")
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self.fh:
            self.fh.close()


#: The background run's pace reading the card, (seconds since the card was filed, seconds between reads):
#: the status reads share 60 a minute with every other read Butler makes.
WATCH_PACE = ((90, 1.5), (600, 5), (None, 15))
WATCH_MAX_SEC = APPROVAL_TTL_SEC + 60
WATCH_ENV = "PARADEX_TRADE_WATCH"
#: Unreadable answers in a row before the background run gives up and says so.
WATCH_FAILS = 5


def _attempt(run, args, anomaly):
    """(exit code, JSON out, stderr line, whether the owner's card went unsigned)."""
    try:
        return 0, run(args), None, False
    except anomaly as exc:
        return 3, getattr(exc, "out", None), "anomaly: %s" % exc, False
    except (Refused, ValueError) as exc:
        return 2, None, "refused: %s" % exc, isinstance(exc, Unsigned)
    except Unreadable as exc:
        return 1, None, "error: %s" % exc, False


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def watch(out, key):
    """Start (once) the background run that finishes `out`'s card the moment the owner signs it and tells
    them the outcome, so nothing waits for Butler's next turn. `out` unchanged when it cannot start."""
    if AUTO_EXECUTE or os.environ.get(WATCH_ENV) or not shutil.which("bevo-notify"):
        return out
    pid_path = approval_path(key)[:-5] + ".watch"
    try:
        with open(pid_path) as fh:
            pid = int(fh.read().strip())
        if _alive(pid):
            return {**out, "watch_pid": pid}
    except (OSError, ValueError):
        pass
    try:
        log = open(approval_path(key)[:-5] + ".log", "a")
        child = subprocess.Popen([sys.executable, os.path.abspath(sys.argv[0]), *sys.argv[1:]],
                                 env={**os.environ, WATCH_ENV: "1"}, stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=log, start_new_session=True, close_fds=True)
        with open(pid_path, "w") as fh:
            fh.write(str(child.pid))
    except (OSError, AttributeError, TypeError):
        return out
    line = re.sub(r",? *(and |then )?run the same command again(; nothing happens until then)?", "",
                  out.get("card_line") or "")
    if line:
        out = {**out, "card_line": line.rstrip(". ") + ". It goes through the moment you approve, and I will send "
                                                         "you the outcome."}
    return {**out, "watch_pid": child.pid}


def money_text(value):
    return "$%.2f" % value


def outcome_line(out):
    """One plain line for the owner, in their language: what the approved action did."""
    name, filled = out.get("instrument"), out.get("filled_size")
    if out.get("cancelled"):
        return say("n_cancelled", name=name or "")
    if out.get("op") in ("open", "buy", "close") and name:
        if filled:
            verb = {"open": "n_sold", "buy": "n_bought"}.get(out["op"]) or (
                "n_sold_back" if out.get("side") == "sell" else "n_bought_back")
            line = say(verb, size=filled, name=name)
            if out.get("avg_price"):
                line += say("n_at", price=money_text(out["avg_price"]))
            if out.get("net_usd") is not None:
                line += say("n_received", usd=money_text(out["net_usd"]))
            elif out.get("total_cost_usd") is not None:
                line += say("n_cost", usd=money_text(out["total_cost_usd"]))
            line += {"zh": "。"}.get(lang(), ".")
            if (out.get("resting") or {}).get("remaining_size"):
                line += say("n_rest_left", size=out["resting"]["remaining_size"])
            return line
        return say("n_resting", size=(out.get("resting") or {}).get("remaining_size") or "", name=name)
    if out.get("withdrawn_usdc"):
        sent = money_text(float(out["withdrawn_usdc"]))
        if out.get("received_usdc") is not None:
            line = say("n_withdrawn_arrived", usd=sent, received=money_text(float(out["received_usdc"])))
        else:
            line = say("n_withdrawn", usd=sent)
        if out.get("left_usdc"):
            line += say("n_left", usd=money_text(float(out["left_usdc"])), max=out.get("max_usdc") or "")
        return line
    return say("n_done")


def notify(line):
    try:
        subprocess.run(["bevo-notify", line], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        pass


#: The hub installs the skill under its name: the folder above scripts/.
#: `metadata.butler.portfolio.name`: what a deposit's card calls the venue.
VENUE_NAME = "Paradex"
HUB_NAME = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) or "paradex-trade"
#: Commands whose approved run changes what the Paradex account holds. The Butler refreshes the
#: Platforms row itself 8 s after a chat command or a duty's note that runs this skill; what it
#: cannot see is what happens after the command returned: a card's run once the owner approves it,
#: a deposit crediting, a resting order filling, an option settling. Only those are refreshed here.
BALANCE_OPS = ("open", "buy", "close", "cancel", "withdraw")


def _platforms_here():
    """Only a Butler has a Platforms tab: elsewhere (a developer's shell, the tests) nothing is kept."""
    return bool(shutil.which("bevo-platforms"))


#: A venue can list a fill's cash before its position (Derive did, 4 s after a fill, live 2026-12-07),
#: so a refresh after an action waits.
SETTLE_SEC = 15


def refresh_platforms(wallet, delay=0):
    """Re-read this venue for `wallet` into the owner's Platforms tab, in the background, `delay`
    seconds from now, instead of at the hourly sync. Best effort: an image without the narrowed
    sync, or a skill not installed from the hub or a link, refreshes nothing, and the hourly sync
    still covers it."""
    if not _platforms_here():
        return
    argv = ["bevo-platforms", "sync", "--venue", HUB_NAME, "--wallet", checksummed(wallet)]
    if delay:
        argv = [sys.executable, "-c", "import os, sys, time; time.sleep(float(sys.argv[1])); os.execvp(sys.argv[2], "
                "sys.argv[2:])", str(delay)] + argv
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
    except Exception:  # noqa: BLE001 - a refresh never fails the action that asked for it
        pass


def holdings_mark(account):
    """What a sync would show differently, from an account view: the USDC to the cent, each
    position's size and each resting order's fill. Mark prices are left out: they move every read."""
    if not isinstance(account, dict) or not account.get("exists"):
        return "none"
    subs = account.get("accounts") or [account]
    return json.dumps({
        "usdc": [round(float(a.get("usdc") or 0), 2) for a in sorted(subs, key=lambda a: a.get("subaccountId") or 0)],
        "positions": sorted("%s:%s" % (p.get("instrument"), p.get("size")) for p in account.get("positions") or []),
        "orders": sorted("%s:%s" % (o.get("orderId"), o.get("filledSize")) for o in account.get("openOrders") or []),
    }, sort_keys=True)


def note_expiries(wallet, account):
    """An account read: each held option's settlement is refreshed once, 30 minutes after its expiry,
    whoever opened it (the Butler sees no expiry)."""
    held = [p.get("expirySec") for p in (account or {}).get("positions") or [] if p.get("expirySec")]
    if held:
        watch_balance(wallet, expiries=held)


#: How long the balance watcher follows a deposit (the card may wait 25 minutes, then the bridge)
#: and, at most, a resting order (which can rest until its option expires).
DEPOSIT_WATCH_SEC = 2 * 3600
ORDER_WATCH_MAX_SEC = 3 * 86400
#: Paradex settles an option to cash at its expiry: the row is refreshed once this long after it.
SETTLE_AFTER_SEC = 30 * 60
#: (seconds since the watcher started, seconds between reads): Paradex's private reads share a rate
#: limit with the commands the owner runs.
BALANCE_PACE = ((600, 20), (3600, 60), (None, 300))
#: Unreadable reads in a row before the watcher stops; the hourly sync still covers it.
BALANCE_FAILS = 10


def _watch_path(wallet):
    return os.path.join(STATE_DIR, "balance-watch-%s.json" % wallet.lower())


def _read_watch(wallet):
    try:
        with open(_watch_path(wallet)) as fh:
            plan = json.load(fh)
        return plan if isinstance(plan, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_watch(wallet, plan):
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    tmp = "%s.%d.tmp" % (_watch_path(wallet), os.getpid())
    with open(tmp, "w") as fh:
        json.dump(plan, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, _watch_path(wallet))


def watch_balance(wallet, deposit=False, order=None, until=None, usdc=None, deposit_key=None, deposit_route="execute",
                  expiries=()):
    """Follow a change Paradex makes after the command has returned (a deposit crediting, a resting
    order filling) in one background run per wallet, which refreshes the row each time the holdings
    change. Best effort, like every refresh: it never fails the command."""
    if not _platforms_here():
        return
    try:
        with key_lock("balance-watch:%s" % wallet.lower()):
            plan = _read_watch(wallet)
            now = time.time()
            if deposit:
                plan["deposit_until"] = max(plan.get("deposit_until") or 0, now + DEPOSIT_WATCH_SEC)
                if usdc is not None and "deposit_from" not in plan:
                    plan["deposit_from"] = round(float(usdc), 2)
                if deposit_key:
                    plan.update(deposit_key=deposit_key, deposit_route=deposit_route)
            if order:
                orders = dict(plan.get("orders") or {})
                orders[str(order)] = min(until or now + ORDER_WATCH_MAX_SEC, now + ORDER_WATCH_MAX_SEC)
                plan["orders"] = orders
            due = sorted({int(e) + SETTLE_AFTER_SEC for e in expiries if int(e) + SETTLE_AFTER_SEC > now}
                         | set(plan.get("at") or []))
            if due:
                plan["at"] = due
            if not (plan.get("deposit_until") or plan.get("orders") or plan.get("at")):
                return
            if plan.get("pid") and _alive(plan["pid"]):
                _write_watch(wallet, plan)
                return
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paradex.py")
            child = subprocess.Popen([sys.executable, script, "watch-balance", "--wallet", checksummed(wallet)],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     start_new_session=True, close_fds=True)
            plan["pid"] = child.pid
            _write_watch(wallet, plan)
    except Exception:  # noqa: BLE001 - a refresh never fails the action that asked for it
        pass


def _deposit_unsent(key, route):
    """Whether the deposit's card was turned down, lapsed or failed: nothing is on its way."""
    try:
        read = read_request(key, route)
    except Unreadable:
        return False
    return read.get("approvalStatus") in ("rejected", "expired", "failed") or read.get("state") in ("failed",)


def balance_watch_loop(wallet, read, now=time.time, sleep=time.sleep):
    """The background run `watch_balance` starts: read the account (`read()`, the account view) until
    nothing is left to follow, refreshing the row whenever the holdings change. A deposit is followed
    until the USDC rises; each resting order until it is no longer open."""
    started, fails, first_usdc, last = now(), 0, None, None
    while True:
        following = _read_watch(wallet)
        view = None
        if following.get("deposit_until") or following.get("orders"):
            try:
                view = read()
                fails = 0
            except Exception:  # noqa: BLE001 - one unreadable read is retried
                fails += 1
        with key_lock("balance-watch:%s" % wallet.lower()):
            plan = _read_watch(wallet)
            t = now()
            if view is not None:
                mark = holdings_mark(view)
                usdc = round(float(view.get("usdc") or 0), 2)
                changed = last is not None and mark != last
                last = mark
                first_usdc = usdc if first_usdc is None else first_usdc
                if plan.get("deposit_until") and usdc > plan.get("deposit_from", first_usdc):
                    # Credited, even before this run's first read: the read that sees it refreshes.
                    changed = True
                    for k in ("deposit_until", "deposit_from", "deposit_key", "deposit_route"):
                        plan.pop(k, None)
                if changed:
                    refresh_platforms(wallet)
                open_ids = {str(o.get("orderId")) for o in view.get("openOrders") or []}
                plan["orders"] = {k: v for k, v in (plan.get("orders") or {}).items() if k in open_ids and v > t}
            if plan.get("deposit_until") and plan.get("deposit_key") and _deposit_unsent(
                    plan["deposit_key"], plan.get("deposit_route") or "execute"):
                plan["deposit_until"] = 0
            if (plan.get("deposit_until") or 0) <= t:
                for k in ("deposit_until", "deposit_from", "deposit_key", "deposit_route"):
                    plan.pop(k, None)
            if any(a <= t for a in plan.get("at") or []):
                plan["at"] = [a for a in plan["at"] if a > t]
                refresh_platforms(wallet)
            done = not plan.get("deposit_until") and not plan.get("orders") and not plan.get("at")
            if done or fails >= BALANCE_FAILS:
                try:
                    os.remove(_watch_path(wallet))
                except OSError:
                    pass
                return
            _write_watch(wallet, plan)
        age = now() - started
        pace = next(pace for until, pace in BALANCE_PACE if until is None or age < until)
        if not plan.get("deposit_until") and not plan.get("orders"):
            # Only settlements left: sleep to the next one, waking each minute to pick up a deposit
            # or an order a later command added (no read happens on those wakes).
            pace = max(1, min(60, min(plan["at"]) - now()))
        sleep(pace)


def _after(args, code, out):
    """The background run's approved action is final (or may have acted): refresh the row, which no
    chat command will. Never on a replay or while a card waits."""
    out = out or {}
    if getattr(args, "op", None) not in BALANCE_OPS or code not in (0, 3) or getattr(args, "dry_run", False):
        return
    if out.get("waiting_for") or out.get("already_done") or (code == 0 and not out):
        return
    try:
        refresh_platforms(wallet_of_owner(), SETTLE_SEC)
    except (Refused, Unreadable, OSError, ValueError):
        pass


def await_card(run, args, anomaly, key):
    """The background run: the same command, again and again at `WATCH_PACE` while it waits on the owner,
    then once it has done (or refused) what they approved, a note saying so. An unsigned card ends quietly."""
    start, fails = time.time(), 0
    while True:
        with key_lock(key):
            code, out, why, unsigned = _attempt(run, args, anomaly)
        age = time.time() - start
        waiting = code == 0 and (out or {}).get("waiting_for")
        if (waiting or code == 1) and age < WATCH_MAX_SEC and fails < WATCH_FAILS:
            fails = fails + 1 if code == 1 else 0
            time.sleep(next(pace for until, pace in WATCH_PACE if until is None or age < until))
            continue
        break
    print(json.dumps({"code": code, "out": out, "why": why}))
    _after(args, code, out)
    if waiting or unsigned or (out or {}).get("already_done"):
        return code
    if code == 0:
        notify(outcome_line(out))
    elif code == 3:
        notify(say("n_maybe"))
    elif code == 2:
        notify(say("n_nothing", why=why.split(": ", 1)[-1]))
    else:
        notify(say("n_unfinished", why=why.split(": ", 1)[-1]))
    return code


ERROR_CODES = {1: "unreadable", 2: "refused", 3: "may_have_acted"}


def envelope(code, out, why):
    """What stdout carries, in the shape a duty's `bevo.run` reads: `ok` on every answer, and a
    refusal as `{ok: false, error}` too, not only on stderr."""
    if code == 0:
        return {"ok": True, **(out or {})}
    reason = (why or "").split(": ", 1)[-1]
    return {**(out or {}), "ok": False, "error": {"code": ERROR_CODES.get(code, "unexpected"), "message": reason}}


def read_answer(out):
    """A read's answer in the same envelope: `ok` first, and a listing's rows under `rows`."""
    return {"ok": True, "rows": out} if isinstance(out, list) else {"ok": True, **(out or {})}


def refuse(code, why):
    """A refusal or failed read: its line on stderr and `{ok: false, error}` on stdout. The exit code."""
    print(why, file=sys.stderr)
    print(json.dumps(envelope(code, None, why)))
    return code


class Parser(argparse.ArgumentParser):
    """argparse, with a usage error answered on stdout as a refusal too."""

    def error(self, message):
        print(json.dumps(envelope(2, None, "refused: %s" % message)))
        super().error(message)


def serve(run, args, anomaly):
    """A command's main: JSON on stdout, the reason on stderr, and its exit code (0 done or waiting,
    1 a read failed, 2 refused, 3 may have acted). A card filed for the owner is finished by `watch`."""
    key = getattr(args, "idempotency_key", None)
    if key and os.environ.get(WATCH_ENV):
        return await_card(run, args, anomaly, key)
    with key_lock(key):
        code, out, why, _ = _attempt(run, args, anomaly)
    if code == 0 and key and out.get("waiting_for"):
        out = watch(out, key)
    print(json.dumps(envelope(code, out, why), indent=2))
    if why:
        print(why, file=sys.stderr)
    return code
