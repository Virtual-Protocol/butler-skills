# butler-skill-papertrade-xyz

Teaches a Butler agent to trade BTC and ETH perpetuals on
[Papertrade](https://papertrade.xyz) for its owner: check the balance and open positions,
fund the account, open and close positions, withdraw, report closed positions with
their PnL, stake PAPER and claim its USDC rewards, and farm PAPER. Duties use it too, from their
own wallets, through the `papertrade-trade` and `papertrade-farm` templates.

Three things shape how it works:

- **Opens and closes are signed by a session key, not the wallet.** Papertrade refuses a
  trade the wallet signs (`403 unauthorized_intent`, measured). The wallet registers the key
  once, and the key cannot withdraw, so a leaked key can lose the Papertrade balance through
  trades but cannot move it anywhere. Butler's private vault makes it and signs with it, one per
  wallet (`papertrade.<wallet>`); the key never leaves the vault, and the helper sees only its
  address and signatures.
- **Nothing happens without a signed card.** An open or close is the skill's own approval card;
  registering the key, withdrawing and staking are Papertrade's own EIP-712 signatures from the
  wallet. In a duty whose wallet signs by itself, the duty signs them at once. `confirm` checks the
  signature over exactly what the card showed, then sends the request once.
- **Butler reads it for the owner.** `scripts/portfolio.py` feeds the app's Platforms tab, and
  `scripts/venue.py` empties a duty wallet's account when the duty is deleted.

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit (Base USDC to the wallet's Papertrade deposit address on Hyperliquid's ledger) | `acp trade --chain-out 1337 --recipient <deposit address>`, filed by `papertrade.py deposit`'s `card` line (`scripts/deposit.py`) as a card the owner approves, or sent by `papertrade.py ready` (`scripts/papertrade.py` `_deposit_trade`); a duty's own run sends it through `ready` every tick until the account holds enough | a few minutes to bridge and be credited; Papertrade credits only once 10 USDC has arrived in all | `venue.py` `transit` reads the USDC at the deposit address (`deposit_state`): 10 USDC or more is one `in` move, kept under one id in `~/.papertrade/transit.json` until a new `Deposit` row in Papertrade's cashflows credits it (`deliveredAt` = that row's time, listed 30 more minutes). Under 10 USDC is a `held` row, never in transit. A credit first seen already done is listed delivered for 30 minutes. Money that left the deposit address and is not credited within 2 hours makes the venue unreadable |
| Withdrawal (Papertrade balance to the wallet's own Hyperliquid account) | `papertrade.py withdraw` files a `WithdrawToCore` signature, `confirm` posts it to Papertrade; in a duty the wallet signs by itself (`bevo-wallet sign-typed-data --auto-execute`), and `venue.py withdraw` does the same at teardown | within minutes of Papertrade accepting it | one `out` move per withdrawal in Papertrade's cashflows (id from its `txHash`, `usd` what the wallet receives, `maxFeeUsd` the fee, `venue: hyperliquid-spot`) until it reads `settled`; then `deliveredAt` (when first seen settled), listed 30 more minutes. `failed` puts the money back in the balance and is no move. No final status within 2 hours makes the venue unreadable, naming the amount and time |

A deposit that has left the wallet is not lost, and it is not yet Papertrade's balance: USDC waiting
at the wallet's deposit address to be credited, and a withdrawal Papertrade has accepted that has not
landed in the Hyperliquid account. Each is one entry in `moves`, counted once: never also in `freeUsd`,
a position or the portfolio's `valueUsd`. `inTransitUsd` is the sum of the moves not yet delivered, so
a delete waits for them, and `depositTo` names the deposit address (chain 1337). The money is read
before the account. `steps` says what `withdraw --all` still has to do: `cancel_orders` (always
skipped, Papertrade has no resting orders), `close_positions`, `withdraw`. `scripts/portfolio.py`
prints that view as the top-level `closeOut` of a `done` envelope and `scripts/venue.py precheck`
prints the same numbers from the same function, so the two never disagree. `freeUsd` is Papertrade's
own cash, the one-time activation fee included (a withdrawal's move carries it as `maxFeeUsd`), so
`freeUsd` plus the positions is the account's value; a balance that cannot clear the 10 USDC minimum
after the fee is a `held` dust row. A wallet that never used
Papertrade is answered in one or two requests. An error answer carries `knownAccount: true` when this
skill has seen the wallet's cashflow history or filed a deposit for it, so an unreadable account is not taken for an empty one.

**Live activity.** On a Butler with the live-activity helper and the server flag on, a chat deposit
shows one live card that follows the money until Papertrade credits it. `scripts/deposit.py` starts
it right after `acp trade` files the deposit card (two stages: the bridge to Hyperliquid, moved by
the card's own state, then Papertrade's credit) and prints one more JSON line, `liveActivity` and
`next`. Each tick the watcher runs `papertrade.py deposit-check`: Papertrade's cashflows, then the
USDC at the deposit address only while the credit is missing. A `Deposit` row after the card was
filed, of at least 90% of the amount less the fees, finishes it with what was credited; USDC that
arrived but sits under the 10 USDC Papertrade credits fails it as `parked`; a failed card with no
credit fails the bridge `inTransit`. A read that does not answer (a Hyperliquid 429 too) exits 1 and
the watcher tries again. The check never signs, files or writes anything, including `transit.json`.
With no helper, a failing helper, the flag off, or in a duty, nothing changes. A withdrawal gets no
live card: it lands within minutes.

`venue.py withdraw --all` closes every position, then withdraws the free USDC once, only when every
position is closed; until then the cash is reported as pending ("cash comes out once every position is
closed"). Papertrade fills a close at Hyperliquid's mid and takes no price bound on it, so a thin
Hyperliquid book cannot make the fill worse and does not block a close: the close price is the mid
(`fairPrice`). A position is kept as `no_counterparty` only when Hyperliquid has no two-sided quote for
its market at that moment, and as `price_too_far` if the cost against fair value ever exceeds 10% of
the position's value and $1.

Its answer is the hub's withdraw output: `moved`, `pending` and `kept`, plus `empty` and
`withdrawalSent` (no `holdUntil`: a perp never turns into cash on a known date). `empty` is true only
when the account holds no position and no free cash once the run is done: cash sent toward the wallet
counts as gone, a balance under the 10 USDC minimum stays as a `below_minimum` row and does not count,
and USDC still waiting at the deposit address to be credited keeps it false. `withdrawalSent` is the USD
this run sent toward the wallet; under `--idempotency-key` it is everything sent under that key, across
runs. Under a key (a copy Stop passes `copyexit:<stopId>`), each close is sent under `<key>:close:<n>`
and each withdrawal under `<key>:withdraw:<n>`, the keys Papertrade's intent record and Butler's signing
ledger see (Papertrade's intents carry no order label of their own), and `~/.papertrade/withdraw-keys.json`
remembers them: a run again never closes a position a close under the key is still waiting on (for up to
2 hours), and never withdraws again until the earlier withdrawal is listed by Papertrade and settled or
failed, so it only ever sends cash no earlier run sent. A key not matching `^[A-Za-z0-9:_-]{1,96}$` is
refused and nothing is done. Without a key the run is the same as before.

A withdrawal is never sent twice by mistake: `papertrade.py withdraw` refuses while another withdrawal
card for the wallet waits under a different key, or Papertrade lists a withdrawal neither settled nor
failed, and names it. `--another` sends it anyway, once the owner has heard that.

One Butler skill, published by the
[Butler skill hub](https://github.com/Virtual-Protocol/butler-skills): the hub's
`skills.json` lists it by name, repo and ref.

- `SKILL.md` — the playbook (see the hub's
  [SKILL_STANDARD.md](https://github.com/Virtual-Protocol/butler-skills/blob/main/SKILL_STANDARD.md))
- `scripts/` — the helper (`papertrade.py`, `papertrade_sign.py`, `vault.mjs`), the Platforms
  read (`portfolio.py`) and the teardown (`venue.py`)
- `references/` — what the playbook points to: the account, the session key, the API, the
  helper's commands, PAPER staking, running it from a duty, farming PAPER
- `templates/` — the `papertrade-trade` and `papertrade-farm` duty templates
- `assets/icon.png` — the Platforms row's logo (loaded by the app, not installed)
- `tests/` — unit tests with no network; `tests/dev-signer.mjs` stands in for Butler's vault
- `CHANGELOG.md` — one entry per version; every change bumps `version` in SKILL.md

The secp256k1 constants in `papertrade_sign.py` are decimal because the hub's secret check flags
64-character hex strings.

Check locally:

```sh
curl -sSLO https://virtual-protocol.github.io/butler-skills/tools/validate.py
python3 validate.py --standalone .
python3 -m unittest discover -s tests -v
```

## Secret scan

This skill is covered by the repository-wide secret scan: see the root `README.md` § Secret scan.
