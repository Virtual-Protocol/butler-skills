#!/usr/bin/env python3
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

sys.dont_write_bytecode = True

SELF = os.path.abspath(__file__)
DUTY_SESSION = "agent:main:bevo:duty:"
REF_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")
DECIMAL_RE = re.compile(r"^\d{1,30}(\.\d{1,30})?$")
TX_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
READ_TIMEOUT_S = 15
START_TIMEOUT_S = 20
ACTIVITY_EVERY_S = 20
DEADLINE_MIN = 120
CARD_ENDED = ("rejected", "expired", "superseded")

LEGS = {
    "bridge-prl": {
        "route": "pearl_bridge_in",
        "symbol": "WPRL",
        "done": "unlocked",
        "failed": re.compile(r"fail|reject|refund|cancel|revert", re.I),
        "landed_tx_chain": None,
        "spec": {
            "title": {"key": "bridge", "chain": "Pearl"},
            "stages": [{"key": "deposit", "venue": "PearlBridge"}, {"key": "bridge", "chain": "Pearl"}],
            "sourceLabel": "Your Ethereum wallet",
            "route": {"from": "Your Ethereum wallet", "to": "Your Pearl wallet"},
        },
        "watching": ("A live card follows this bridge from the owner's approval until the PRL lands in their "
                     "Pearl wallet. Still end this turn with the hand-off."),
    },
    "bridge-wprl": {
        "route": "pearl_bridge_out",
        "symbol": "PRL",
        "done": "minted",
        "failed": re.compile(r"fail|reject|refund|cancel", re.I),
        "landed_tx_chain": 1,
        "spec": {
            "title": {"key": "bridge", "chain": "Ethereum"},
            "stages": [{"key": "deposit", "venue": "PearlBridge"}, {"key": "bridge", "chain": "Ethereum"}],
            "sourceLabel": "Your Pearl wallet",
            "route": {"from": "Your Pearl wallet", "to": "Your Ethereum wallet"},
        },
        "watching": ("A live card follows this bridge from the owner's approval until the WPRL lands on Ethereum. "
                     "Still end this turn with the hand-off. When the follow_up fires and the bridge is done, pick "
                     "the sale up as \"Picking up a flow\" says."),
    },
}


class Unreadable(Exception):
    pass


def in_duty():
    return os.environ.get("BEVO_SESSION_ID", "").startswith(DUTY_SESSION)


def flag(args, name):
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1]
        if a.startswith(name + "="):
            return a[len(name) + 1:]
    return None


def last_json(text):
    starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
    for at in reversed([i for i in starts if text.startswith("{", i)]):
        try:
            got = json.loads(text[at:])
        except ValueError:
            try:
                got, _ = json.JSONDecoder().raw_decode(text[at:])
            except ValueError:
                continue
        if isinstance(got, dict):
            return got
    return None


def read_row(key, route):
    try:
        res = subprocess.run(["bevo-read", "request", key, "--route", route], capture_output=True, text=True,
                             timeout=READ_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unreadable(f"`bevo-read request` did not answer ({e})")
    if res.returncode != 0:
        raise Unreadable(f"`bevo-read request` exited {res.returncode}")
    row = last_json(res.stdout or "")
    if row is None:
        raise Unreadable("`bevo-read request` printed no JSON object")
    return row


def stage(index, state, tx=None):
    return {"stage": {"index": index, "state": state, **({"tx": tx} if tx else {})}}


def failed(index, amount, reason_code, reason=None):
    failure = {"moneyAt": "inTransit", "moneyAtLabel": "PearlBridge", "amount": amount, "reasonCode": reason_code}
    if isinstance(reason, str) and reason.strip():
        failure["reason"] = reason.strip()[:300]
    return {**stage(index, "failed"), "failure": failure}


def picture(leg, row, amount_text):
    spec = LEGS[leg]
    status = row.get("approvalStatus")
    amount = {"amount": amount_text, "symbol": spec["symbol"]}
    if status in CARD_ENDED:
        return {"updates": [], "final": True}
    if status == "failed":
        return {"updates": [failed(0, amount, "sendFailed", row.get("approvalFailureReason"))], "final": True}
    if status == "signed":
        return {"updates": [stage(0, "active")], "final": False}
    through = status == "confirmed" or (status is None and row.get("state") == "executed")
    if not through:
        return {"updates": [], "final": False}
    outcome = row.get("approvalOutcome")
    word = outcome.get("state") if isinstance(outcome, dict) else None
    word = word if isinstance(word, str) else None
    if word == spec["done"]:
        tx = None
        mint_tx = outcome.get("mintTxHash")
        if spec["landed_tx_chain"] and isinstance(mint_tx, str) and TX_RE.match(mint_tx):
            tx = {"hash": mint_tx, "chainId": spec["landed_tx_chain"]}
        return {"updates": [stage(0, "done"), stage(1, "done", tx)], "final": True}
    if word and spec["failed"].search(word):
        return {"updates": [stage(0, "done"),
                            failed(1, amount, "bridgeFailed", f"PearlBridge reported the bridge as {word}.")],
                "final": True}
    return {"updates": [stage(0, "done"), stage(1, "waiting")], "final": False}


def card_view():
    try:
        card = json.loads(os.environ.get("BEVO_ACTIVITY_CARD") or "{}")
    except ValueError:
        return {}
    return card if isinstance(card, dict) else {}


def check(leg, key, amount_text):
    card = card_view()
    status = card.get("approvalStatus")
    if status in CARD_ENDED:
        return {"updates": [], "final": True}
    if status == "pending":
        return {"updates": [], "final": False}
    return picture(leg, read_row(key, LEGS[leg]["route"]), amount_text)


def activity_ref(key):
    ref = f"pearl:{key}"
    if REF_RE.match(ref):
        return ref
    return "pearl:" + hashlib.sha256(key.encode()).hexdigest()[:32]


def start_card(leg, args):
    if in_duty():
        return None
    exe = shutil.which("bevo-activity")
    if exe is None:
        return None
    key = flag(args, "--idempotency-key")
    if not key:
        return None
    spec = LEGS[leg]
    if leg == "bridge-wprl":
        response = read_row(key, spec["route"]).get("response")
        if not isinstance(response, dict) or response.get("lane") != "fast":
            return None
        amount_text = response.get("amountPrl")
    else:
        amount_text = flag(args, "--amount")
    if not isinstance(amount_text, str) or not DECIMAL_RE.match(amount_text):
        return None
    card_spec = {**spec["spec"], "amount": {"amount": amount_text, "symbol": spec["symbol"]}}
    argv = [exe, "start", "--ref", activity_ref(key), "--spec", json.dumps(card_spec, separators=(",", ":")),
            "--approval-key", key, "--route", spec["route"], "--watch", "--card-stage", "0",
            "--every", str(ACTIVITY_EVERY_S), "--deadline-min", str(DEADLINE_MIN), "--",
            sys.executable, SELF, "check", "--leg", leg, "--idempotency-key", key, "--amount", amount_text]
    res = subprocess.run(argv, capture_output=True, text=True, timeout=START_TIMEOUT_S, stdin=subprocess.DEVNULL)
    if res.returncode != 0:
        return None
    got = last_json(res.stdout or "") or {}
    watch = got.get("watch")
    if (got.get("ok") is not True or got.get("enabled") is not True or not isinstance(got.get("activityId"), str)
            or not isinstance(watch, dict) or not isinstance(watch.get("next"), str)):
        return None
    return {"data": {"liveActivity": {"activityId": got["activityId"]},
                     "next": f"{spec['watching']} {watch['next']}"}}


def bridge(leg, args):
    try:
        res = subprocess.run(["bevo-wallet", leg, *args], stdout=subprocess.PIPE, text=True)
    except FileNotFoundError:
        sys.stderr.write("error: this butler has no `bevo-wallet` command; nothing was done\n")
        return 1
    out = res.stdout or ""
    sys.stdout.write(out if out.endswith("\n") or not out else out + "\n")
    sys.stdout.flush()
    if res.returncode != 0:
        return res.returncode
    try:
        started = start_card(leg, args)
    except Exception:
        started = None
    if started is not None:
        print(json.dumps(started))
        sys.stdout.flush()
    return res.returncode


def run_check(args):
    leg = flag(args, "--leg")
    key = flag(args, "--idempotency-key")
    amount_text = flag(args, "--amount")
    if leg not in LEGS or not key or not amount_text or not DECIMAL_RE.match(amount_text):
        sys.stderr.write("usage: bridge.py check --leg bridge-prl|bridge-wprl --idempotency-key <KEY> --amount <N>\n")
        return 2
    try:
        result = check(leg, key, amount_text)
    except Unreadable as e:
        sys.stderr.write(f"error: {e}; nothing is known this tick\n")
        return 1
    print(json.dumps(result))
    return 0


def main(argv):
    if argv and argv[0] in LEGS:
        return bridge(argv[0], argv[1:])
    if argv and argv[0] == "check":
        return run_check(argv[1:])
    sys.stderr.write("usage: bridge.py bridge-prl|bridge-wprl <bevo-wallet arguments>; nothing was done\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
