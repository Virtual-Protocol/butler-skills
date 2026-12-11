---
name: papertrade-xyz
description: Trade BTC and ETH perpetuals on Papertrade (papertrade.xyz) - fund the account, open a long or a short, close it, withdraw, stake PAPER, and farm it - with a session key Butler keeps in its vault.
version: 2.0.0
metadata: {"butler":{"moneyMoving":true,"keywords":["papertrade","papertrade.xyz","synthetic perps","1000x","high leverage","long btc","short btc","long eth","short eth","papertrade position","close my papertrade","papertrade balance","withdraw from papertrade","deposit to papertrade","stake paper","unstake paper","paper staking","claim paper rewards","my paper","paper balance","how much paper","farm paper","farm on papertrade","papertrade farm","stop farming"],"requires":{"bins":["python3","node","bevo-read","bevo-wallet","acp"]},"venue":{"id":"papertrade","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://papertrade.xyz","name":"Papertrade","chains":["evm"],"icon":"assets/icon.png"},"templates":["papertrade-trade","papertrade-farm"]}}
---

## When to use

Your owner wants to act on **Papertrade**, a perpetuals exchange on Hyperliquid's HyperEVM where
every trade faces Papertrade's own pool at Hyperliquid's mid price. Not Hyperliquid's own perps
(`acp trade`), and not a market `markets` does not list.

Run the ask's first command at once, as
`python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" <command>`. Read a
reference only when a step names it: every command is in `references/helper.md`, the session key in
`references/session-key.md`.

| Ask | First command |
| --- | --- |
| "my Papertrade balance", "my positions", "my PAPER" | `account`, then reply in `references/account.md`'s shape |
| "how did my trades do", "my PnL" | `history` (`references/account.md`); relay its figures, never add them up |
| "put $50 into Papertrade" | `deposit-plan --amount <USDC>` (step 3) |
| "long BTC 100x with $20" | `quote` (step 4) |
| "close my BTC long" | `close` (step 6) |
| "take my money out of Papertrade" | `withdraw` (step 7) |
| "stake my PAPER", "claim my rewards" | `staking` (step 7, `references/staking.md`) |
| "close it at -$5", "long BTC if it dips" | the `papertrade-trade` template (Duty usage) |
| "farm PAPER" | `references/farm.md` |

**Nothing changes at Papertrade without a card the owner signs** (step 8).

## Before you start

1. **Papertrade is its own venue**, read only through this skill; not the owner's Hyperliquid perps.
2. **The account is the wallet's own** (the owner's in a chat, a duty's own in a duty). Butler
   trades it with a session key the wallet registered once (`setup`), kept in Butler's vault; that
   key opens and closes for 30 days and **cannot withdraw**.
3. **The bad case first, in their words, before anything else:** *"At 100x, a 1% move against you
   and the whole $20 is gone - there is no partial loss."* The figure is the quote's `badCase`;
   never compute one.
4. **Minimums are Papertrade's, not yours:** `markets` gives `minMarginUsd` and `minPositionUsd`
   (margin x leverage). A small account therefore trades at high leverage; say so.
5. **Figures come only from this turn's reads.** An unreadable account is not an empty one.
6. **Say leverage in dollars:** "a $2,000 position with $20 of your money", never just "100x".
7. One helper command at a time. Never read or edit the helper or the vault.

### Never open without all four

1. **They chose it:** market, long or short, margin and leverage, in their own words. "You pick"
   is not a choice: ask.
2. **They have it:** the margin is at most `availableUsd`.
3. **They said yes to the bad case,** with its dollar figure, after you said it. The card comes
   after that yes, never instead of it.
4. **The quote is fresh:** run after their last answer, in this turn.

## Procedure

1. [FIXED] Every turn starts with a read, before any reply: the ask's first command above. Each
   reads what it needs itself. Then look at `sessionKey.action` whenever `account` gives it:
   - `ready` - nothing.
   - `renew` - under a day left. It still works; run `setup` now (step 2), even if they asked about
     something else, so a close never waits for it.
   - `setup` - no usable key. Opens **and closes** wait for it: step 2 when they want to trade.
   - `fund-first` - never funded; Papertrade takes no key before a deposit: step 3 first.

2. [FIXED] Register Butler's session key (also to renew it), after telling the owner what it lets
   Butler do: open and close Papertrade positions for this wallet for 30 days, never withdraw.

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" setup --key <KEY>:setup
   ```

   Then step 8. `alreadySetUp: true`: nothing to do. Once confirmed, `registered: true` is ready.

3. [FIXED] Fund only when asked, or when `availableUsd` is below the margin they want. Plan it
   first; `--target` is what they need available, the bridge's fee added:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" deposit-plan --amount <USDC> [--target <USD>]
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" deposit --amount <USDC> [--target <USD>] --key <KEY>:deposit
   ```

   No amount, or refused: say its `why` and ask for at least `sendAtLeastUsd`; never offer a
   smaller one. `deposit` answers a `card` line: run it exactly as given (one card moves the USDC
   from Base to their Papertrade deposit address on Hyperliquid), then its `check` line. Once
   confirmed, read `account` until `availableUsd` rises (`pendingDepositUsd` still waits).

4. [ADAPT] Quote it with the owner's own numbers; it prepares nothing, and refuses anything under
   Papertrade's minimums or over `availableUsd`; give its reason as written:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" quote --market <MARKET> --side <SIDE> --margin <USD> --leverage <N>
   ```

   Offer it with the quote's fields only: `positionUsd`, `badCase` word for word, `wipedOutNearPrice`
   as "about", and every `warnings` line. Ask: *"Open a $2,000 BTC long with $20 at 100x? A 1% move
   against you and the whole $20 is gone - about $81,500 on BTC."*

5. [FIXED] With all four met and the key `ready` or `renew`, prepare it with the same numbers they
   said yes to, then step 8:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" open --market <MARKET> --side <SIDE> --margin <USD> --leverage <N> --key <KEY>:open
   ```

   Once confirmed: `landed: true` gives the `position`; `false` means it waits in Papertrade's
   queue (usually under a minute): say so and read `account` again later.

6. [FIXED] Close as soon as they ask, with ids from this turn's `positions` (at most 12), or every
   position on a market, or all of them; then step 8 at once:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" close --ids <ID,ID> --key <KEY>:close
   ```

   `--market <MARKET>` or `--all` in place of `--ids` closes every position there.

   **Say the position stays open until they approve the card.** Never wait for anything else to
   close. Not registered: file `setup` (step 2) at once; the close waits for the owner.

7. [FIXED] Withdraw or stake only when asked; each is a card for Papertrade's own signature:
   - `withdraw --amount <USDC>` (at least 10, at most `maxWithdrawUsd`) or `withdraw --all`
     (everything free, to the last cent and below), to the wallet's own Hyperliquid account. A first
     one can owe a one-time 1 USDC fee (`withdrawActivationFeeUsd`), already left out of
     `maxWithdrawUsd`. Say so first.
   - `stake` or `unstake` (`--amount <PAPER>` or `--all`), or `claim`: read `staking` first
     (`references/staking.md`).

   A `withdrawNote`, or a staking refusal, is said word for word and nothing is filed; never offer
   a smaller amount.

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" <OP> --amount <AMOUNT> --key <KEY>:<OP>
   ```

   `<OP>` is `withdraw`, `stake`, `unstake` or `claim`; `--all` in place of `--amount` takes all
   of it, and `claim` takes neither.

   A withdrawal is done at `cashflows` `settled`; the rest when `staking` shows it.

8. [FIXED] The approval card. Steps 2, 5, 6 and 7 answer `needsApproval: true`: nothing has
   happened yet. Run its `card` line exactly as given, and say what the card does; it lapses after
   `expiresInMinutes`. When the owner says they approved, run its `check` line: on `confirmed`, run
   its `confirm` line with `approvalOutcome.signature` for `<SIGNATURE>`. `done: true` carries the
   result. Rejected, failed or lapsed: nothing happened; say so. Never run `confirm` with anything
   but that card's signature. A trade's answer with `stakeable`: say its `ask`; on a yes,
   `stake --all` (step 7).

9. [FIXED] Wait for a card's outcome with its `check` line; never file it again to find out. A card
   exists only once `check` finds it: never tell the owner one is waiting before it does.
   `not_found` - nothing was filed; say so. `confirmed` - signed. `failed` or `rejected` - nothing
   moved; give the reason as written. `pending` - still with the owner: say so and stop until they
   come back.

### Portfolio

`scripts/portfolio.py` is Butler's Platforms sync, never chat: in chat it is `account`.

### Duty usage

Open now or at a price, close at a gain, a loss or a time, N times: the `papertrade-trade` template
when `recipe_search` finds it, no code. Farming PAPER: the `papertrade-farm` template
(`references/farm.md`). `PAPERTRADE_SCRIPTS` is what
`echo "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts"` prints. Any other Papertrade duty:
read `references/duty.md` first. Its own new wallet and `"autoExecute": true`, on the owner's yes to
its rules; then no cards. A farm may run on the main wallet instead, their choice: PAPER can't be
transferred, so say so first (`references/farm.md`).

## Idempotency and retries

One key per errand, such as `pt:btc:long:1`, with each step's suffix as shown. On an error, a
timeout or an unclear answer, **do not re-run** a card or an `acp trade`: a second deposit spends
twice. Look it up as in step 9. `confirm` may run again **only with the same `--key` and
signature**: it sends the same signed request, never a second one. Never change the key to "try
again"; ask Papertrade first:

```sh
python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" intent --key <KEY>:open
```

`found: false` - nothing was sent under it. `stillQueued: true` - still waiting; read `account`
later. Neither queued nor in `account` - it did not go through, and nothing moved. A new attempt
the owner asks for is a new quote, a new yes and a new key.

## Failure handling

| Answer | What to do |
| --- | --- |
| `noDeposit`, `fund-first` | Fund first (step 3), then `setup` (step 2). |
| `funding` | Not enough available; re-read `account` and say so. |
| `belowMinimum`, `belowMinimumNotional`, `leverageTooHigh`, `positionTooLarge`, `openInterest` | Give the reason and ask; never resize it yourself. |
| `tradingPaused`, `marketPaused`, `inactiveInstrument` | Not taking that trade now; closing still works. |
| `noOpenPositions` | Already closed or closing. Re-read `account`. |
| `sessionKeyLimit` | Too many keys registered; never make another. Say so and stop. |
| `run \`setup\``, `unauthorized_intent` | The key is not usable: step 2. |
| `deadline_expired`, `too old to send` | Prepare it again: a new card, a new key. |
| `below_minimum_withdrawal` | Withdraw at least 10. |
| `below_minimum_paper_stake`, `intake_action_paused`, `paperBalance`, `stakedBalance`, `noRewards` | Re-read `staking`; say its note. |
| `rate_limited` | Wait a minute, then run the same `confirm` again. |
| `not this wallet's`, `what the card showed`, `nothing is waiting` | Nothing happened. Prepare it again, new key, new card. |
| `Butler's vault`, `must be redeployed` | Stop and say so; nothing was done. |
| `on-chain check failed` | Papertrade changed its contracts. Stop and say so. |
| Helper `error: ...`, other | Give it as written; nothing was sent unless it says so. |

## Limits

- **No stop-loss or take-profit orders on Papertrade;** a duty closes at a level, checked each minute.
- **Fees:** a small haircut plus Papertrade's win fee (`markets` `winFeeRate`) of a winning close's
  gain; a loss costs nothing extra.
- **Money** in as USDC bridged from Base to the deposit address on Hyperliquid; out as USDC to the
  wallet's own Hyperliquid account.
- **Papertrade's API is unpublished:** an answer unlike `references/api.md` means it changed; stop
  and say so.

## Say to the owner

- Leverage in dollars: "a $2,000 position with $20 of your money", never just "100x".
- Approval cards: what it does, then "approve it in the app".
- After a close: what came back to `availableUsd`, from the read.
