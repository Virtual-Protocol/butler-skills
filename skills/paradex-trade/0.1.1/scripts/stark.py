"""Starknet's own cryptography, in plain Python: the Stark curve, Pedersen and Poseidon hashes, Stark
ECDSA, Paradex's SNIP-12 (revision 0) typed data and a v3 INVOKE's hash.

Pinned against starknet.js / @scure/starknet 2.4 and the vectors Butler's server's own Paradex
code was pinned to (tests/test_contract.py, StarkVectors).
Nothing here talks to a network or reads a key from anywhere: callers hand it numbers.
"""

import hashlib
import hmac
import re

import rail

P = 2 ** 251 + 17 * 2 ** 192 + 1
N = 3618502788666131213697322783095070105526743751716087489154079457884512865583
ALPHA = 1
BETA = 3141592653589793238462643383279502884197169399375105820974944592307816406665
G = (874739451078007766457464989774322083649278607533249481151382481072868806602,
     152666792071518830868575557812948353041420400780739481342941381225525861407)
#: Signatures and hashes live under 2**251.
MAX_VALUE = 2 ** 251


def _inv(v):
    return pow(v, P - 2, P)


def _jdouble(p):
    x, y, z = p
    if not y or not z:
        return (0, 1, 0)
    ysq = y * y % P
    s = 4 * x * ysq % P
    z2 = z * z % P
    m = (3 * x * x + ALPHA * z2 * z2) % P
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
        return _jdouble(p) if s1 == s2 else (0, 1, 0)
    h, r = (u2 - u1) % P, (s2 - s1) % P
    h2 = h * h % P
    h3 = h * h2 % P
    nx = (r * r - h3 - 2 * u1 * h2) % P
    return nx, (r * (u1 * h2 - nx) - s1 * h3) % P, h * p[2] * q[2] % P


def _affine(p):
    if not p[2]:
        return None
    zinv = _inv(p[2])
    return p[0] * zinv * zinv % P, p[1] * zinv * zinv * zinv % P


def _jac(point):
    return (point[0], point[1], 1)


def mul(k, point=G):
    """k x point (affine in, affine out); None at infinity."""
    out, add = (0, 1, 0), _jac(point)
    while k:
        if k & 1:
            out = _jadd(out, add)
        add = _jdouble(add)
        k >>= 1
    return _affine(out)


def on_curve(point):
    x, y = point
    return (y * y - (x * x * x + ALPHA * x + BETA)) % P == 0


# --- Pedersen -------------------------------------------------------------------------------------
# The five points StarkWare derived from pi (nothing up its sleeve): a shift point, then the bases for
# the low 248 and the high 4 bits of each of the two inputs.
PEDERSEN_POINTS = (
    (2089986280348253421170679821480865132823066470938446095505822317253594081284,
     1713931329540660377023406109199410414810705867260802078187082345529207694986),
    (996781205833008774514500082376783249102396023663454813447423147977397232763,
     1668503676786377725805489344771023921079126552019160156920634619255970485781),
    (2251563274489750535117886426533222435294046428347329203627021249169616184184,
     1798716007562728905295480679789526322175868328062420237419143593021674992973),
    (2138414695194151160943305727036575959195309218611738193261179310511854807447,
     113410276730064486255102093846540133784865286929052426931474106396135072156),
    (2379962749567351885752724891227938183011949129833673362440656643086021394946,
     776496453633298175483985398648758586525933812536653089401905292063708816422),
)
_TABLES = {}


def _table(low, high):
    """The 252 points one input's bits add: low x 2^i for 248 bits, then high x 2^i for 4."""
    key = (low, high)
    if key not in _TABLES:
        out, p = [], _jac(low)
        for _ in range(248):
            out.append(p)
            p = _jdouble(p)
        p = _jac(high)
        for _ in range(4):
            out.append(p)
            p = _jdouble(p)
        _TABLES[key] = out
    return _TABLES[key]


def pedersen(x, y):
    point = _jac(PEDERSEN_POINTS[0])
    for value, (low, high) in ((x, PEDERSEN_POINTS[1:3]), (y, PEDERSEN_POINTS[3:5])):
        if not 0 <= value < P:
            raise ValueError("a Pedersen input must be a field element")
        table = _table(low, high)
        for j in range(252):
            if value >> j & 1:
                point = _jadd(point, table[j])
    return _affine(point)[0]


def hash_on_elements(values):
    """starknet.js `computeHashOnElements`: Pedersen folded over [0, *values, len(values)]."""
    acc = 0
    for v in list(values) + [len(values)]:
        acc = pedersen(acc, v)
    return acc


# --- Poseidon (Hades, width 3, 8 full and 83 partial rounds) ---------------------------------------
_ROUNDS_FULL, _ROUNDS_PARTIAL = 8, 83
_RC = None
_MDS = ((3, 1, 1), (1, -1, 1), (1, 1, -2))


def _round_constants():
    global _RC
    if _RC is None:
        _RC = [[int.from_bytes(hashlib.sha256(("Hades%d" % (3 * i + j)).encode()).digest(), "big") % P
                for j in range(3)] for i in range(_ROUNDS_FULL + _ROUNDS_PARTIAL)]
    return _RC


def hades(state):
    rc = _round_constants()
    s = list(state)
    half = _ROUNDS_FULL // 2
    for r in range(_ROUNDS_FULL + _ROUNDS_PARTIAL):
        s = [(v + c) % P for v, c in zip(s, rc[r])]
        if r < half or r >= half + _ROUNDS_PARTIAL:
            s = [pow(v, 3, P) for v in s]
        else:
            s[2] = pow(s[2], 3, P)
        s = [sum(m * v for m, v in zip(row, s)) % P for row in _MDS]
    return s


def poseidon_hash(x, y):
    return hades([x, y, 2])[0]


def poseidon_many(values):
    padded = list(values) + [1]
    if len(padded) % 2:
        padded.append(0)
    state = [0, 0, 0]
    for i in range(0, len(padded), 2):
        state = hades([(state[0] + padded[i]) % P, (state[1] + padded[i + 1]) % P, state[2]])
    return state[0]


# --- felts ----------------------------------------------------------------------------------------

def starknet_keccak(data):
    return int.from_bytes(rail.keccak256(data), "big") & ((1 << 250) - 1)


def selector(name):
    return starknet_keccak(name.encode())


def short_string(text):
    """A Cairo short string: at most 31 ASCII bytes, read as one big-endian felt."""
    if len(text) > 31 or any(ord(c) > 0x7F for c in text):
        raise ValueError("not a Cairo short string: %r" % text)
    n = 0
    for c in text:
        n = (n << 8) | ord(c)
    return n


def felt(value):
    """A felt field's value as starknet.js encodes it: a number, or a string of digits or 0x hex as
    that number, any other string as a short string."""
    if isinstance(value, bool):
        raise ValueError("a felt is not a boolean")
    if isinstance(value, int):
        return value
    text = str(value)
    if re.fullmatch(r"0x[0-9a-fA-F]+", text):
        return int(text, 16)
    if re.fullmatch(r"\d+", text):
        return int(text)
    return short_string(text)


def scale8(decimal_text):
    """A decimal string as an integer of 8 decimals, with no float on the way."""
    m = re.fullmatch(r"(\d+)(?:\.(\d{1,8}))?", str(decimal_text))
    if not m:
        raise ValueError("not a decimal with at most 8 places: %s" % decimal_text)
    return int(m.group(1)) * 100_000_000 + int((m.group(2) or "").ljust(8, "0") or "0")


# --- SNIP-12 revision 0, as Paradex signs it ------------------------------------------------------

DOMAIN_FIELDS = ("name", "chainId", "version")
REQUEST_FIELDS = ("method", "path", "body", "timestamp", "expiration")
ORDER_FIELDS = ("timestamp", "market", "side", "orderType", "size", "price")


def struct_hash(type_name, fields, values):
    encoded = "%s(%s)" % (type_name, ",".join("%s:felt" % f for f in fields))
    return hash_on_elements([starknet_keccak(encoded.encode())] + [felt(values[f]) for f in fields])


def typed_data_hash(primary, fields, chain_id, message, account):
    """The felt a Stark key signs for Paradex typed data on behalf of `account`."""
    domain = struct_hash("StarkNetDomain", DOMAIN_FIELDS, {"name": "Paradex", "chainId": chain_id, "version": "1"})
    return hash_on_elements([short_string("StarkNet Message"), domain, felt(account),
                             struct_hash(primary, fields, message)])


def auth_hash(chain_id, timestamp, expiration, account):
    """What a subkey signs for its JWT (`POST /v1/auth/{pubkey}`)."""
    return typed_data_hash("Request", REQUEST_FIELDS, chain_id, {
        "method": "POST", "path": "/v1/auth", "body": "", "timestamp": int(timestamp),
        "expiration": int(expiration)}, account)


def order_hash(chain_id, timestamp_ms, market, side, size, price, account):
    """What a subkey signs for one LIMIT order: side BUY is 1, SELL 2; size and price at 8 decimals."""
    return typed_data_hash("Order", ORDER_FIELDS, chain_id, {
        "timestamp": int(timestamp_ms), "market": market, "side": "1" if side == "BUY" else "2",
        "orderType": "LIMIT", "size": scale8(size), "price": scale8(price)}, account)


# --- Stark ECDSA (RFC 6979 nonces, as @scure/starknet signs) --------------------------------------

def _bits2int(data):
    data = data.lstrip(b"\x00")
    n = int.from_bytes(data, "big") if data else 0
    delta = len(data) * 8 - 252
    return n >> delta if delta > 0 else n


def _message(h):
    """@scure/starknet's bits2int_modN: a 63-hex-digit hash is shifted a nibble first, which for any
    hash under 2**252 leaves it as it was."""
    text = "%x" % h
    if len(text) == 63:
        text += "0"
    if len(text) % 2:
        text = "0" + text
    return _bits2int(bytes.fromhex(text)) % N


def _drbg_k(d, m):
    x, h = d.to_bytes(32, "big"), m.to_bytes(32, "big")
    k, v = b"\x00" * 32, b"\x01" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        yield _bits2int(v)
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def public_key(private):
    """The Stark key (the public point's x) of a private key."""
    if not 0 < private < N:
        raise ValueError("a Stark private key is in [1, n)")
    return mul(private)[0]


def sign(msg_hash, private):
    """(r, s) over a field-element hash, high s kept, as Paradex and starknet.js take it."""
    if not 0 <= msg_hash < MAX_VALUE:
        raise ValueError("a Stark message hash is under 2**251")
    m = _message(msg_hash)
    for k in _drbg_k(private, m):
        if not 0 < k < N:
            continue
        r = mul(k)[0] % N
        if not r:
            continue
        s = pow(k, N - 2, N) * (m + r * private) % N
        if not s or r >= MAX_VALUE or pow(s, N - 2, N) >= MAX_VALUE:
            continue
        return r, s


def _y_of(x):
    """A point's y for x (either root): P is 1 mod 4, so Tonelli-Shanks."""
    rhs = (x * x * x + ALPHA * x + BETA) % P
    if pow(rhs, (P - 1) // 2, P) != 1:
        return None
    q, s = P - 1, 0
    while q % 2 == 0:
        q, s = q // 2, s + 1
    z = 3
    while pow(z, (P - 1) // 2, P) != P - 1:
        z += 1
    m, c, t, r = s, pow(z, q, P), pow(rhs, q, P), pow(rhs, (q + 1) // 2, P)
    while t != 1:
        i, t2 = 0, t
        while t2 != 1:
            t2, i = t2 * t2 % P, i + 1
        b = pow(c, 1 << (m - i - 1), P)
        m, c, t, r = i, b * b % P, t * b * b % P, r * b % P
    return r


def verify(msg_hash, r, s, stark_key):
    """Whether (r, s) signs `msg_hash` for the Stark key (an x; either y)."""
    if not (0 < r < MAX_VALUE and 0 < s < N and 0 <= msg_hash < MAX_VALUE):
        return False
    y = _y_of(stark_key)
    if y is None:
        return False
    w = pow(s, N - 2, N)
    if w >= MAX_VALUE:
        return False
    m = _message(msg_hash)
    for point in ((stark_key, y), (stark_key, P - y)):
        a = _jadd(_jac(mul(m * w % N)), _jac(mul(r * w % N, point)))
        got = _affine(a)
        if got and got[0] % N == r:
            return True
    return False


def signature_string(r, s):
    """Paradex's `["r","s"]`, decimal."""
    return '["%d","%d"]' % (r, s)


def hex_felt(n):
    return "0x%x" % n


# --- a v3 INVOKE, signed by an EVM-owned (eip191) Argent account ----------------------------------

def execute_calldata(calls):
    """A Cairo 1 account's `__execute__` calldata: [n, (to, selector, len, ...data)...]; a u256 is
    {low, high}."""
    out = [len(calls)]
    for call in calls:
        data = []
        for a in call["calldata"]:
            if isinstance(a, dict):
                data += [felt(a["low"]), felt(a["high"])]
            else:
                data.append(felt(a))
        out += [felt(call["contractAddress"]), selector(call["entrypoint"]), len(data)] + data
    return out


def _bound(name, amount, price):
    return (short_string(name) << 192) | (amount << 128) | price


def invoke_v3_hash(sender, calldata, nonce, chain_id, bounds, tip=0):
    """The v3 INVOKE hash (Starknet 0.13.4+, L1 data gas), nonce and fee DA modes L1. `bounds` is
    {l1_gas, l2_gas, l1_data_gas: (max_amount, max_price_per_unit)}."""
    return poseidon_many([
        short_string("invoke"), 3, felt(sender),
        poseidon_many([tip, _bound("L1_GAS", *bounds["l1_gas"]), _bound("L2_GAS", *bounds["l2_gas"]),
                       _bound("L1_DATA", *bounds["l1_data_gas"])]),
        poseidon_many([]), felt(chain_id), nonce, 0, poseidon_many([]), poseidon_many(calldata)])


def invoke_fields(sender, calls, nonce, chain_id, bounds, tip=0):
    """The INVOKE v3 transaction's fields, as the Butler runtime takes them to sign (it computes the hash
    itself): every felt as 0x hex, each call's selector from its entrypoint, a u256 as low then high.
    `chain_id` is the chain's short string or a felt."""
    h = lambda v: "0x%x" % v
    out_calls = []
    for call in calls:
        data = []
        for a in call["calldata"]:
            data += [felt(a["low"]), felt(a["high"])] if isinstance(a, dict) else [felt(a)]
        out_calls.append({"to": h(felt(call["contractAddress"])), "selector": h(selector(call["entrypoint"])),
                          "calldata": [h(v) for v in data]})
    return {"sender": h(felt(sender)), "calls": out_calls, "nonce": h(nonce),
            "resourceBounds": {k: {"max_amount": h(a), "max_price_per_unit": h(b)} for k, (a, b) in bounds.items()},
            "tip": h(tip), "chainId": chain_id if isinstance(chain_id, str) else h(chain_id)}


def argent_eip191_signature(eth_address, signature_hex):
    """An Argent account's signature for an EIP-191 owner: [count, Eip191 variant, eth address,
    r.low, r.high, s.low, s.high, y_parity]."""
    raw = signature_hex[2:] if signature_hex.startswith("0x") else signature_hex
    if not re.fullmatch(r"[0-9a-fA-F]{130}", raw):
        raise ValueError("expected a 65-byte secp256k1 signature")
    r, s, v = int(raw[:64], 16), int(raw[64:128], 16), int(raw[128:], 16)
    mask = (1 << 128) - 1
    return [1, 3, int(eth_address, 16), r & mask, r >> 128, s & mask, s >> 128, v - 27 if v >= 27 else v]
