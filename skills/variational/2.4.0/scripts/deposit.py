import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from decimal import Decimal, InvalidOperation

VENUE = "Variational"
SYMBOL = "USDC"
WALLET_LABEL = "Your wallet on Arbitrum"
TRANSIT_LABEL = "Arbitrum"
KEY_RE = re.compile(r"^[A-Za-z0-9:_.-]{1,128}$")
DECIMAL_RE = re.compile(r"^\d{1,30}(\.\d{1,30})?$")
APPROVAL_RE = re.compile(r"^approvalId: (\d+)$")
DUTY_PREFIX = "agent:main:bevo:duty:"
START_TIMEOUT_S = 20
CHECK_TIMEOUT_S = 30
EVERY_S = 20
DEADLINE_MIN = 60
REASON_MAX = 300
WATCHING = (
    "A live card follows this deposit from the owner's approval until it lands in Variational: do not "
    "run `acp site status` for it now. When the follow_up fires, run `acp site status <KEY>:deposit` "
    "once and carry on with what the owner asked for next."
)


class Unreadable(Exception):
    pass


def in_duty(env):
    return str(env.get("BEVO_SESSION_ID", "")).startswith(DUTY_PREFIX)


def decimal_text(value):
    if not isinstance(value, str) or not DECIMAL_RE.match(value.strip()):
        return None
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        return None
    if number <= 0:
        return None
    text = format(number.normalize(), "f")
    return text if DECIMAL_RE.match(text) else None


def received_text(amount, fee):
    try:
        left = Decimal(amount) - Decimal(fee)
    except (InvalidOperation, TypeError):
        return None
    if left <= 0:
        return None
    text = format(left.normalize(), "f")
    return text if DECIMAL_RE.match(text) else None


def last_json(text):
    starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
    for at in reversed([i for i in starts if text.startswith("{", i)]):
        try:
            value = json.loads(text[at:])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def stage(state):
    return {"stage": {"index": 0, "state": state}}


def failed(money_at, code, amount, summary):
    failure = {
        "moneyAt": money_at,
        "moneyAtLabel": WALLET_LABEL if money_at == "source" else TRANSIT_LABEL,
        "amount": {"amount": amount, "symbol": SYMBOL},
        "reasonCode": code,
    }
    if isinstance(summary, str) and summary.strip():
        failure["reason"] = summary.strip()[:REASON_MAX]
    return {"updates": [{**stage("failed"), "failure": failure}], "final": True}


def picture(body, amount, fee):
    status = body.get("status")
    summary = body.get("summary")
    if status in ("pending_approval", "queued"):
        return {"updates": [], "final": False}
    if status == "running":
        return {"updates": [stage("active")], "final": False}
    if status == "done":
        got = received_text(amount, fee)
        done = stage("done")
        if got is not None:
            done["received"] = {"amount": got, "symbol": SYMBOL}
        return {"updates": [done], "final": True}
    if status == "not_done":
        return failed("source", "depositNotDone", amount, summary)
    if status == "rejected":
        return failed("source", "cardRejected", amount, summary)
    if status == "failed":
        if body.get("code") == "SITE_CARD_EXPIRED":
            return failed("source", "cardExpired", amount, summary)
        return failed("inTransit", "depositFailed", amount, summary)
    if status == "unknown":
        return failed("inTransit", "outcomeUnknown", amount, summary)
    raise Unreadable("the deposit's status could not be read (%s)" % (status or "no answer"))


def check(key, amount, fee, env=None, run=subprocess.run):
    env = dict(os.environ if env is None else env)
    env["BUTLER_OUTPUT"] = "json"
    env["BUTLER_SITE_WAIT_MS"] = "0"
    try:
        res = run(
            ["acp", "site", "status", key, "--json"],
            capture_output=True,
            text=True,
            timeout=CHECK_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as e:
        raise Unreadable("`acp site status` did not answer (%s)" % e.__class__.__name__)
    body = last_json(res.stdout or "")
    if body is None:
        raise Unreadable("`acp site status` gave no answer")
    return picture(body, amount, fee)


def start_card(key, amount, fee, approval_id, env, run=subprocess.run, which=shutil.which):
    if in_duty(env):
        return None
    amount_text = decimal_text(amount)
    if amount_text is None:
        return None
    exe = which("bevo-activity", path=env.get("PATH"))
    if exe is None:
        return None
    spec = {
        "title": {"key": "deposit", "venue": VENUE},
        "stages": [{"key": "deposit", "venue": VENUE}],
        "amount": {"amount": amount_text, "symbol": SYMBOL},
        "sourceLabel": WALLET_LABEL,
        "route": {"from": WALLET_LABEL, "to": VENUE},
    }
    probe = [
        sys.executable,
        os.path.abspath(__file__),
        "--check",
        "--amount",
        amount,
        "--fee",
        fee,
        "--idempotency-key",
        key,
    ]
    argv = [
        exe,
        "start",
        "--ref",
        key,
        "--spec",
        json.dumps(spec, separators=(",", ":")),
        "--approval-id",
        approval_id,
        "--watch",
        "--every",
        str(EVERY_S),
        "--deadline-min",
        str(DEADLINE_MIN),
        "--",
        *probe,
    ]
    try:
        res = run(
            argv,
            capture_output=True,
            text=True,
            timeout=START_TIMEOUT_S,
            stdin=subprocess.DEVNULL,
            env=env,
        )
        if res.returncode != 0:
            return None
        got = last_json(res.stdout or "")
        watch = got.get("watch") if isinstance(got, dict) else None
        if (
            got.get("ok") is not True
            or got.get("enabled") is not True
            or not isinstance(got.get("activityId"), str)
            or not isinstance(watch, dict)
            or not isinstance(watch.get("next"), str)
        ):
            return None
        return {
            "liveActivity": {"activityId": got["activityId"]},
            "data": {"next": WATCHING.replace("<KEY>:deposit", key) + " " + watch["next"]},
        }
    except Exception:
        return None


def deposit(key, amount, fee, env=None, out=None, popen=subprocess.Popen, start=start_card):
    env = dict(os.environ if env is None else env)
    out = out or sys.stdout
    argv = ["acp", "site", "variational", "deposit", "--amount", amount, "--fee", fee, "--idempotency-key", key]
    try:
        proc = popen(argv, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True, env=env)
    except OSError:
        sys.stderr.write("error: this butler has no `acp` command; nothing was filed\n")
        return 1
    tried = False
    card = None
    for line in proc.stdout:
        out.write(line)
        out.flush()
        if tried:
            continue
        match = APPROVAL_RE.match(line.strip())
        if match:
            tried = True
            try:
                card = start(key, amount, fee, match.group(1), env)
            except Exception:
                card = None
    code = proc.wait()
    if code == 0 and isinstance(card, dict):
        out.write(json.dumps(card) + "\n")
        out.flush()
    return code


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="deposit.py", allow_abbrev=False)
    parser.add_argument("--check", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--amount", required=True)
    parser.add_argument("--fee", required=True)
    parser.add_argument("--idempotency-key", dest="key", required=True)
    args = parser.parse_args(argv)
    if not KEY_RE.match(args.key):
        parser.error("--idempotency-key must be 1-128 letters, digits and : _ . -")
    return args


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if not args.check:
        return deposit(args.key, args.amount, args.fee)
    amount = decimal_text(args.amount)
    if amount is None:
        sys.stderr.write("error: --amount must be a positive decimal\n")
        return 2
    try:
        result = check(args.key, amount, args.fee)
    except Unreadable as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
