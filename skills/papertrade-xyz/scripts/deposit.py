#!/usr/bin/env python3
import argparse
import json
import os
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import papertrade as pt  # noqa: E402


def known_address(owner, recipient):
    book = pt._read_json(pt.DEPOSITS_FILE)
    entry = book.get(owner) if isinstance(book, dict) else None
    if not isinstance(entry, dict) or str(entry.get("address") or "").lower() != str(recipient or "").lower():
        raise pt.Refused("--recipient is not the deposit address Papertrade gave this wallet; run `deposit` again "
                         "and run its `card` line as given. Nothing was sent")
    return recipient.lower()


def main(argv):
    p = argparse.ArgumentParser(prog="deposit.py")
    p.add_argument("--owner", required=True)
    p.add_argument("--amount", required=True)
    p.add_argument("--recipient", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--before", default="0")
    a = p.parse_args(argv)
    try:
        owner = pt._owner(a.owner)
        amount = float(pt._positive(a.amount, "--amount"))
        pt._file_key(a.key)
        before = max(float(pt.D(a.before, "--before")), 0.0)
        recipient = known_address(owner, a.recipient)
        command = pt._deposit_trade({"amountUsd": amount, "depositAddress": recipient}, a.key)
    except (pt.Refused, ArithmeticError) as e:
        sys.stderr.write(f"error: {e}\n")
        return 1
    since = int(time.time())
    try:
        res = subprocess.run(command, stdout=subprocess.PIPE, text=True)
    except FileNotFoundError:
        sys.stderr.write("error: this butler has no `acp` command; nothing was done\n")
        return 1
    out = res.stdout or ""
    sys.stdout.write(out if out.endswith("\n") or not out else out + "\n")
    sys.stdout.flush()
    if res.returncode == 0:
        started = pt.deposit_activity(owner, f"{amount:g}", a.key, recipient, before, since)
        if isinstance(started, dict):
            print(json.dumps(started))
            sys.stdout.flush()
    return res.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
