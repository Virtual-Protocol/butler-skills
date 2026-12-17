# aster-dex

The `aster-dex` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills): leveraged
longs and shorts on [Aster DEX](https://www.asterdex.com) perpetual futures, with funding, stops,
closing and withdrawing. **Futures only: Aster spot is not supported.** This README is for the
people maintaining the repo. A butler receives `SKILL.md`, `references/**/*.md`, `scripts/**/*.py`
and `scripts/**/*.mjs`.

- **Version:** 0.2.0 (`SKILL.md`). What changed: `CHANGELOG.md`.
- **Registry name:** `aster-dex`.

## Where things live

This skill talks to Aster's V3 API itself (`fapi.asterdex.com`, `chainapi.asterdex.com`).
**Butler's server holds no Aster code.** The rails it uses are generic:

| Rail | Used for |
| --- | --- |
| `bevo-wallet sign-typed-data` | the owner's approval card for every order, stop and cancel (`VenueAction`), the trading key's approval and a withdrawal's two signatures (Aster's own messages); in a duty, `--auto-execute` |
| `bevo-wallet send-transaction` | the deposit: USDT on BNB Chain to Aster's vault |
| `bevo-wallet signer`, `list` | which wallet signs here; a duty wallet's Base USDC |
| `bevo-read request`, `me` | a card's outcome; the owner's language for card titles |
| `acp trade` | USDC on Base to the wallet's own USDT on BNB Chain (a duty's `ready`, or on the owner's yes in chat) |
| The Butler's vault (`BEVO_SIGNER`'s `getSecret` / `updateSecret`) | Butler's Aster trading key, one venue credential per wallet, `aster.<wallet>` |

It needs bevo-server to accept a skill's typed data with a zero `verifyingContract` and string
fields up to 1024 characters (generic, not Aster-specific): Aster checks its signatures on its own
servers and signs each request as one `msg` string.

## The account is the wallet's own

Aster's account is the wallet's address. The wallet approves one trading key ("agent") for Butler,
futures only, no withdrawal, for a year; every order is signed by that key. The wallet signs only
the key's approval and a withdrawal's two signatures. Aster accepts the key's approval and the
withdrawal request only within about a minute of their nonce, so the helper files those cards
itself and waits up to 100 seconds. What the probe found is in `dev/PROBE.md`.

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit (USDT on BNB Chain to Aster's vault) | `aster.py ready`, in chat (a card) and in a duty's or a copy's own run (hands-free) | about a minute | Aster's deposit and withdrawal list credits it (`SUCCESS`) |
| Withdrawal (USDT to the wallet on BNB Chain) | `aster.py withdraw` in chat, `venue.py withdraw` in a close-out | under a minute | the same list marks the withdrawal's id `SUCCESS`, with its transaction |

`ready` keeps what it sent in `ready.json` and a withdrawal is kept in `withdrawn.json`, both in the
skill's home, which a chat and a close-out share; a duty's own run has a home of its own, so what it
sent counts from Aster's list alone. `precheck` counts both in `inTransitUsd`, and a delete
waits. A deposit is not waited for past 30 minutes; a withdrawal still unpaid after an hour makes the
account unreadable, never empty.

## Testing

```sh
python3 -m unittest discover -s tests -v     # offline, faked Aster and Butler
python3 tests/agent_eval/run.py              # a real virtuals-agent container against fake Aster (Docker)
```

To run the helper by hand against a local bevo-server, point Butler's commands at it (the
virtuals-agent forwarders, `BEVO_API_URL`) and the vault at `tests/dev-signer.mjs`
(`ASTER_DEX_SIGNER`, `DEV_SIGNER_VAULT`).
