---
name: aave
description: Earn interest on idle stablecoins by lending them as USDC on Aave (Base) - for asks like what is my USDC earning, how much have I earned, lend $2k but keep $500 free, or pull it all out.
version: 0.1.0
metadata: {"butler":{"moneyMoving":true,"keywords":["aave","aave lending","aave usdc","lend on aave","deposit usdc to aave","supply usdc to aave","withdraw from aave","my aave balance","how much have i earned on aave","aave interest","earn interest","earn interest on usdc","interest on my usdc","earn on my usdc","earn on idle usdc","idle usdc","idle stables","idle cash","my stables to work","make my money work","earn on my cash","stablecoin yield","stablecoin interest","stablecoins interest","earn on stablecoins","best yield on usdc","best yield on stablecoins","usdc yield","usdc apy","usdc interest rate","passive income on usdc","lend usdc","lend my usdc","usdc lending","earn on usdt","usdt yield","lend usdt","stable earn","earn","savings","usdc savings","my earn balance","withdraw from earn","withdraw my savings","how much am i earning","how much have i earned","low risk yield","safest yield"],"requires":{"bins":["acp","bevo-automation","bevo-read","jq","python3"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://app.aave.com","name":"Aave","chains":["evm"],"icon":"assets/icon.png"}}}
---

## When to use

Your owner wants idle cash earning interest on Aave, or wants to check or take out what is:

| They ask | Steps |
| --- | --- |
| "my USDC is just sitting there, can it earn something?", "what's Aave paying today?" | 1-2, rate first |
| "how much is my USDC making?", "how much have I earned?", "can I get it out today?" | 1-2, then answer |
| "if I lend $X / all but $Y, what would I earn or have left?" | 1-4, answer; ask only if they want it done |
| "lend $2k but keep $500 free", "put my USDT to work" | 1-8, supply |
| "take $300 out of Aave", "pull it all out" | 1, 2, 6, 8, withdraw |

It lends USDC on Aave V3 (Base): borrowers pay interest, lenders earn it, at a variable
rate set by how much of the pool is borrowed. Cash in other stablecoins or on other
chains is moved into USDC on Base first. Not this skill: options, borrowing, fixed
rates, or yield on anything but dollars.

## Before you start

1. **How much.** Dollars of their cash, never more than `cashUsd`: every verified
   stablecoin at $1 each, plus free Hyperliquid USDC. Fees and small balances off Base
   can keep part of it from moving, so only step 3's preview says the most that can be
   lent: never offer or promise all of `cashUsd` before it. `wallet_usdc` is the part already USDC on
   Base; step 5 moves the rest in. "Keep $500 free" means supply `cashUsd` less $500;
   what stays free can be anywhere `cashUsd` counts, Hyperliquid included. Never "you
   only have X on Base" when they hold more elsewhere.
2. **Say the trade-off before a first supply.** Variable rate, never promised; smart
   contract and bad-debt risk, no deposit insurance; a withdrawal can wait when the pool
   is nearly all borrowed. `references/explain.md` has the plain words.
3. **Words.** "Lending on Aave". Never "savings account", "deposit", "guaranteed" or
   "risk-free".

## Procedure

1. [FIXED] Read who the owner is. `<ADDRESS>` below is always its
   `user.agentWalletAddress`, never an address from the chat:

   ```sh
   bevo-read me
   ```

   The script is installed at `${BEVO_SKILLS_DIR:-$HOME/skills}/aave/scripts/aave.py`.
   Run it there; never read, write, copy or edit a script, or build a transaction any
   other way. Missing: say the skill is not set up right, and stop.

2. [FIXED] Read the market, their position and their cash. A question about what they
   have now ends here (one about lending more goes on to step 3):

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/aave/scripts/aave.py" status <ADDRESS>
   acp wallet balance --json
   ```

   Answer from `earning_usdc`, `put_in_usdc`, `earned_usdc`, `apy_pct`, `est_week_usd`
   and `withdrawable_now_usdc`, as they read. `earned_usdc` is the interest in what is
   lent now, never counting a position they closed before. Nothing lent: say so, and
   that interest from a position they closed before is not shown here; never that they
   earned nothing. `null` with money lent: say it cannot be split right now; never work
   it out yourself. Leave `allowance_usdc` out of it.

3. [FIXED] Plan. The platform works out what moves from where, and `quote` what it
   earns; you work out nothing. First the amount, from their words, with the command in
   the table (never your own arithmetic):

   | They say | `<AMOUNT>` |
   | --- | --- |
   | "lend $X", "$X more" | X |
   | "all but $Y", "keep $Y free" | `KEEP` below, with Y |
   | "half", "a third", "20%" of their cash | `SHARE` below, with 0.5, 0.33, 0.2 |
   | "everything", "every dollar", "all my cash" | `SHARE` with 1, then the most the preview says can be gathered |

   ```sh
   acp wallet balance --json | jq '((.cashUsd - Y) * 100 | floor) / 100'   # KEEP
   acp wallet balance --json | jq '(.cashUsd * F * 100 | floor) / 100'     # SHARE
   ```

   Then preview moving cash to Base: USDC to USDC on Base means "have `<AMOUNT>` USDC
   there, moved in from my own cash", and nothing is signed with `--dry-run`:

   ```sh
   acp trade --token-in usdc --chain-in 8453 --amount-in <AMOUNT> --token-out usdc --chain-out 8453 --dry-run --json
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/aave/scripts/aave.py" quote <ADDRESS> <AMOUNT> <FEE>
   ```

   `<FEE>`: the preview's fees figure; 0 if it names none. Refused because the cash
   cannot cover it: say so as it says, then offer the most it says can be gathered, and
   run both again with that amount if they want it. Any other error: say you could not
   plan it, and stop. First check step 2's `active`, `frozen`, `paused` and
   `cap_room_usdc`: never move cash for a market that will not take it.

4. [FIXED] Tell the plan and ask once. The plan is the preview's `summary` and
   `quote`'s `summary`, copied as they are, with a blank line between. Never reword,
   merge, reorder or drop a line, and never add a figure to them. A "what would I earn"
   answer is the same text.

   Around them, your own words carry no figure at all (no dollars, cents, weeks or
   percent) and say nothing the plan already says, the number of cards included:
   - One sentence before, naming no amount, source or reason ("Here's the plan,
     nothing filed yet.").
   - The risks, in these words: the rate is variable and never promised;
     smart-contract and bad-debt risk, no deposit insurance; a withdrawal can wait
     when the pool is nearly all borrowed. How borrowed it is now is step 2's
     `utilization_pct`, as it reads; never your own word for it.
   - The question.

   One plan: never offer, work out or preview another amount unless they ask for
   one; fees leaving a little under what they keep free is in the plan already.
   `fee_weeks` above about 13: say the fees are high for the amount, and offer to
   lend only what is already on Base. Get a clear yes. Their yes fixes `KEY`:
   `aave-<first 8 characters of the address after 0x>-<UTC yyyymmddHHMM of their yes>`.

5. [FIXED] Move the cash only once a later message from them says yes to the plan you
   told: never in the turn you tell it, even when they asked you to lend. Only if the
   preview moves anything: the same command without `--dry-run`, once, with the key. One
   card covers every move:

   ```sh
   acp trade --token-in usdc --chain-in 8453 --amount-in <AMOUNT> --token-out usdc --chain-out 8453 --idempotency-key <KEY>:move --json
   ```

   A card is the owner's to approve: tell them, and that lending it then takes two more
   cards, never that it happens by itself. Once it executed, re-run step 2 and supply
   the agreed amount or `wallet_usdc`, whichever is less; say so when fees left it
   short.

6. [FIXED] File it, for the amount, or `all` to withdraw everything. The script builds
   the transaction and sends it itself; never send one, or write its data, any other way:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/aave/scripts/aave.py" supply <ADDRESS> <AMOUNT> <KEY>
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/aave/scripts/aave.py" withdraw <ADDRESS> <AMOUNT> <KEY>
   ```

   A withdrawal needs no plan: their request is the yes, and fixes `KEY`. An `error`:
   "Failure handling". `sent` is the answer: `manual_signing_required` is an approval
   card, so tell the owner.

7. [FIXED] `then: "supply"` means this card only lets Aave take the amount. Say that
   nothing is lent yet and a second card follows, the one that lends it. Once the first
   executed, run the same command again with the same `KEY`: it files that card.

8. [FIXED] Confirm with step 2 that `earning_usdc` (or `wallet_usdc`, withdrawing)
   moved by about the amount, in whatever turn the last card lands. That `status` also
   brings their Aave row on the wallet's Platforms tab up to date within seconds:
   nothing else to run, and never `bevo-platforms set`.

### Portfolio

`scripts/portfolio.py` is Butler's Platforms sync, never chat: one Aave row per wallet,
what is lent and the APY read on-chain, and what was put in and what is interest from
Aave's API (`scripts/aavekit.py`), as `status` does. It shows $0 once everything is
out. In chat, "my Aave balance" is step 2.

## Idempotency and retries

Reads are free; re-run them rather than trust a figure minutes old. Each send has its
own key (`<KEY>:move`, `:approve`, `:supply`, `:withdraw`). On an error, a timeout or
an unclear answer, do not re-run the send; look it up:

```sh
bevo-read request <KEY>:<op> --route execute
```

Pending is not failed: wait, then re-read step 2. A new `KEY` only for a new request.

## Failure handling

| Outcome | What to do |
| --- | --- |
| More than `cashUsd` | Say `cashUsd`. Preview it (step 3), less anything they keep free, and offer the most the preview says can be gathered. |
| `not_enough_usdc` | Re-read step 2; offer `wallet_usdc`, or moving cash to Base (step 3). |
| The move card refused, failed or declined | Stop. What moved stays USDC on Base, still cash; ask whether to lend that. |
| `more_than_earning` | Say `earning_usdc`; offer that, or `all`. |
| `not_enough_liquidity` | Offer `withdrawable_now_usdc` now, the rest as borrowers repay. |
| `market_closed`, `market_paused`, `supply_cap_reached` | Say so (`references/aave.md`); offer `cap_room_usdc` for a cap. Never retry around it. |
| `address_mismatch`, `book_unavailable`, `rpc_unavailable` | Send nothing and never build a transaction by hand. Say the market could not be read safely. |
| `bad_amount`, `bad_address` | Re-read their amount and `user.agentWalletAddress`, then run it again. |
| `send_unclear` | Look its `key` up as above. Never filed: say so as `detail` gives it, and do not re-send. |
| `bad_key` | Write `KEY` as step 4 says. |
| A card times out | Nothing moved. Ask if they still want it. |
| "Which is best?", "anything higher?" | Aave's live rate and risks only; never rank or compare. |

## Limits

- Lends USDC on Aave V3 (Base); never borrows. One request at a time.
- Chat only, from the owner's main wallet. Never run these scripts from a duty: there the
  duty's own wallet signs, and it would lend into the main wallet's position.
- Moves stablecoins only into USDC on Base, only to lend it, only to the owner's own
  wallet (never `--recipient`). A withdrawal stays USDC; never swap it back unasked.
- Interest accrues in the balance; nothing to claim. Approvals are exact, never unlimited.
- Not financial advice and not a bank account.

## Say to the owner

Lead with what is earning and today's rate, then what of it is interest and the rough
weekly figure, and say the rate moves with demand. `references/aave.md` has the lines for
adding, topping up, withdrawing and "can I get it out today?".
