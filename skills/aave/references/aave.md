# Aave: the market, the fields, the words

## The market

Aave V3's USDC market on **Base** (chain `8453`), native USDC only: other stablecoins,
and USDC on other chains, are moved to Base first (`SKILL.md` steps 3 and 5). Lenders get
aUSDC, whose balance grows every block as interest arrives: nothing to claim, nothing
locked. The rate is variable, set by how much of the pool is borrowed, and moves block by
block.

Reads and calldata come from `scripts/aave.py`, installed with this skill. Add money is
`approve` (exact amount, skipped when the allowance covers it) then `supply`; take it out
is one `withdraw`, an amount or `all`.

## What the script answers

| Field | Means |
| --- | --- |
| `chain_id` | `8453` (Base) |
| `apy_pct` | what lenders earn now, variable |
| `wallet_usdc`, `earning_usdc` | USDC on Base in the wallet, and lent on Aave (interest included) |
| `put_in_usdc`, `earned_usdc` | `status` only: what of `earning_usdc` they put in, and what is interest; `null` with nothing lent, or when the history cannot be read yet (`split_detail` says why) |
| `withdrawable_now_usdc` | what can come out right now, given the pool's cash |
| `allowance_usdc` | what the Pool may already take from the wallet |
| `est_week_usd` | a week at today's rate on what is lent |
| `utilization_pct` | the share of the pool lent out |
| `active`, `frozen`, `paused`, `cap_room_usdc` | whether the market takes money; below |
| `op`, `then`, `key`, `sent` | `supply` / `withdraw` only: the transaction filed, the one that follows it, its idempotency key, and what the wallet answered |
| `summary` | `quote` only: what lending the amount earns, and what the move's fee costs in weeks of it, as lines to copy as written; `SKILL.md` step 4 |
| `est_week_usd`, `est_month_usd`, `fee_weeks` | `quote` only: the same figures as fields; `fee_weeks` above about 13 is a costly move |
| `error` | why nothing was filed; `SKILL.md` "Failure handling" |

The market and the balances the calldata is built from are read on-chain. The script
reads Aave's address book at one pinned commit, never a branch, so nobody can change
which contracts the owner approves. It checks the Pool against the address provider's
`getPool` and aUSDC against the Pool's own `getReserveData` before any figure is trusted;
a mismatch is `address_mismatch`.

A lend or withdrawal card starts `scripts/refresh.py` in the background, which refreshes the
Platforms row once the owner approves it. Never run it yourself.

## Put in and earned

`put_in_usdc` is what went in and has not come out since the wallet last had nothing
lent, and the rest of `earning_usdc` is interest. Once more has come out than went in,
what is left is all interest. The Platforms row shows the same two figures.

Interest from a position they closed before is in neither figure: it was paid out with
that withdrawal. Asked for it, say this shows only what is lent now.

Both come from Aave's own history of the wallet's supplies and withdrawals
(`scripts/aavekit.py`). They are `null` when that history cannot be read, when it has not
caught up with a change a moment ago, or when it cannot explain the balance (aUSDC sent to
or from the wallet directly is not in it). Say it cannot be split right now, and give
`earning_usdc`; never work it out.

## Reading the status

- `utilization_pct` near 100: nearly the whole pool is lent out. A withdrawal can take
  only `withdrawable_now_usdc` until borrowers repay or new money arrives. The rate
  jumps when that happens, which usually clears it within hours. Say so before a
  supply, not only when a withdrawal is short.
- `frozen`: Aave governance stopped new supply. Withdrawing still works.
- `paused`: nothing moves, in or out, until governance unpauses it.
- `cap_room_usdc`: how much more the market takes before its supply cap. `null` is no
  cap.

## Risks, Aave's words

- **Bad debt.** Every loan is backed by more collateral than it borrows, and is
  liquidated when that cushion runs thin. If prices crash faster than liquidations can
  run, the pool can take a loss, and lenders share it.
- **Smart contracts and price feeds.** Long-running and audited, never risk-free.
- **USDC itself.** aUSDC is only as good as the USDC under it.

## Say to the owner

"Lend 2,000 USDC on Aave (Base) at about 3.9% today, variable. You can take it out
whenever the pool has room."

Asked what they have: "2,012.40 USDC is lent on Aave: 2,000 you put in and 12.40 of
interest. It's earning about 3.9% today (variable), roughly $1.50 a week."

When `utilization_pct` is high: "Almost all of Aave's USDC is lent out right now, so a
large withdrawal could wait a few hours. Rates are higher while that lasts."

When cash moves to Base first: one sentence ("Here's the plan, nothing filed yet."),
then the preview's `summary` and `quote`'s `summary` as written, then the risks and the
question. The figures are theirs, never yours.

A move whose fees cost more than about 13 weeks of the interest: "Moving that cash costs
more in fees than it earns for a while. I can lend just what is already on Base
instead."

After adding: "Done: 2,000 USDC is now earning about 3.9% (variable) on Aave. That's
roughly $1.50 a week at today's rate. It shows as Aave under Platforms in your wallet.
Say 'withdraw from Aave' anytime."

After withdrawing: "500 USDC is back in your wallet. 1,500 USDC is still earning."

Asked "can I get it out today?": answer from `withdrawable_now_usdc` against
`earning_usdc`. All of it: "Yes, all 2,000 can come out now." Not all: "1,200 can come
out right now; the rest as borrowers repay, usually within hours."
