"""`scripts/ledger.py` against a simulated chain, no network."""
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
import aavekit  # noqa: E402
import ledger  # noqa: E402

USER = "0x" + "11" * 20
HEAD = ledger.FLOOR + 60_000_000
B = ledger.FLOOR
RAY = ledger.RAY


def income(block):
    """Rises every fourth block only, as Base's sub-second blocks share a timestamp, and not evenly."""
    t = (block - ledger.FLOOR) // 4
    return RAY + t * 10**18 + t * t // 10**3 * 10**12


class Sim(ledger.Chain):
    """Changes as {block: USDC base units in (+) or out (-)}, or "all" for everything out."""

    def __init__(self, changes, head=HEAD, reads=10**6, txs=None):
        super().__init__(USER, time.monotonic() + 60)
        self.at, self.reads, self.left, self.txs = head, 0, reads, txs or {}
        self.states, scaled = [(0, 0, 0)], 0
        for block, usdc in sorted(changes.items()):
            scaled = 0 if usdc == "all" else scaled + usdc * RAY // income(block)
            self.states.append((block, scaled, income(block)))

    def head(self):
        return self.at

    def snap(self, block):
        if not self.left:
            raise ledger.Unavailable("no time left")
        self.left -= 1
        self.reads += 1
        _, scaled, index = [s for s in self.states if s[0] <= block][-1]
        return income(block), scaled, index

    def block_of(self, tx):
        return self.txs[tx]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        env = mock.patch.dict(os.environ, {"BEVO_SKILL_DATA_DIR": self.dir.name})
        env.start()
        self.addCleanup(env.stop)
        self.hashes = mock.patch.object(aavekit, "hashes", return_value=[])
        self.listed = self.hashes.start()
        self.addCleanup(self.hashes.stop)

    def put_in(self, chain, want, off=3):
        got = ledger.position(USER, chain=chain)
        self.assertIsNotNone(got["put_in"], got)
        self.assertAlmostEqual(got["put_in"], want, delta=off)
        return got


class Position(Base):
    def test_in_and_out_since_the_first_supply(self):
        got = self.put_in(Sim({B + 1_000_003: 500_000_000, B + 20_000_001: -100_000_000, B + 40_000_002: 7_000_000}), 407_000_000)
        self.assertGreater(got["balance"], 407_000_000)

    def test_interest_of_a_position_closed_before_is_not_counted(self):
        self.put_in(Sim({B + 1_000_000: 100_000_000, B + 30_000_000: "all", B + 50_000_000: 5_000_000}), 5_000_000)

    def test_more_out_than_in_is_all_interest(self):
        sim = Sim({B + 100: 100_000_000, HEAD - 50: -100_500_000})
        self.assertEqual(self.put_in(sim, 0)["put_in"], 0)

    def test_nothing_lent_takes_one_read(self):
        sim = Sim({B + 10: 5_000_000, B + 900_000: "all"})
        self.assertEqual(ledger.position(USER, chain=sim), {"balance": 0, "put_in": 0, "used": True, "detail": None})
        self.assertEqual((sim.reads, self.listed.call_count), (1, 0))

    def test_a_wallet_that_never_lent(self):
        self.assertFalse(ledger.position(USER, chain=Sim({}))["used"])

    def test_changes_sharing_one_index_are_one_step(self):
        self.put_in(Sim({B + 4_000_001: 10_000_000, B + 4_000_002: 3_000_000}), 13_000_000)

    def test_a_change_at_the_head_and_at_the_first_block(self):
        self.put_in(Sim({B + 4: 10_000_000, HEAD: 2_000_000}), 12_000_000)

    def test_listed_hashes_shorten_the_search(self):
        changes = {B + 33_333_333: 10_000_000, B + 44_444_444: 5_000_000}
        slow, quick = Sim(changes), Sim(changes, txs={"a": B + 44_444_444, "b": B + 33_333_333})
        self.put_in(slow, 15_000_000)
        self.listed.return_value = ["a", "b"]
        os.remove(ledger._path(USER))
        self.put_in(quick, 15_000_000)
        self.assertLess(quick.reads, slow.reads)
        self.assertLessEqual(quick.reads, 7)

    def test_an_unlisted_transfer_between_listed_ones_is_found(self):
        self.listed.return_value = ["a", "b"]
        sim = Sim({B + 10_000_000: 10_000_000, B + 20_000_000: 4_000_000, B + 30_000_000: -1_000_000},
                  txs={"a": B + 30_000_000, "b": B + 10_000_000})
        self.put_in(sim, 13_000_000)

    def test_aavekit_down_only_slows_it(self):
        self.listed.side_effect = aavekit.Unavailable("down")
        self.put_in(Sim({B + 33_333_333: 10_000_000}), 10_000_000)

    def test_an_unreadable_balance_is_unavailable(self):
        with self.assertRaises(ledger.Unavailable):
            ledger.position(USER, chain=Sim({}, reads=0))


class Cache(Base):
    CHANGES = {B + n * 3_000_001: 1_000_000 * n for n in range(1, 16)}

    def test_an_unchanged_wallet_takes_one_read(self):
        self.put_in(Sim(self.CHANGES), 120_000_000, off=20)
        again = Sim(self.CHANGES)
        self.put_in(again, 120_000_000, off=20)
        self.assertEqual(again.reads, 1)

    def test_a_long_history_is_finished_over_several_runs(self):
        for run in range(60):
            got = ledger.position(USER, chain=Sim(self.CHANGES, reads=40))
            if got["put_in"] is not None:
                break
            self.assertIn("not read to its start", got["detail"])
        self.assertGreater(run, 0)
        self.assertAlmostEqual(got["put_in"], 120_000_000, delta=20)

    def test_a_search_longer_than_one_run_goes_on_where_it_stopped(self):
        for run in range(40):
            got = ledger.position(USER, chain=Sim({B + 33_333_333: 10_000_000}, reads=6))
            if got["put_in"] is not None:
                break
        self.assertGreater(run, 0)
        self.assertAlmostEqual(got["put_in"], 10_000_000, delta=3)
        self.assertIsNone(ledger._load(USER)[1])

    def test_a_new_change_is_added_to_what_was_read(self):
        self.put_in(Sim({B + 5_000_000: 10_000_000}, head=B + 6_000_000), 10_000_000)
        self.put_in(Sim({B + 5_000_000: 10_000_000, B + 7_000_000: 1_000_000}), 11_000_000)
        self.assertEqual(len(ledger._load(USER)[0]), 2)

    def test_a_closed_position_leaves_the_cache(self):
        self.put_in(Sim({B + 5_000_000: 10_000_000}, head=B + 6_000_000), 10_000_000)
        self.put_in(Sim({B + 5_000_000: 10_000_000, B + 7_000_000: "all", B + 8_000_000: 3_000_000}), 3_000_000)
        self.assertEqual(len(ledger._load(USER)[0]), 1)

    def test_a_broken_cache_is_read_again(self):
        path = pathlib.Path(ledger._path(USER))
        path.parent.mkdir()
        for text in ["", "{}", '{"steps": [["1", "2"]]}']:
            path.write_text(text)
            self.put_in(Sim({B + 5_000_000: 10_000_000}), 10_000_000)

    def test_works_without_a_data_folder(self):
        with mock.patch.dict(os.environ):
            del os.environ["BEVO_SKILL_DATA_DIR"]
            self.put_in(Sim({B + 5_000_000: 10_000_000}), 10_000_000)
        self.assertEqual(os.listdir(self.dir.name), [])

    def test_files_of_wallets_long_unread_go(self):
        self.put_in(Sim({B + 5_000_000: 10_000_000}), 10_000_000)
        stale = pathlib.Path(ledger._path("0x" + "22" * 20))
        stale.write_text("{}")
        os.utime(stale, (1, 1))
        self.put_in(Sim({B + 5_000_000: 10_000_000, B + 6_000_000: 1_000_000}), 11_000_000)
        self.assertEqual(os.listdir(stale.parent), [USER + ".json"])


class Rpc(unittest.TestCase):
    """The default chain: what is sent, and how an answer is read."""

    def answer(self, *results):
        sent = []

        def urlopen(req, timeout=None):
            sent.append(json.loads(req.data))
            got = results[min(len(sent), len(results)) - 1]
            if isinstance(got, Exception):
                raise got
            res = mock.MagicMock()
            res.__enter__.return_value.read.return_value = json.dumps({"result": got}).encode()
            return res
        return sent, mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep")

    @staticmethod
    def aggregate(block, values):
        head, tail = [], []
        for v in values:
            head.append(32 * (3 + len(tail)))
            tail += [0] if v is None else [32, v]
        return "0x" + "".join("%064x" % w for w in [block, 64, 3, *head, *tail])

    def test_reads_the_three_values_at_the_block(self):
        sent, net, nap = self.answer(self.aggregate(99, [5, 6, 7]))
        with net, nap:
            self.assertEqual(ledger.Chain(USER, time.monotonic() + 9).snap(99), (5, 6, 7))
        call, block = sent[0]["params"]
        self.assertEqual((sent[0]["method"], call["to"], block), ("eth_call", ledger.MULTICALL, "0x63"))
        for part in (ledger.POOL, ledger.AUSDC, ledger.USDC, USER[2:], "d15e0053", "1da24f3e", "e0753986"):
            self.assertIn(part, call["data"])

    def test_before_the_market_nothing_is_lent(self):
        _, net, nap = self.answer(self.aggregate(99, [None, None, None]))
        with net, nap:
            self.assertEqual(ledger.Chain(USER, time.monotonic() + 9).snap(99), (0, 0, 0))

    def test_an_answer_for_another_block_is_refused(self):
        _, net, nap = self.answer(self.aggregate(98, [5, 6, 7]))
        with net, nap, self.assertRaises(ledger.Unavailable):
            ledger.Chain(USER, time.monotonic() + 9).snap(99)

    def test_a_failing_rpc_is_passed_over(self):
        sent, net, nap = self.answer(OSError("429"), None, "0x64")
        with net, nap:
            self.assertEqual(ledger.Chain(USER, time.monotonic() + 9).head(), 100 - ledger.LAG)
        self.assertEqual(len(sent), 3)

    def test_the_rate_is_what_lenders_earn(self):
        words = [1, 0, 5 * 10**25, 0, 7 * 10**25]
        _, net, nap = self.answer("0x" + "".join("%064x" % w for w in words))
        with net, nap:
            self.assertEqual(ledger.rate(), 5.13)
        _, net, nap = self.answer(OSError("down"))
        with net, nap:
            self.assertIsNone(ledger.rate())

    def test_gives_up_when_all_fail_or_time_is_out(self):
        for left in (9, -1):
            _, net, nap = self.answer(OSError("down"))
            with net, nap, self.assertRaises(ledger.Unavailable):
                ledger.Chain(USER, time.monotonic() + left).head()


if __name__ == "__main__":
    unittest.main()
