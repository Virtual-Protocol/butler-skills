"""Keccak-256, secp256k1 and EIP-712 for the papertrade-xyz helper. Stdlib only.

Papertrade's session key signs inside the helper, so the curve and the hash are here rather
than in a dependency: a skill installs no packages, and the Butler's sync re-hashes every file.
"""

import hashlib
import hmac
import re
import secrets

# ---- keccak-256 (Ethereum's, not hashlib's sha3_256) -------------------------------

_RC = [0x1, 0x8082, 0x800000000000808A, 0x8000000080008000, 0x808B, 0x80000001, 0x8000000080008081,
       0x8000000000008009, 0x8A, 0x88, 0x80008009, 0x8000000A, 0x8000808B, 0x800000000000008B,
       0x8000000000008089, 0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x800A,
       0x800000008000000A, 0x8000000080008081, 0x8000000000008080, 0x80000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M64 = (1 << 64) - 1


def _rol(x, n):
    return ((x << n) | (x >> (64 - n))) & _M64 if n else x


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


def keccak(data: bytes) -> bytes:
    rate = 136
    buf = bytearray(data) + b"\x01"
    while len(buf) % rate:
        buf += b"\x00"
    buf[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for i in range(0, len(buf), rate):
        block = buf[i:i + rate]
        for j in range(rate // 8):
            a[j % 5][j // 5] ^= int.from_bytes(block[8 * j:8 * j + 8], "little")
        a = _keccak_f(a)
    return b"".join(a[j % 5][j // 5].to_bytes(8, "little") for j in range(4))


# ---- secp256k1 ---------------------------------------------------------------------

_P = 2 ** 256 - 2 ** 32 - 977
_N = 115792089237316195423570985008687907852837564279074904382605163141518161494337
_G = (55066263022277343669578718895168534326250603453777594175500187360389116729240,
      32670510020758816978083085130507043184471273380659243275938904335757337482424)


def _add(p, q):
    if p is None:
        return q
    if q is None:
        return p
    if p[0] == q[0] and (p[1] + q[1]) % _P == 0:
        return None
    if p == q:
        m = 3 * p[0] * p[0] * pow(2 * p[1], -1, _P) % _P
    else:
        m = (q[1] - p[1]) * pow(q[0] - p[0], -1, _P) % _P
    x = (m * m - p[0] - q[0]) % _P
    return x, (m * (p[0] - x) - p[1]) % _P


def _mul(k, p):
    r = None
    while k:
        if k & 1:
            r = _add(r, p)
        p = _add(p, p)
        k >>= 1
    return r


def _address_of_point(pt) -> str:
    return "0x" + keccak(pt[0].to_bytes(32, "big") + pt[1].to_bytes(32, "big"))[12:].hex()


def checksum(address: str) -> str:
    raw = address[2:].lower()
    digest = keccak(raw.encode()).hex()
    return "0x" + "".join(c.upper() if int(digest[i], 16) >= 8 else c for i, c in enumerate(raw))


def new_key() -> str:
    while True:
        d = int.from_bytes(secrets.token_bytes(32), "big")
        if 0 < d < _N:
            return d.to_bytes(32, "big").hex()


def _key_int(private_key: str) -> int:
    raw = private_key[2:] if private_key.startswith("0x") else private_key
    if not re.fullmatch(r"[0-9a-fA-F]{64}", raw):
        raise ValueError("a private key is 32 bytes of hex")
    d = int(raw, 16)
    if not 0 < d < _N:
        raise ValueError("not a private key")
    return d


def address_of(private_key: str) -> str:
    """The key's address, lowercased."""
    return _address_of_point(_mul(_key_int(private_key), _G))


def _rfc6979_k(d: int, digest: bytes) -> int:
    x = d.to_bytes(32, "big")
    h = (int.from_bytes(digest, "big") % _N).to_bytes(32, "big")
    v, k = b"\x01" * 32, b"\x00" * 32
    k = hmac.new(k, v + b"\x00" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    k = hmac.new(k, v + b"\x01" + x + h, hashlib.sha256).digest()
    v = hmac.new(k, v, hashlib.sha256).digest()
    while True:
        v = hmac.new(k, v, hashlib.sha256).digest()
        cand = int.from_bytes(v, "big")
        if 1 <= cand < _N:
            return cand
        k = hmac.new(k, v + b"\x00", hashlib.sha256).digest()
        v = hmac.new(k, v, hashlib.sha256).digest()


def sign_vrs(digest: bytes, private_key: str) -> dict:
    """The signature as Papertrade's intents carry it: v (27 or 28) and r, s as 0x-hex words."""
    d = _key_int(private_key)
    z = int.from_bytes(digest, "big")
    k = _rfc6979_k(d, digest)
    point = _mul(k, _G)
    r = point[0] % _N
    s = pow(k, -1, _N) * (z + r * d) % _N
    parity = point[1] & 1
    if s > _N // 2:
        s, parity = _N - s, parity ^ 1
    return {"v": str(27 + parity), "r": "0x%064x" % r, "s": "0x%064x" % s}


def split(signature: str):
    """(v, r, s) of a 65-byte hex signature; ValueError when it is not one."""
    raw = signature[2:] if isinstance(signature, str) and signature.startswith("0x") else str(signature)
    if not re.fullmatch(r"[0-9a-fA-F]{130}", raw):
        raise ValueError("a signature is 65 bytes of hex (0x and 130 characters)")
    v = int(raw[128:130], 16)
    if v < 27:
        v += 27
    r, s = int(raw[:64], 16), int(raw[64:128], 16)
    if v not in (27, 28) or not (0 < r < _N and 0 < s < _N):
        raise ValueError("not a signature")
    return v, r, s


def recover(digest: bytes, signature: str) -> str:
    """The address, lowercased, that signed `digest`."""
    v, r, s = split(signature)
    y = pow((pow(r, 3, _P) + 7) % _P, (_P + 1) // 4, _P)
    if (y & 1) != ((v - 27) & 1):
        y = _P - y
    z = int.from_bytes(digest, "big")
    r_inv = pow(r, -1, _N)
    return _address_of_point(_add(_mul(s * r_inv % _N, (r, y)), _mul((-z * r_inv) % _N, _G)))


# ---- EIP-712 -----------------------------------------------------------------------

DOMAIN_FIELDS = (("name", "string"), ("version", "string"), ("chainId", "uint256"),
                 ("verifyingContract", "address"))


def _word(kind: str, value) -> bytes:
    if kind == "address":
        return bytes(12) + bytes.fromhex(str(value)[2:])
    if kind == "bool":
        return (1 if value in (True, "true", 1) else 0).to_bytes(32, "big")
    if kind == "bytes32":
        return bytes.fromhex(str(value)[2:])
    if kind == "string":
        return keccak(str(value).encode())
    if kind.startswith("uint"):
        return int(value).to_bytes(32, "big")
    raise ValueError(f"no encoding for {kind}")


def _encode(kind: str, value) -> bytes:
    if kind.endswith("[]"):
        return keccak(b"".join(_word(kind[:-2], v) for v in value))
    return _word(kind, value)


def struct_hash(primary: str, fields, message: dict) -> bytes:
    head = f"{primary}(" + ",".join(f"{t} {n}" for n, t in fields) + ")"
    return keccak(keccak(head.encode()) + b"".join(_encode(t, message[n]) for n, t in fields))


def typed_digest(domain: dict, primary: str, fields, message: dict) -> bytes:
    """EIP-712 digest of a flat struct whose arrays hold only words. `fields` is [(name, type)]
    in signing order; the domain carries all four of name, version, chainId, verifyingContract."""
    return keccak(b"\x19\x01" + struct_hash("EIP712Domain", DOMAIN_FIELDS, domain)
                  + struct_hash(primary, fields, message))


def domain_separator(domain: dict) -> bytes:
    return struct_hash("EIP712Domain", DOMAIN_FIELDS, domain)
