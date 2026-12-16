# Failure answers

Read this when a helper answer is a refusal or an error.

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
