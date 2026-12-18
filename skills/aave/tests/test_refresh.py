"""`scripts/refresh.py`: the card lookup and the sync stubbed, no clock."""
import json
import pathlib
import sys
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import refresh  # noqa: E402

ADDRESS = "0x" + "11" * 20
KEY = "aave-11111111-202612180900:supply"


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def bevo(statuses):
    """`bevo-read request` answering `statuses` in turn (an Exception is a failed read), and a recorded sync."""
    answers, calls = iter(statuses), []

    def run(argv, **kw):
        calls.append(argv)
        if argv[0] == "bevo-platforms":
            return mock.MagicMock(returncode=0)
        got = next(answers)
        if isinstance(got, Exception):
            raise got
        return mock.MagicMock(returncode=0, stdout=json.dumps({"approvalStatus": got}))
    return run, calls


class Refresh(unittest.TestCase):
    def go(self, statuses):
        run, calls = bevo(statuses)
        clock = Clock()
        with mock.patch("subprocess.run", run):
            self.assertEqual(refresh.main([ADDRESS, KEY], clock=clock, sleep=clock.sleep), 0)
        return [c for c in calls if c[0] == "bevo-platforms"], [c for c in calls if c[0] == "bevo-read"]

    def test_syncs_this_wallet_once_the_card_is_confirmed(self):
        syncs, reads = self.go(["pending", OSError("down"), "signed", "confirmed"])
        self.assertEqual(syncs, [["bevo-platforms", "sync", "--venue", "aave", "--wallet", ADDRESS]])
        self.assertEqual(reads[0], ["bevo-read", "request", KEY, "--route", "execute", "--json"])

    def test_a_card_that_did_not_go_through_syncs_nothing(self):
        for ended in sorted(refresh.ENDED):
            self.assertEqual(self.go(["pending", ended])[0], [], ended)

    def test_gives_up_after_the_limit(self):
        syncs, reads = self.go(["pending"] * 1000)
        self.assertEqual(syncs, [])
        self.assertLess(len(reads), 200)

    def test_bad_arguments(self):
        self.assertEqual(refresh.main([ADDRESS]), 2)


if __name__ == "__main__":
    unittest.main()
