# Trading steps in detail

Read this before running any step 2 to 9 of `SKILL.md`'s Procedure. The rules in `SKILL.md` still
apply first.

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
   from Base to their Papertrade deposit address on Hyperliquid), then its `check` line. If the card
   line ends with a `liveActivity` line, a live card follows the deposit until Papertrade credits it:
   do the follow_up line ending its `next`. Otherwise, once confirmed, read `account` until
   `availableUsd` rises (`pendingDepositUsd` still waits).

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
