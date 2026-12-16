# The Paradex account: checking it and withdrawing from it

## Where the numbers come from

`account` (step 1) is the only source of the Paradex account, read straight from Paradex
under the trading key in Butler's vault. Read it fresh for every check and before every
withdrawal; never reuse an earlier turn's figures.

It is the same Paradex account Butler used before this skill (the one the old
`options-trading` skill traded): Paradex derives it from the owner's wallet, so every option,
resting order and dollar already there shows here, whichever key placed it.

`action: setup` means Paradex holds an account for this wallet but Butler has no trading
key for it yet, so nothing was read: say so. The key is set up with their first trade, or
`setup` on their yes. A wallet with no Paradex account at all needs no key:
`account.exists` is `false`. "already has a Paradex account opened in Paradex's own app":
the owner opened one in Paradex's app with this wallet, which Butler cannot reach; say so.

`bevo-read assets` knows nothing about Paradex. Its `perps` block, `futuresUsd` and
`hlAccountUsd` are the owner's **Hyperliquid** account, and its `cashUsd` is spendable
cash in their wallet. Read it only to see what a deposit can draw on (step 4).

An account that could not be read carries `error` (its line says "This is NOT an empty
account"), and exits 1: say Butler cannot see Paradex now. Never fall back to `bevo-read
assets`, and never report an unreadable account as empty.

## The fields

| Field | Meaning |
| --- | --- |
| `account.exists` | `false`: no Paradex account yet. `setup` opens it. |
| `account.address` | The Paradex account itself: never a wallet to send to. |
| `account.usdc` | All USDC on Paradex: free plus locked, each open option's premium settled at its entry. |
| `account.lockedForPutsUsd` | USDC backing sold puts. It cannot leave until the put settles or is bought back. |
| `account.freeForNewPutsUsd` | **Free USDC**: what can be withdrawn, or spent on a new sale or buy. Never more than Paradex's own free collateral. |
| `account.freeUsdc` | The same, to USDC's 6 decimals: what `withdraw --all` takes. Say `freeForNewPutsUsd`. |
| `account.positions` | One row per open option. `size` positive = bought, negative = sold, in the asset: 0.3 is 0.3 ETH. |
| `positions[].summary` | The position in one owner-ready line. Relay it as written. |
| `positions[].valueUsd`, `costUsd`, `pnlUsd` | Worth at mark, what it cost (or received, if sold), and up or down. |
| `positions[].markPerUnitUsd`, `entryPricePerUnitUsd` | Prices **per 1 ETH**, never what the position is worth. |
| `positions[].expiresIn` | "in 10 days": never work a date out yourself. |
| `account.openOrders` | Resting orders (`references/resting.md`), including ones placed before this skill: `orderId`, `side`, `size`, `limitPricePerUnitUsd`, `filledSize`. What they hold back is out of `freeForNewPutsUsd` already. |
| `account.otherPositions` | Positions that are not options (perps) on the same account; they share its USDC. Say so when it is not 0. |

## A check

Answer from the fields above and stop: free USDC first, then each position's `summary`,
as written. Asked whether they are up or down: each position's `pnlUsd` as written. Never
work out a value, cost, profit or date yourself; each is a field.

A position is not cash. A bought option turns into USDC only when it is sold back or
settles in the money; a sold put's collateral frees up only when it settles or is bought
back. Paradex's USDC is its own: free USDC on Derive never pays for a trade here.

## The Platforms row

The wallet page shows Paradex as one row on its Platforms tab, written by Butler's sync
from `scripts/portfolio.py`, never by the model: no `bevo-platforms set`. A row behind this
turn's read is a delay, not a discrepancy: answer from the read.

## A withdrawal

"Withdraw my free USDC" means out of Paradex, to the owner's wallet. It is `paradex.py
withdraw` (step 7), never an `acp trade`.

- `--amount` at most this turn's `freeForNewPutsUsd`, or `--all` for all of it ("everything",
  "all my money"): every free unit of USDC, to its 6 decimals (`freeUsdc`), never rounded to
  the cent. Never both. More than is free is refused with what is free: nothing is filed.
- Layerswap carries it, at most 951 USDC each time. `--amount` over that is refused with the
  figure. `--all` over it withdraws 951 and answers `left_usdc`, what stays on Paradex: say
  so, and once the first one lands, a second `withdraw --all` with a new key takes the rest.
- One card from the owner's wallet signs the withdrawal's Paradex transaction; it shows each
  call, and its line says the amount, their wallet, Base, Layerswap and its fee. It sends the
  moment it is signed and the owner gets a note.
- "This Butler cannot withdraw from Paradex yet": this Butler does not sign Starknet
  transactions yet. Nothing was filed and the USDC is still on Paradex; say so, and offer
  nothing else.
- It pays to the owner's wallet on **Base**, usually within a minute, less Layerswap's fee
  of a few cents (`received_usdc` says what arrived). There is no `:home` leg.

## A duty's own wallet

A duty that trades from a wallet of its own keeps its money in that wallet's own Paradex
account, apart from the main one. A chat can **read** it (`account --wallet <ADDRESS>`,
`<ADDRESS>` from `bevo-wallet list`, by its label). A chat never acts for a wallet bound to a
duty: `paradex.py` refuses it, and that duty's teardown is what empties it. "Bring my duty's
money home":

1. **A duty still running or paused** (one of this skill's, or an old `options-*` duty that
   traded Paradex from its own wallet): `duty_delete` (or stop it), on their yes (it moves
   money). Its teardown (`scripts/venue.py`) runs in the duty itself: resting orders
   cancelled and free USDC withdrawn to the duty's wallet on Base. An open option is never
   sold at the market; it settles to cash at expiry, and the delete says it is still held.
   For an account opened before this skill (an old options duty's), Butler holds no trading
   key: the teardown signs in with the duty's own wallet to read and cancel, and the wallet
   signs the withdrawal itself, all without a card. Where this Butler cannot sign a
   withdrawal yet, the delete says the USDC is kept and why; the account is never reported
   empty until it has been read.
2. **A free Butler wallet** (`bevo-wallet list` shows it free: its duty is already deleted):
   add `--wallet <LABEL>` to `cancel`, `close` or `withdraw`. Every card is then filed for
   that wallet, not the main one (the first time, the trading key's sign-in cards too). The
   USDC lands in that wallet on Base; bring it on with
   `bevo-wallet withdraw --wallet <LABEL> --all --idempotency-key <KEY>:home`. Never deposit,
   open or buy for it. "cannot sign for that wallet yet": this Butler cannot file a card for
   another wallet; nothing was filed, say so.

## Say to the owner

Check: "On Paradex you have $96.50 free USDC. Sold 0.3 ETH of the $1,350 put expiring 25
Dec 2026 (in 18 days), received $13.86, …"

Nothing free: "All $405 on Paradex is backing your ETH put until it settles on 25 December.
Buying it back would free it now."

Withdraw: "Withdrawing $96.50 from Paradex to your wallet on Base: one card from your wallet
signs it, and it usually lands within a minute, less a few cents to Layerswap."
