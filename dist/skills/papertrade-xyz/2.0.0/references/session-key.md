# The session key

Papertrade only takes opens and closes signed by a **session key**, never by the wallet itself.
The wallet signs once to register it; after that the key trades for 30 days with no further
signature from the wallet. It **cannot withdraw**: a withdrawal always needs the wallet's own
signature, through an approval card.

## Where it lives

In Butler's private vault, as the venue credential `papertrade.<wallet>`: one key per wallet, the
owner's main wallet and each duty's own wallet apart. `vault.mjs` beside the helper is the only
thing that reads or writes it, and the helper signs inside its own process. No command prints it,
and nothing ever writes it to a file. Never try to read it, by any path.

A key 1.x kept in `~/.papertrade/session-key.json` is moved into the vault the first time a chat
reads the account, so a key already registered keeps working with no new card. The old file is
left where it was: a duty filed under 1.x runs its own copy of the old helper, which signs from it.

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
- `setup` reuses the key the vault holds; it makes one only when there is none.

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
