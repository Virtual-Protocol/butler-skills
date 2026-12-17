Trades one Papertrade market from the duty's own wallet: opens now or once the price reaches the
owner's level, closes at their target or stop (or after a set time), and repeats up to `MAX_TRADES`
times. It needs the `papertrade-xyz` skill installed: it runs that skill's helper from
`PAPERTRADE_SCRIPTS`.

```text
ready (deposit once → credit → register the session key) → wait for ENTRY → open → watch each minute → close at target, stop or time → again, up to MAX_TRADES
```

It checks once a minute. Setup starts when the program does, the moment the owner approves the
funding card, not on the first tick.

- **Ready.** The helper's `ready` moves the wallet's funding-card USDC from Base to its Papertrade
  deposit address once, waits for Papertrade's credit (a few minutes), then has the duty wallet
  register Butler's session key (opens and closes only, never a withdrawal; no card in a duty filed
  with `"autoExecute": true`). Papertrade takes no key before the first deposit, so the deposit
  comes first. Butler always asks the owner to approve the deposit, because it sends to
  Papertrade's deposit address, not the duty's own wallet: the status reads `deposit_card` until
  they do. That is the second and last card; it never deposits a second time.
- **Entry.** `ENTRY: now` opens at once. `below` waits until Papertrade's price (Hyperliquid's mid)
  is at or under `ENTRY_PRICE`, `above` until it is at or over it.
- **Open.** One `open` with `MARKET`, `SIDE`, `MARGIN_USD` and `LEVERAGE`, signed with the session
  key and sent once; its note gives the entry price, the position and the move that wipes it out.
- **Close.** Papertrade keeps no stop orders, so the duty checks the position's result before fees
  each minute: at `TAKE_PROFIT_PCT` up or `STOP_LOSS_PCT` down (percent of the margin) it closes.
  `CLOSE_AFTER_HOURS` closes a trade still open after that long. At high leverage a fast move can
  wipe the position out before a check sees it. Each close's result after fees is noted.
- **Repeat.** With `MAX_TRADES` above 1 it waits for `ENTRY` again after each close, and finishes
  after the last one with the total.

| Setting | Meaning |
| --- | --- |
| `PAPERTRADE_SCRIPTS` | full path of the skill's `scripts` folder, as `echo` prints it in the chat; never `~` |
| `MARKET` | a symbol from `markets`, e.g. `BTC` |
| `SIDE` | `long` or `short` |
| `MARGIN_USD` | the owner's own dollars in each trade, at least Papertrade's minimum margin |
| `LEVERAGE` | whole number; the position is `MARGIN_USD` × this, at least Papertrade's minimum position |
| `ENTRY` | `now` (default), `below` or `above` |
| `ENTRY_PRICE` | with `below` / `above`: the price to wait for |
| `TAKE_PROFIT_PCT` | optional, e.g. `50` closes once the result is +50% of the margin |
| `STOP_LOSS_PCT` | optional, e.g. `30` closes at −30% of the margin |
| `CLOSE_AFTER_HOURS` | optional: close a trade still open after this many hours |
| `MAX_TRADES` | how many trades in all, one at a time; 1 by default |
| `DEPOSIT_USD` | optional; what to move into Papertrade once; the margin plus fees by default |

At least one way out is required: `TAKE_PROFIT_PCT`, `STOP_LOSS_PCT` or `CLOSE_AFTER_HOURS`. The
funding card (`fundUsdc`) is at least `DEPOSIT_USD`, or `MARGIN_USD` plus 2 USDC when it is left out
(the bridge's fee and Papertrade's one-time 1 USDC to open the deposit address), and never under
12 USDC: Papertrade credits nothing under 10 USDC, and a new account pays those 2 on the way.

## What it will not do

- **Open twice.** Every open and close has its own key and is sent once; an open that has not shown
  is looked for in Papertrade's queue by that key before a new one is sent. After five opens
  Papertrade refused, it finishes.
- **Touch a position it did not open.** It follows only its own open's position id.
- **Deposit again.** One deposit, ever; a trade it cannot cover finishes the duty. Deleting the duty
  empties its account and brings the money home.
- **Resize, re-lever, switch market**, or sign without auto-execute (it ends with a note).
