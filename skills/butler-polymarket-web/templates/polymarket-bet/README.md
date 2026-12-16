Bets on one Polymarket outcome from the duty's own wallet, up to `BETS` times, `USD` each. It needs the
`butler-polymarket-web` skill installed: it runs that skill's scripts from `PM_SCRIPTS`.

```text
setup (sign-in → account → approvals → trading key → auto-claim) → deposit once → bet per check → done after BETS
```

Setup starts when the program does, the moment the owner approves the funding card, not on the first tick.

- **Setup.** `setup.mjs` with the key `polymarket-setup:<duty>`, on every check until it answers `ready`. The
  duty's own wallet signs Polymarket's sign-in and its setup with no card in a duty filed with
  `"autoExecute": true`. On the owner's main wallet the sign-in and the trading key are each a card.
- **Deposit.** One deposit, ever (`polymarket-deposit:<duty>`): `DEPOSIT_USD`, or `USD` × `BETS` (at least
  $3). From the duty's own wallet it moves the funding card's USDC on Base with no card; on the main wallet it
  is a card.
- **Bet.** One market buy per check (`polymarket-bet:<duty>:<n>`): `USD` of `OUTCOME` on `MARKET`, never above
  `MAX_PRICE` when set, never more than 10% above the best price. A buy that matches nothing tries again on the
  next check with a new key; an unclear answer is looked up with the same key and never sent twice.
- **Series.** With `SERIES` (e.g. `btc-updown-15m`) instead of `MARKET`, each check bets the round open now,
  `<SERIES>-<round start in unix seconds>`, at most once per round and only in its first half; a round
  that is closed or not listed is skipped, and the next round is tried. `BETS` counts rounds bet. File it
  with a timer of at most a third of the round: every minute for `5m`, every 5 minutes for `15m`.
- **Region.** Every bet checks Polymarket's region first. A blocked country ends the duty with one note.

| Setting | Meaning |
| --- | --- |
| `PM_SCRIPTS` | full path of the skill's `scripts` folder, as `echo` prints it in the chat; never `~` |
| `MARKET` | the market slug from `markets.mjs`; or `SERIES`, not both |
| `SERIES` | instead of `MARKET`: `btc`, `eth`, `sol` or `xrp` + `-updown-5m`, `-15m` or `-1h` |
| `OUTCOME` | the outcome name from `markets.mjs` (Yes, No, a team; Up or Down for a `SERIES`) |
| `USD` | the owner's dollars in each bet, at least 1 |
| `MAX_PRICE` | optional: the most per share, e.g. `0.6` |
| `BETS` | how many bets in all; 1 by default |
| `DEPOSIT_USD` | optional: what to move in once; at least 3 |

The funding card (`fundUsdc`, USDC on Base) is at least `DEPOSIT_USD`, or `USD` × `BETS` (at least $3).

## What it will not do

- **Bet twice on one key.** Every bet has its own key; an unclear answer is looked up, never re-sent.
- **Sell or withdraw.** Shares and cash stay in the wallet's Polymarket account. Deleting the duty sells its
  open shares, withdraws the cash to the duty wallet and brings it home.
- **Deposit again.** One deposit. If the money is short after it lands, it stops with a note.
- **Change the market, outcome or size.** Each bet is the owner's numbers or nothing.
- **Chase a round late.** A series round past its half is skipped, never bought near its close.
- **Bet from a blocked country** or try another way around it.
