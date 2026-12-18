#!/usr/bin/env python3
"""Refresh the wallet's Aave row once a lend or withdrawal card has gone through.

    refresh.py <ADDRESS> <KEY>

`aave.py` starts it in the background when `supply` or `withdraw` files an approval card. The
owner approves that card after Butler's turn has ended, so the sync Butler runs after a chat
command reads the row before the money has moved. This waits on the card, then runs the
narrowed sync for this wallet. A card turned down, or not settled within two hours, syncs
nothing: the hourly sync covers it.
"""
import json
import os
import subprocess
import sys
import time

sys.dont_write_bytecode = True

# The installed folder is the skill's hub name, which the narrowed sync takes.
SKILL = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))) or "aave"
ENDED = {"rejected", "failed", "expired", "superseded"}
LIMIT = 2 * 3600
# A confirmed card's transaction is in a block a moment later; the row reads the chain.
SETTLE = 10


def status(key):
    """The card's approvalStatus, or None when it cannot be read just now."""
    try:
        r = subprocess.run(["bevo-read", "request", key, "--route", "execute", "--json"],
                           capture_output=True, text=True, timeout=30)
        return json.loads(r.stdout).get("approvalStatus") if r.returncode == 0 else None
    except Exception:
        return None


def confirmed(key, clock=time.monotonic, sleep=time.sleep):
    start = clock()
    while clock() - start < LIMIT:
        got = status(key)
        if got == "confirmed":
            return True
        if got in ENDED:
            return False
        sleep(10 if clock() - start < 600 else 60)
    return False


def main(argv, clock=time.monotonic, sleep=time.sleep):
    if len(argv) != 2:
        return 2
    address, key = argv
    if not confirmed(key, clock, sleep):
        return 0
    sleep(SETTLE)
    try:
        subprocess.run(["bevo-platforms", "sync", "--venue", SKILL, "--wallet", address],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
