"""How much of a wallet's USDC on Aave V3 (Base) was put in, and how much is interest.

aUSDC stores, per wallet, its scaled balance and the pool's income index at the last change
of that balance. The index only ever rises, so it names one block. Reading the block before
it gives the change itself, and the index of the change before that. `position` walks back
this way to the last time the wallet held nothing, so a position that was closed earlier
never counts towards this one, and aUSDC sent or received directly is not missed. AaveKit's
history lists neither, which is why it only serves to find blocks quickly here.

Each change is immutable once found and is kept in $BEVO_SKILL_DATA_DIR/aave-lending, so a
long history is read once, over several runs if it has to be.
"""
import json
import os
import random
import re
import tempfile
import time
import urllib.request

import aavekit

# Keyless, and all serve eth_call at old blocks; base-rpc.publicnode.com does not.
RPCS = ["https://mainnet.base.org", "https://base.api.pocket.network", "https://base.gateway.tenderly.co",
        "https://base.drpc.org", "https://base-public.nodies.app"]
MULTICALL = "0xca11bde05977b3631167028862be2a173976ca11"
POOL = "a238dd80c259a72e81d7e4664a9801593f98d1c5"
USDC = "833589fcd6edb6e08f4c7c32d4f71b54bda02913"
AUSDC = "4e65fe4dba92790696d040ac24aa414708f5c0ab"
RAY = 10**27
FLOOR = 8_192_238  # the block before Aave listed USDC on Base
LAG = 6            # blocks behind the head, so every RPC has the block and it will not be reorganised
BUDGET = 20        # seconds; the Platforms sync stops a script that takes much longer
KEEP_DAYS = 90


class Unavailable(Exception):
    pass


def _word(x):
    return x.rjust(64, "0")


def _multicall(calls):
    """Calldata for Multicall3 `aggregate` of (address, calldata) pairs, each calldata one argument long."""
    items = [_word(to) + _word("40") + _word("24") + data + "0" * 56 for to, data in calls]
    size, n = len(items[0]) // 2, len(items)
    return ("0x252dba42" + _word("20") + _word("%x" % n)
            + "".join(_word("%x" % (32 * n + i * size)) for i in range(n)) + "".join(items))


class Chain:
    """Reads of one wallet at a given block, over keyless RPCs, until `deadline` (time.monotonic)."""

    def __init__(self, user, deadline):
        self.user, self.deadline = user.lower(), deadline
        self.turn = random.randrange(len(RPCS))

    def rpc(self, method, params):
        err, tries = "no time left", 0
        while time.monotonic() < self.deadline:
            url = RPCS[self.turn % len(RPCS)]
            self.turn += 1
            tries += 1
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
            try:
                req = urllib.request.Request(url, body, {"Content-Type": "application/json",
                                                         "User-Agent": "butler-aave-lending"})
                left = max(1, min(8, self.deadline - time.monotonic()))
                with urllib.request.urlopen(req, timeout=left) as f:
                    got = json.loads(f.read().decode())
                if got.get("result") not in (None, "", "0x"):
                    return got["result"]
                err = "%s: %s" % (url, got.get("error") or "empty result")
            except Exception as e:
                err = "%s: %s" % (url, e)
            if tries >= 2 * len(RPCS):
                break
            time.sleep(0.1 * tries)
        raise Unavailable(str(err)[:200])

    def head(self):
        return int(self.rpc("eth_blockNumber", []), 16) - LAG

    def snap(self, block):
        """(income index, scaled balance, index at the last change) at `block`, read together."""
        who = _word(self.user[2:])
        data = _multicall([(POOL, "d15e0053" + _word(USDC)), (AUSDC, "1da24f3e" + who), (AUSDC, "e0753986" + who)])
        raw = self.rpc("eth_call", [{"to": MULTICALL, "data": data}, hex(block)])[2:]
        word = lambda at: int(raw[at * 64:(at + 1) * 64] or "0", 16)
        # blockNumber, offset, then the array: its length, an offset per answer, and each answer's length and value.
        if word(0) != block or word(2) != 3:
            raise Unavailable("block %d read wrong" % block)
        # Before the market existed a call answers no bytes at all: nothing lent.
        answers = [3 + word(3 + i) // 32 for i in range(3)]
        return tuple(word(at + 1) if word(at) else 0 for at in answers)

    def block_of(self, tx):
        got = self.rpc("eth_getTransactionReceipt", [tx])
        return int(got["blockNumber"], 16)


def _locate(chain, index, bounds, snaps, hints):
    """The first block whose income index reaches `index`, and fills `snaps` either side of it.
    `bounds` is [a block before it, a block at or after it], narrowed in place as the search goes."""
    lo, hi = bounds

    def see(block):
        nonlocal lo, hi
        if block not in snaps:
            snaps[block] = chain.snap(block)
        if snaps[block][0] >= index:
            hi = min(hi, block)
        else:
            lo = max(lo, block)
        bounds[:] = lo, hi

    see(hi)
    see(lo)
    # A listed supply or withdrawal is usually the change itself; if not, it still narrows the search.
    # Blocks of one second share an index, so the first of them can be a few blocks before it.
    hint = hints.before(hi)
    if hint is not None and lo < hint:
        see(hint)
        back = 1
        while hi <= hint and lo < hint - back and back <= 64:
            see(hint - back)
            back *= 2
    while hi - lo > 1:
        width = hi - lo
        rise = max(snaps[hi][0] - snaps[lo][0], 1)
        guess = min(max(lo + (index - snaps[lo][0]) * width // rise, lo + 1), hi - 1)
        see(guess)
        # The index rises almost evenly, so the block is close by: close the other side in too.
        near = max(4, width // 64)
        see(max(guess - near, lo) if hi == guess else min(guess + near, hi))
        if hi - lo > width // 4:
            see((lo + hi) // 2)
    see(hi - 1)
    if snaps[hi][0] != index:
        raise Unavailable("no block holds index %d" % index)
    return hi


class _Hints:
    """Blocks of the supplies and withdrawals AaveKit lists, newest first, each looked up only when reached."""

    def __init__(self, chain):
        self.chain, self.txs, self.block = chain, None, None

    def before(self, hi):
        """The newest listed block at or before `hi`, or None."""
        try:
            if self.txs is None:
                self.txs = aavekit.hashes(self.chain.user)
            while self.block is None or self.block > hi:
                if not self.txs:
                    return None
                self.block = self.chain.block_of(self.txs.pop(0))
            return self.block
        except aavekit.Unavailable:
            self.txs = []
            return None


def _path(user):
    base = os.environ.get("BEVO_SKILL_DATA_DIR")
    return os.path.join(base, "aave-lending", user.lower() + ".json") if base else None


def _load(user):
    """({(index, scaled balance after): (block, scaled balance before, index before)}, and the
    search that ran out of time as [index, block before, block at or after] or None)"""
    path = _path(user)
    try:
        with open(path) as f:
            saved = json.load(f)
        steps = {(int(i), int(after)): (int(block), int(before), int(prev))
                 for i, after, block, before, prev in saved["steps"]}
        search = saved.get("search")
        if search is not None:
            index, lo, hi = (int(n) for n in search)
            search = [index, lo, hi] if FLOOR <= lo < hi else None
        return steps, search
    except Exception:
        return {}, None


def _save(user, steps, search):
    path = _path(user)
    if not path:
        return
    try:
        folder = os.path.dirname(path)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        # Strings: the indexes are past what other JSON readers keep exact.
        rows = [[str(n) for n in (*key, *step)] for key, step in steps.items()]
        fd, tmp = tempfile.mkstemp(dir=folder)
        with os.fdopen(fd, "w") as f:
            json.dump({"steps": rows, "search": search and [str(n) for n in search]}, f)
        os.replace(tmp, path)
        old = time.time() - KEEP_DAYS * 86400
        for name in os.listdir(folder):
            other = os.path.join(folder, name)
            if os.path.getmtime(other) < old:
                os.remove(other)
    except OSError:
        pass


def _usdc(scaled, index):
    return (scaled * index + RAY // 2) // RAY


def rate(budget=8):
    """What lenders earn now, APY in percent, as `aave.py status` says it; None when unreadable."""
    try:
        raw = Chain("0x" + "0" * 40, time.monotonic() + budget).rpc(
            "eth_call", [{"to": "0x" + POOL, "data": "0x35ea6a75" + _word(USDC)}, "latest"])
        ray = int(raw[2 + 2 * 64:2 + 3 * 64], 16)
    except (Unavailable, ValueError):
        return None
    return round(((1 + ray / RAY / 31536000) ** 31536000 - 1) * 100, 2)


def position(user, budget=BUDGET, chain=None):
    """{"balance", "put_in", "used", "detail"}, amounts in USDC base units, interest included in `balance`.

    `put_in` is what went in and has not come out since the wallet last held nothing, between 0
    and the balance. It is None, with the reason in `detail`, while the history is not read to
    its start. `used` is whether the wallet ever lent here. A balance that cannot be read raises
    Unavailable.
    """
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", user):
        raise Unavailable("not an address")
    chain = chain or Chain(user, time.monotonic() + budget)
    head = chain.head()
    snaps = {head: chain.snap(head)}
    income, scaled, index = snaps[head]
    balance = _usdc(scaled, income)
    if not scaled:
        return {"balance": 0, "put_in": 0, "used": index > 0, "detail": None}
    (cached, resume), kept, search = _load(user), {}, None
    net, hi, hints = 0, head, _Hints(chain)
    try:
        while scaled:
            step = cached.get((index, scaled))
            if step is None:
                bounds = [FLOOR, hi]
                # An index names one block for good, so an unfinished search goes on where it stopped.
                if resume and resume[0] == index and resume[2] <= hi:
                    bounds = resume[1:]
                try:
                    block = _locate(chain, index, bounds, snaps, hints)
                except Unavailable:
                    search = [index, *bounds]
                    raise
                _, before, prev = snaps[block - 1]
                if prev >= index:
                    raise Unavailable("the change at block %d does not lead back" % block)
                step = (block, before, prev)
            kept[(index, scaled)] = step
            block, before, prev = step
            net += _usdc(scaled, index) - _usdc(before, index)
            scaled, index, hi = before, prev, block - 1
            snaps = {b: s for b, s in snaps.items() if b <= hi}
    except Unavailable as e:
        return {"balance": balance, "put_in": None, "used": True, "detail": "history not read to its start: %s" % e}
    finally:
        if kept != cached or search != resume:
            _save(user, kept, search)
    return {"balance": balance, "put_in": min(max(net, 0), balance), "used": True, "detail": None}
