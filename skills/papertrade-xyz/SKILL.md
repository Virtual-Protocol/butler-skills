---
name: papertrade-xyz
description: Trade BTC and ETH perpetuals on Papertrade (papertrade.xyz) - fund the account, open a long or a short, close it, withdraw, stake PAPER, and farm it - with a session key Butler keeps in its vault.
version: 2.4.0
metadata: {"butler":{"moneyMoving":true,"keywords":["papertrade","papertrade.xyz","synthetic perps","1000x","high leverage","long btc","short btc","long eth","short eth","papertrade position","close my papertrade","papertrade balance","withdraw from papertrade","deposit to papertrade","stake paper","unstake paper","paper staking","claim paper rewards","my paper","paper balance","how much paper","farm paper","farm on papertrade","papertrade farm","stop farming"],"requires":{"bins":["python3","node","bevo-read","bevo-wallet","acp"]},"venue":{"id":"papertrade","precheck":["python3","scripts/venue.py","precheck"],"withdraw":["python3","scripts/venue.py","withdraw"]},"portfolio":{"script":"scripts/portfolio.py","site":"https://papertrade.xyz","name":"Papertrade","chains":["evm"],"icon":"assets/icon.png"},"templates":["papertrade-trade","papertrade-farm"]}}
---

## When to use

Your owner wants to act on **Papertrade**, a perpetuals exchange on Hyperliquid's HyperEVM where
every trade faces Papertrade's own pool at Hyperliquid's mid price. Not Hyperliquid's own perps
(`acp trade`), and not a market `markets` does not list.

Run the ask's first command at once, as
`python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" <command>`. Every
command is in `references/helper.md`; before `setup`, read `references/session-key.md`.

| Ask | First command |
| --- | --- |
| "my Papertrade balance", "my positions", "my PAPER" | `account`, then reply in `references/account.md`'s shape |
| "how did my trades do", "my PnL" | `history` (`references/account.md`); relay its figures, never add them up |
| "put $50 into Papertrade" | `deposit-plan --amount <USDC>` (`references/trade.md`) |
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

Before any step below, read `references/trade.md`: it has each command's flags, answers and wording.
Run every command as `python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts/papertrade.py" <command>`.

1. [FIXED] Every turn starts with a read, before any reply: the ask's first command above. Then
   act on `sessionKey.action` from `account`: `ready` nothing; `renew` run `setup` now; `setup` opens
   **and closes** wait for it; `fund-first` fund first (step 3).

2. [FIXED] Register Butler's session key (also to renew it), after saying it lets Butler open and
   close Papertrade positions for this wallet for 30 days, never withdraw: `setup --key <KEY>:setup`,
   then step 8. Read `references/session-key.md` first.

3. [FIXED] Fund only when asked, or when `availableUsd` is below the margin they want: `deposit-plan
   --amount <USDC> [--target <USD>]`, then `deposit` with the same amounts and `--key <KEY>:deposit`.
   Refused or no amount: say its `why` and ask for at least `sendAtLeastUsd`; never offer a smaller one.
   `deposit` answers a `card` line: run it exactly as given, then its `check` line. If the card line
   ends with a `liveActivity` line, do the follow_up line ending its `next`.

4. [ADAPT] Quote it with the owner's own numbers: `quote --market <MARKET> --side <SIDE> --margin <USD>
   --leverage <N>`. It prepares nothing and refuses anything under the minimums or over `availableUsd`;
   give its reason as written. Offer it with the quote's fields only: `positionUsd`, `badCase` word for
   word, `wipedOutNearPrice` as "about", and every `warnings` line, then ask for the yes.

5. [FIXED] With all four met and the key `ready` or `renew`, prepare it with the same numbers they said
   yes to, then step 8: `open --market <MARKET> --side <SIDE> --margin <USD> --leverage <N> --key <KEY>:open`.
   `landed: true` gives the `position`; `false` means it waits in Papertrade's queue: say so.

6. [FIXED] Close as soon as they ask, with ids from this turn's `positions` (at most 12), `--market` or
   `--all`, then step 8 at once: `close --ids <ID,ID> --key <KEY>:close`. **Say the position stays open
   until they approve the card.** Not registered: file `setup` at once; the close waits for the owner.

7. [FIXED] Withdraw or stake only when asked, each a card for Papertrade's own signature:
   `<OP> --amount <AMOUNT> --key <KEY>:<OP>` with `<OP>` `withdraw`, `stake`, `unstake` or `claim`
   (`--all` in place of `--amount`; `claim` takes neither). A withdrawal is at least 10 USDC and at most
   `maxWithdrawUsd`, to the wallet's own Hyperliquid account; a first one can owe a one-time 1 USDC fee:
   say so first. Before `stake`, `unstake` or `claim`, read `references/staking.md` and run `staking`.
   A `withdrawNote` or a staking refusal is said word for word and nothing is filed; never offer a
   smaller amount. A withdrawal refused because an earlier one may still be on its way: tell the owner
   what it names, and add `--another` only if they then ask for one more.

8. [FIXED] The approval card. Steps 2, 5, 6 and 7 answer `needsApproval: true`: nothing has happened yet.
   Run its `card` line exactly as given and say what the card does; when the owner says they approved,
   run its `check` line, and on `confirmed` its `confirm` line with `approvalOutcome.signature` only.
   Never run `confirm` with anything but that card's signature. Rejected, failed or lapsed: nothing
   happened; say so.

9. [FIXED] Wait for a card's outcome with its `check` line; never file it again to find out, and never
   tell the owner a card is waiting before `check` finds it. `pending`: say so and stop.

### Portfolio

`scripts/portfolio.py` is Butler's Platforms sync and close-out read (`closeOut`, `knownAccount`),
never chat: in chat it is `account`. `scripts/venue.py` is Butler's teardown; before a duty's delete,
read `references/duty.md`.

### Duty usage

Open now or at a price, close at a gain, a loss or a time, N times: the `papertrade-trade` template
when `recipe_search` finds it, no code. Before farming PAPER, read `references/farm.md`. Before any other
Papertrade duty, read `references/duty.md`. `PAPERTRADE_SCRIPTS` is what
`echo "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts"` prints.

## Idempotency and retries

One key per errand, such as `pt:btc:long:1`, with each step's suffix as shown. On an error, a timeout or
an unclear answer, **do not re-run** a card or an `acp trade`: a second deposit spends twice. `confirm`
may run again **only with the same `--key` and signature**. Never change the key to "try again". Before
any retry, read `references/retries.md`; a new attempt the owner asks for is a new quote, a new yes and
a new key.

## Failure handling

Before replying to a refusal or an error, read `references/failures.md`. Always: a refusal is said as
written; never resize a trade yourself; `sessionKeyLimit` means never make another key; an error says
nothing was sent unless it says so; stop and say so on `Butler's vault`, `must be redeployed` or
`on-chain check failed`.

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
