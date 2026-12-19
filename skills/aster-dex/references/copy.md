# Copy trading on Aster

A published duty that trades through this skill can be copied. Nothing here is for a chat: the
platform runs these commands, never the owner's Butler on request. The contract is butler-skills
`SKILL_STANDARD.md` § Optional: `copy`.

## What each side runs

| Who | Command | What it does |
| --- | --- | --- |
| A leader's duty | `aster.py` trades, `ready` | A confirmed open or close carries `copy: {schema, idempotencyKey}` and rings `bevo-copy doorbell`; `ready` says `bevo-copy ready` once per duty version, with at least $10 free at Aster. Only in a leader's own duty run: never in a chat, a copy or the verifier, and silent on an image without `bevo-copy`. |
| A copy duty | `aster.py copy-setup --idempotency-key <key> [--usd <amount>]` | Has the copy's own wallet approve a trading key (futures only, no withdrawal), moves its USDC to its own BNB Chain USDT, sends that to Aster, and answers `ready` once Aster credits it. One run goes on from step to step for up to 4 minutes, and the next resumes; the key keeps the budget of its first run. `fatal: below_minimum` under $10, `fatal: deposit_failed` after three failed deposits. |
| A copy duty | `aster.py copy --action <json> --idempotency-key <key>` | One IOC order on the trading key, with no card. Its client order id is `cp-` + the first 20 hex of sha256(key), so the verifier matches its fills to the action, and a rerun finds the order rather than send another. |
| The verifier | `aster.py copy-watch [--cursor <c>]` | Read only, on the read-only key: equity, free margin, positions, fills since the cursor, flows (`depositedUsd`, `withdrawnUsd`, `transferredOutUsd`), and `account`. |
| The verifier | `aster.py copy-grant [--resume <p>] [--signature <s>]` | The read-only key: see below. |
| A copy Stop | `venue.py withdraw --all --idempotency-key copyexit:<stopId>` | Cancels orders, closes each position and, once every position is closed, withdraws everything to the wallet as USDT on BNB Chain. Each close's client order id is `<label>-<n>`, so the verifier knows it for the exit's. Answers `empty` and `withdrawalSent`. |

The copy commands live in `scripts/copytrade.py`; `aster.py` hands them over, as the contract runs
every command through the entry script.

## Sizing and price

- **Open:** `cashFraction` × (free margin at Aster + `book.cashUsd`), never more than is free at
  Aster. Isolated margin at the leader's leverage for that market (carried in the fill's
  `instrument.leverage`), lowered to what Aster allows a position that size; an add keeps the
  leverage the copy's position already has. Priced no worse than 1% past the leader's fill price and
  1% past Aster's mid price. If the mid price has already moved past that, it skips `price_off_mark`.
- **Close:** `positionFraction` of what the copy holds on that market (all of it from 0.999),
  reduce-only, within 1% of the mid price. Each resend from the server (`retry` 1 to 5) widens it,
  up to 12%, always inside Aster's own bound around the mark price.
- **Leader's stops:** never placed on a copy. When a leader's stop loss or take profit fills, the
  fill is a close like any other and copies close too.
- Skip reasons: `expired`, `not_ready`, `unsupported`, `fraction_unknown`, `price_unknown`,
  `price_off_mark`, `nothing_held`, `opposite_held`, `below_minimum` (Aster's smallest order is $5
  and one size step), `venue_cash_short`, `not_filled`. Each carries `message`, why in the copier's
  app language, but for `nothing_held`; the platform shows it in the copy's chat. `detail` is for the
  copy's records.

## What copy-watch reports

- A fill's key is `aster-dex:<wallet>:<market>:<orderId>` for an order's taker fills,
  `…:<orderId>:<tradeId>` for each fill of a resting order, and `…:flip` for the open half of a
  fill through zero.
- Aster lists fills one market at a time. The markets read are those with a position or a resting
  order, now or at the cursor, and those with an order placed since.
- An open carries `spendUsd` (its margin, cost ÷ leverage, plus its fee) and `venueCashBeforeUsd`
  (free margin before it, worked back from now). A close carries `positionFraction`, and
  `realisedUsd` is Aster's `realizedPnl` less the fill's fee.
- `forced: true` on a liquidation, an auto-deleveraging or a market's settlement, which Aster places
  under client order ids of its own.
- No price verdict (`offMark`): Aster itself refuses an order priced too far from the mark.

## The read-only key

`copy-grant` has the leader's duty wallet approve a key with spot trading, futures trading and
withdrawals all off, for 90 days. Aster answers such a key's reads (account, positions, orders,
fills, deposits and withdrawals) and refuses it orders, cancels, leverage, margin, transfers and
withdrawals (probed live on 2026-12-16). Aster takes the signature only within about a minute, so a
late one is asked for again. A renewal makes a new key, then asks for a second signature
(`DelAgent`) that removes the old one.

What each phase has signed, always by the duty's own wallet: `Message` (a key's approval) in
`copy-setup` and `copy-grant`, `DelAgent` in a renewal, and `Action` then `Message` (a withdrawal to
the same wallet) in a Stop. Setup's two money moves are the wallet's own USDC to USDT trade and one
plain USDT transfer to Aster's deposit address.

## Not covered yet

- Aster spot and subaccounts. `subaccounts` is always `{total: 1, readable: 1}`, and money moved
  between futures and spot is not counted in `transferredOutUsd`.
- Hedge mode (a long and a short on one market at once): `copy-watch` answers `unreadable`.
