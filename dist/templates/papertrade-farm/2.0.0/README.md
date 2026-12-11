Farms PAPER on Papertrade, on the owner's main wallet when Butler can sign for it by itself. PAPER
is minted when a position closes at a loss, so the duty holds a long and a short of the same size on one market at once: one leg's loss
is the other's gain, and a cycle costs only what Papertrade keeps back from the winning leg. It
needs the `papertrade-xyz` skill installed: it runs that skill's helper from `PAPERTRADE_SCRIPTS`.

```text
ready (deposit once → credit → register the session key) → open a long + a short → price moves ±MOVE_PCT → close both → note the cycle → again
```

It checks once a minute, from the moment it is filed.

- **Which wallet.** PAPER can't be transferred: it stays in the wallet the farm runs on, where it
  can only be staked. The owner is told so and picks. On their **main wallet** (the default, possible
  when `farm-quote` answers `farmWallet: "main"`), it is filed with no wallet of its own and
  `"autoExecute": true`, after `setup` and the deposit from chat; then it asks nothing. On a wallet
  of its own, its PAPER stays in that wallet for good.
- **Ready.** The helper's `ready` checks the account holds a cycle's two legs and the key is
  registered. On its own wallet it first moves `DEPOSIT_USD` (two legs' margin plus the budget by
  default) from the funding card's USDC to the Papertrade deposit address, which Butler always asks
  the owner to approve (`deposit_card`, the last card), waits for the credit, and has the wallet
  register the key by itself.
- **Cycles.** Opens both legs once both sides have room under Papertrade's open-interest cap,
  tighter side first; closes both at `MOVE_PCT` from their average entry, or the rest at once when
  a leg is wiped out. Each closed cycle is noted with its PnL and PAPER, with no push.
- **PAPER** is minted to the wallet the farm runs on: on the main wallet it lands with the owner's
  other PAPER. On a wallet of its own it stays there for good; deleting that duty brings the USDC
  home, never the PAPER.

| Setting | Meaning |
| --- | --- |
| `PAPERTRADE_SCRIPTS` | full path of the skill's `scripts` folder, as `echo` prints it in the chat; never `~` |
| `MARKET` | `BTC` or `ETH` |
| `MARGIN_USD` | margin per leg in USD; a cycle holds twice this |
| `LEVERAGE` | each leg's leverage; the losing leg is wiped out at about (100 / LEVERAGE)% |
| `MOVE_PCT` | the price move in percent, either way from the legs' average entry, that closes both |
| `BUDGET_USD` | what the closed cycles may lose in all; the farm stops once that is spent |
| `DEPOSIT_USD` | optional; what to move into Papertrade once; `2 × MARGIN_USD + BUDGET_USD` by default |
| `AUTO_STAKE` | `true` stakes the wallet's PAPER after each cycle once it reaches the minimum |
| `STOP` | `true` ends the farm after closing its legs; set it with a settings update, never by pausing |

On the main wallet there is no funding card: the account needs `farm-quote`'s `farmNeedsUsd`
available first. On a wallet of its own, the funding card (`fundUsdc`) is `farmNeedsUsd` plus 2 USDC:
the bridge's fee and Papertrade's one-time 1 USDC to open the deposit address.

## When it stops

- The closed cycles have lost `BUDGET_USD`. It checks between cycles, so the last cycle can take
  it a little past; a wiped-out leg, up to that leg's margin past.
- A cycle no longer fits in `availableUsd` (twice `MARGIN_USD`).
- The price moved 1% or more inside a minute: it closes every farm leg first.
- Papertrade opened only part of a cycle three times in a row.
- `STOP` is set: it closes its legs, waits out Papertrade's queue, then ends.

## What it will not do

- **Touch a position it did not open.** Only legs it opened on `MARKET` at `LEVERAGE`.
- **Open into a full side.** It waits, with one note, until both legs fit.
- **Give up on a close.** A refused close is sent again every minute, with one note after five.
- **Trade without a usable key.** One due to renew still trades while `ready` registers it again.
