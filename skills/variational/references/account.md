# Reading Variational

Four reads, none a card: they move nothing. `account`, `orders` and `points` are slow: run
one once per errand, never in a loop. `markets` takes seconds. In chat they take no key. A duty
may run reads from its own wallet (`references/duty.md`).

## `acp site variational markets`

Which markets Variational lists, and which swaps (commodities, indexes) trade now, from
Variational's public market list. No sign-in, so it works before Butler has a Variational
account.

| Fact | Means |
| --- | --- |
| `Perps listed` | how many perps Variational lists: crypto, stocks and commodities |
| `Most traded perps` | the 25 perps with the most trading in the last 24 hours, as `<SYMBOL> (<name>)`; `<SYMBOL>` is what `--market` takes (`ETH`, `BTC`) |
| `Trading now` | the swaps showing prices now, each by the name `--market` takes (gold is `XAUS`) |
| `Closed now` | the swaps with no prices now: outside their hours, a weekend or a holiday |
| `Read at` | when the list was read |
| `Note` | the list can be up to 10 minutes behind a market opening or closing |

"What can I trade?" or "does it have crypto?": name a few of the most traded perps (BTC, ETH,
SOL...) and say how many perps it lists in all, then the swaps. A market missing from the 25
can still be listed: its `account --market` line says. `Trading now` and `Closed now` are
swaps only: never call them all of Variational's markets. The list says nothing about
leverage. Say swap hours as the list says them, and that they can be a few minutes behind
("cocoa and FANG+ are closed right now, as of a minute ago"). Use each name exactly as listed
for `--market`. Stock perps (AAPL, NVDA, ...) are not in it: their
`account --market` line answers. Before filing on any market, its `account --market` line
is Variational's own answer; `markets` never replaces it.

## `acp site variational account [--market <SYMBOL>]`

Its summary and facts, as `acp site status <KEY>` shows them:

| Fact | Means |
| --- | --- |
| `Balance` | the account's balance, in USDC |
| `Unrealized PnL` | profit or loss across open positions, in USDC |
| `Withdrawable` | the most a withdrawal can ask for now |
| `Position <SYMBOL>` | one per open position: side and size in coins, entry, mark, value, PnL, liquidation (say "about") and how far below or above the mark it sits, margin (cross shares the account balance; isolated has its own), leverage, and that position's own take profit and stop loss |
| `Positions: none` | nothing open |
| `Market <SYMBOL>` | with `--market`: open for trading with its smallest long and short (coins, and dollars now) and how much more each side takes now, at the market's leverage; close-only; closed right now; not a market on Variational; or could not be checked |
| `Estimate <side> <size>` | with `--side` and `--usd`/`--size`: the open's size in coins, Variational's price, fee and liquidation for it, at the leverage and margin mode the market has now, and how much more that side takes ("Variational takes at most about $X more on this side now"; "THIS OPEN IS TOO BIG" when the open is above it). The open's card shows them; its liquidation and room only at that same leverage and mode. "not priced" says why (below the smallest order) |
| `Account: none yet` | Butler's wallet has no Variational account: a deposit or an open starts with the `signup` card |
| `Airdrop terms` | only when Variational asks the owner to accept its $VAR Airdrop Terms and they are not signed: the deadline, and that Butler cannot sign them yet and the owner has been told. Say it as written; never sign or open Omni |

Any figure can read `unknown`: say it is unknown, never zero. "no take profit" is none;
"take profit unknown" is not none. A liquidation's distance is from the mark when read:
the smaller it is, the closer the position is to being liquidated. "none given by
Variational": the read worked and Variational gave that position no liquidation price (so
far only at about 1x). Say exactly that; never call it safe or unknown.

## `acp site variational orders`

| Fact | Means |
| --- | --- |
| `Resting <id>` | an order waiting for its price: market, type, side, size, price, and `(order <id>)`, the id `cancel --order` takes |
| `Filled <id>` | a limit, take profit or stop loss that filled in the last day, and when |
| `Cancelled <id>` | one Variational cancelled in the last day, and why |
| `Orders: none ...` | nothing resting, nothing filled or cancelled in a day |

## When a read fails

`not_done`, `unknown` or a `SITE_*` code is **not** an empty account or order list. Say you
could not check it, and give the reason as written.

## `acp site variational points`

Weekly points and the $VAR airdrop terms. Slow: once per errand, no key in chat.

| Fact | Means |
| --- | --- |
| `Points last drop` | the newest week's total, its dates, and the split between own and referral points |
| `Points weekly` | each week's total, newest first, at most 8 weeks |
| `Points total` | the sum over the weeks listed; `unknown` if any week could not be read |
| `Next drop` | when the next weekly drop is; this week's points show only after it. `unknown` if not read |
| `Airdrop terms` | `not asked yet`; `signed <time>`; `unknown (could not be read)`; or `required, not signed: accept by <deadline> or this wallet's $VAR airdrop is lost; Butler cannot sign them yet and the owner has been told` |
| `Points summary` | extra totals Variational gives, only when it gives any |
| `Points` | `none: this wallet has no Variational account` |

Say the figures as written. `Points last drop` is the last full week, not this week's: this
week's show after `Next drop`. Never call unread points zero. `not_done` "could not read
Variational's points": say you could not check them. On `required, not signed`, tell the owner
once the deadline and that Butler cannot sign for them yet. Never sign, never open Omni.
