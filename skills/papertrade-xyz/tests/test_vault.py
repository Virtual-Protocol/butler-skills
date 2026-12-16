"""`scripts/vault.mjs`, run by the helper for real, against `tests/dev-signer.mjs`'s vault."""
import json
import os
import pathlib
import shutil
import tempfile
import time
import unittest

import fakes
from fakes import OWNER, pt, s

DEV_SIGNER = str(pathlib.Path(__file__).resolve().parent / "dev-signer.mjs")
REAL_VAULT = pt._vault


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Vault(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = {k: os.environ.get(k) for k in ("PAPERTRADE_SIGNER", "DEV_SIGNER_VAULT", "DEV_VAULT_PENDING",
                                                     "BEVO_SIGNER")}
        os.environ["PAPERTRADE_SIGNER"] = DEV_SIGNER
        os.environ["DEV_SIGNER_VAULT"] = os.path.join(self.tmp.name, "vault.json")
        os.environ.pop("DEV_VAULT_PENDING", None)
        self.env = fakes.Env()
        pt._vault = REAL_VAULT

    def tearDown(self):
        self.env.close()
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _items(self):
        with open(os.environ["DEV_SIGNER_VAULT"]) as f:
            return json.load(f)

    def test_a_new_key_is_made_in_the_vault_and_never_leaves_it(self):
        made = pt._new_session(OWNER)
        items = self._items()
        self.assertEqual(list(items), [f"papertrade.{OWNER}"])
        item = items[f"papertrade.{OWNER}"]
        self.assertEqual(item["kind"], "venue_credentials")
        self.assertNotIn(OWNER[2:], item["label"])
        value = json.loads(item["value"])
        self.assertEqual(value["session"]["address"], made["address"])
        self.assertNotIn("key", value["session"])
        self.assertEqual(list(value["keys"]), [made["address"]])
        pt._SESSIONS.clear()
        self.assertEqual(pt._session(OWNER)["address"], made["address"])
        self.assertEqual(pt._new_session(OWNER)["address"], made["address"])
        self.assertEqual(list(json.loads(self._items()[f"papertrade.{OWNER}"]["value"])["keys"]), [made["address"]])

    def test_the_vault_signs_papertrades_typed_data(self):
        made = pt._new_session(OWNER)
        cfg = {"exchange": fakes.EXCHANGE}
        message = {"user": OWNER, "positionIds": [3, 4], "nonce": 7, "deadline": int(time.time()) + 60}
        typed = {"domain": pt._intent_domain(cfg, "Close"), "types": pt._types("Close", pt.TYPES["Close"]),
                 "primaryType": "Close", "message": pt.wire("Close", message)}
        digest = pt.intent_digest(cfg, "Close", message)
        v, r, s_ = pt._session_sign(OWNER, made["address"], typed, digest)
        self.assertEqual(s.recover(digest, "0x%064x%064x%02x" % (r, s_, v)), made["address"])

    def test_storing_a_key_is_refused(self):
        with self.assertRaises(pt.Refused):
            pt._vault("set", OWNER, send=json.dumps({"key": "d0" * 32}))
        self.assertFalse(os.path.exists(os.environ["DEV_SIGNER_VAULT"]))

    def test_a_key_kept_in_the_value_by_2_1_is_lifted_under_the_same_address(self):
        key = "ab" * 32
        address = s.address_of(key)
        old = {"session": {"key": key, "address": address, "createdAt": 1}}
        with open(os.environ["DEV_SIGNER_VAULT"], "w") as f:
            json.dump({f"papertrade.{OWNER}": {"label": "Papertrade session key (trading wallet)",
                                               "kind": "venue_credentials", "value": json.dumps(old)}}, f)
        self.assertEqual(pt._session(OWNER)["address"], address)
        self.assertEqual(pt._new_session(OWNER)["address"], address)
        value = json.loads(self._items()[f"papertrade.{OWNER}"]["value"])
        self.assertNotIn("key", value["session"])
        self.assertEqual(list(value["keys"]), [address])

    def test_a_vault_waiting_for_the_phone_is_said(self):
        os.environ["DEV_VAULT_PENDING"] = "1"
        with self.assertRaises(pt.Refused) as e:
            pt._session(OWNER)
        self.assertIn("restored", str(e.exception))

    def test_no_signer_is_a_refusal(self):
        os.environ.pop("PAPERTRADE_SIGNER")
        os.environ.pop("BEVO_SIGNER", None)
        with self.assertRaises(pt.Refused) as e:
            pt._session(OWNER)
        self.assertIn("no vault", str(e.exception))


if __name__ == "__main__":
    unittest.main()
