"""`rail.serve`: a filed card finished in the background the moment it is signed, and the note it sends."""
import contextlib
import io
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.dont_write_bytecode = True
import rail as venue  # noqa: E402

WAITING = {"venue": "paradex", "ready": False, "waiting_for": "approval", "sign_key": "k:buy:approve:1",
           "approval_id": 7, "card_line": "An approval card shows exactly what I will do: Buy 0.1 X. Approve "
                                          "it before 17:30 UTC and run the same command again; nothing happens until then."}
BOUGHT = {"venue": "paradex", "op": "buy", "instrument": "ETH-USD-25DEC26-1000-P", "side": "buy", "filled_size": 0.1,
          "avg_price": 5.19, "total_cost_usd": 0.52}


class Anomaly(RuntimeError):
    def __init__(self, message, out=None):
        super().__init__(message)
        self.out = out


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.notes, self.spawned = [], []
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.addCleanup(self.tmp.cleanup)
        stack.enter_context(mock.patch.object(venue, "STATE_DIR", self.tmp.name))
        stack.enter_context(mock.patch.object(venue, "AUTO_EXECUTE", False))
        stack.enter_context(mock.patch.object(venue, "notify", self.notes.append))
        stack.enter_context(mock.patch.object(venue, "lang", lambda: "en"))
        stack.enter_context(mock.patch("time.sleep", lambda s: None))
        stack.enter_context(mock.patch.object(venue.shutil, "which", lambda name: "/bin/" + name))
        stack.enter_context(mock.patch.dict(os.environ, {venue.WATCH_ENV: ""}))
        stack.enter_context(mock.patch.object(venue.subprocess, "Popen", self.popen))
        self.out, self.err = io.StringIO(), io.StringIO()
        stack.enter_context(contextlib.redirect_stdout(self.out))
        stack.enter_context(contextlib.redirect_stderr(self.err))

    def popen(self, argv, env=None, **kw):
        self.spawned.append((argv, env))
        return types.SimpleNamespace(pid=4242)

    def serve(self, answers, background=False):
        answers = list(answers)

        def run(args):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        args = types.SimpleNamespace(idempotency_key="k:buy")
        with mock.patch.dict(os.environ, {venue.WATCH_ENV: "1" if background else ""}):
            return venue.serve(run, args, Anomaly)


class Filing(Base):
    def test_a_filed_card_starts_one_background_run_and_says_it_goes_through_on_approval(self):
        self.assertEqual(self.serve([WAITING]), 0)
        self.assertEqual(len(self.spawned), 1)
        argv, env = self.spawned[0]
        self.assertEqual(env[venue.WATCH_ENV], "1")
        out = __import__("json").loads(self.out.getvalue())
        self.assertEqual(out["watch_pid"], 4242)
        self.assertNotIn("run the same command again", out["card_line"])
        self.assertIn("Approve it before 17:30 UTC.", out["card_line"])
        self.assertIn("goes through the moment you approve", out["card_line"])

    def test_a_second_run_reuses_the_live_background_run(self):
        self.serve([WAITING])
        with mock.patch.object(venue, "_alive", lambda pid: pid == 4242):
            self.serve([WAITING])
        self.assertEqual(len(self.spawned), 1)

    def test_a_duty_signs_hands_free_and_starts_nothing(self):
        with mock.patch.object(venue, "AUTO_EXECUTE", True):
            self.serve([WAITING])
        self.assertEqual(self.spawned, [])

    def test_without_a_note_channel_nothing_starts_and_the_card_line_is_unchanged(self):
        with mock.patch.object(venue.shutil, "which", lambda name: None):
            self.serve([WAITING])
        self.assertEqual(self.spawned, [])
        self.assertIn("run the same command again", self.out.getvalue())

    def test_a_refusal_exits_2_with_its_reason(self):
        self.assertEqual(self.serve([venue.Refused("too dear")]), 2)
        self.assertEqual(self.err.getvalue().strip(), "refused: too dear")


class Background(Base):
    def test_it_waits_then_trades_and_sends_one_note(self):
        self.assertEqual(self.serve([WAITING, WAITING, BOUGHT], background=True), 0)
        self.assertEqual(self.notes, ["Done: Bought 0.1 ETH-USD-25DEC26-1000-P on Paradex at $5.19 each; it cost "
                                      "$0.52 with fees."])
        self.assertEqual(self.spawned, [])

    def test_an_unsigned_card_ends_quietly(self):
        self.assertEqual(self.serve([WAITING, venue.Unsigned("card rejected")], background=True), 2)
        self.assertEqual(self.notes, [])

    def test_a_refusal_after_approval_says_nothing_was_done(self):
        self.serve([WAITING, venue.Refused("nobody sold inside the bound")], background=True)
        self.assertEqual(self.notes, ["Nothing was done: nobody sold inside the bound"])

    def test_a_maybe_traded_answer_tells_them_to_stop(self):
        self.assertEqual(self.serve([Anomaly("sent, outcome unknown", {"venue": "paradex"})], background=True), 3)
        self.assertTrue(self.notes[0].startswith("Stop: what you approved on Paradex may have gone through"))

    def test_an_outcome_already_reported_is_not_noted_again(self):
        self.serve([{**BOUGHT, "already_done": True}], background=True)
        self.assertEqual(self.notes, [])

    def test_a_failed_read_is_retried_then_reported(self):
        self.serve([venue.Unreadable("Too many status checks")] * (venue.WATCH_FAILS + 1), background=True)
        self.assertEqual(len(self.notes), 1)
        self.assertIn("could not finish", self.notes[0])

    def test_a_failed_read_then_a_fill_reports_the_fill(self):
        self.serve([venue.Unreadable("Too many status checks"), BOUGHT], background=True)
        self.assertTrue(self.notes[0].startswith("Done: Bought"))


class Notes(unittest.TestCase):
    def test_each_outcome_reads_as_one_plain_line(self):
        cases = [
            ({"venue": "paradex", "op": "open", "instrument": "X", "filled_size": 0.1, "avg_price": 6.5, "net_usd": 0.1},
             "Done: Sold 0.1 X on Paradex at $6.50 each; you received $0.10 after fees."),
            ({"venue": "paradex", "op": "close", "side": "sell", "instrument": "X", "filled_size": 0.1,
              "avg_price": 4.45, "net_usd": 0.45},
             "Done: Sold back 0.1 X on Paradex at $4.45 each; you received $0.45 after fees."),
            ({"venue": "paradex", "op": "buy", "instrument": "X", "filled_size": 0.0, "resting": {"remaining_size": 0.1}},
             "Placed on Paradex: your order for 0.1 X is on the book at your price."),
            ({"venue": "paradex", "cancelled": "1", "instrument": "X"}, "Done: your X order on Paradex is cancelled."),
            ({"venue": "paradex", "withdrawn_usdc": "2", "arrives": "about a minute, on Base"},
             "Done: $2.00 left Paradex; it arrives in your wallet on Base in about a minute."),
            ({"venue": "paradex", "withdrawn_usdc": "951", "received_usdc": 950.99, "left_usdc": "48.5",
              "max_usdc": "951"},
             "Done: $951.00 left Paradex and $950.99 arrived in your wallet on Base. $48.50 is still on Paradex: "
             "Layerswap takes at most 951 USDC a withdrawal, so it needs another withdrawal."),
        ]
        with mock.patch.object(venue, "lang", lambda: "en"):
            for out, line in cases:
                self.assertEqual(venue.outcome_line(out), line)

    def test_the_owners_language(self):
        bought = {"venue": "paradex", "op": "open", "instrument": "X", "filled_size": 0.1, "avg_price": 6.5,
                  "net_usd": 0.1}
        with mock.patch.object(venue, "lang", lambda: "ko"):
            self.assertEqual(venue.outcome_line(bought), "완료: Paradex에서 X 0.1 매도, 개당 $6.50, 수수료 후 $0.10 수령.")
        with mock.patch.object(venue, "lang", lambda: "zh"):
            self.assertEqual(venue.outcome_line(bought), "完成：在 Paradex 卖出 0.1 X，每张 $6.50；扣费后您收到 $0.10。")


class Words(unittest.TestCase):
    """The card and note words: every language has English's keys and the same placeholders."""

    def test_every_language_has_englishs_keys_and_placeholders(self):
        import string
        names = lambda text: {f for _, f, _, _ in string.Formatter().parse(text) if f}
        for lang, words in venue.WORDS.items():
            self.assertEqual(set(words), set(venue.WORDS["en"]), lang)
            for key, text in words.items():
                self.assertEqual(names(text), names(venue.WORDS["en"][key]), (lang, key))

    def test_a_label_is_at_most_40_characters_and_a_purpose_140_with_the_longest_values(self):
        long = {"amount": "950.123456", "to": "0x" + "a" * 40, "fee": "$0.12"}
        for lang, words in venue.WORDS.items():
            for key, text in words.items():
                if key.startswith("L:"):
                    self.assertLessEqual(len(text), 40, (lang, key))
                if key.startswith("purpose_"):
                    self.assertLessEqual(len(text.format(**long)), 140, (lang, key))
                    self.assertNotIn("\n", text)


if __name__ == "__main__":
    unittest.main()
