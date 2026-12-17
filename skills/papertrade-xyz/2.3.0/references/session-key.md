# The session key

Papertrade only takes opens and closes signed by a **session key**, never by the wallet itself.
The wallet signs once to register it; after that the key trades for 30 days with no further
signature from the wallet. It **cannot withdraw**: a withdrawal always needs the wallet's own
signature, through an approval card.

## Where it lives

Inside Butler's private vault, under the venue credential `papertrade.<wallet>`: one key per wallet,
the owner's main wallet and each duty's own wallet apart. The vault makes the key and signs with it;
the key never leaves the vault. The helper asks it through `vault.mjs` for a new key (`keygen`), for
a signature over Papertrade's typed data (`sign`), and to drop a key a stopped setup left (`dropkey`),
and sees only the key's address and signatures. It checks every signature recovers to that address
before anything is sent. No command prints the key and nothing writes it to a file.

A key 2.1 kept in the credential's value (`session.key`) is moved into the vault's own keys by the
vault itself, under the same address, the first time it is read. The session's `address` stays, so a
key the wallet already registered keeps working with no new card. A key 1.x kept in
`~/.papertrade/session-key.json` is no longer read: a wallet that never ran 2.x registers a new key
with one `setup` card. Duties filed under 1.x run their own copy of the old helper.

## What `sessionKey.action` means

| `action` | State | Do |
| --- | --- | --- |
| `ready` | registered, more than a day left (`expiresIn`) | nothing |
| `renew` | registered, under a day left; still works | `setup` now: it registers the **same** key again. Ask the owner to approve it even mid-conversation about something else |
| `setup` | no key yet, or not registered, or expired | `setup`; nothing can open **or close** until the wallet approves |
| `fund-first` | the account never had a deposit; Papertrade takes no key before one (`noDeposit`) | no card: fund it, then `setup` once `account` shows the deposit |

In a duty, the helper's `ready` registers the duty wallet's key by itself, signed by that wallet,
and registers it again when it is due to renew. A duty on the owner's main wallet cannot sign by
itself: there `ready` answers `setup_card` and the duty stops, so register from a chat first.

Registering the same key again resets its 30 days, with the expiry moving forward and the key never
interrupted. **There is never a reason to make a second key:**
- each registered key counts against a limit (`sessionKeyLimit`);
- an old key cannot be cancelled from here, so it stays able to trade until it expires;
- `setup` reuses the key the vault holds; it makes one only when there is none, and then drops any
  other key a stopped setup left in the vault.

## Why renewal is a day early

Renewal is an approval card, and the owner may not be there to tap it. Papertrade's own app renews
an hour before, because its owner is at the screen. Butler asks a day ahead so a close is never the
first thing to find the key expired.

## Registering

1. `setup` makes the key if the vault holds none, then prints the card: Papertrade's own
   `RegisterSessionKey` typed data, and a reading that says it lets Butler open and close Papertrade
   positions, that it cannot withdraw, the key's address, and its end date.
2. The `card` line files it; `check` finds the signature once approved.
3. `confirm` checks the signature is the wallet's, sends the registration, and waits up to 40
   seconds for Papertrade to show it: `registered: true`.

The prepared registration is good for one hour. Past that, run `setup` again with a new key.
