# Running this skill in a duty

A duty trades from its own wallet, signs hands-free (`autoExecute: true`) and runs the same
scripts as chat. Read this before filing one.

## Funding the duty wallet

**Always send `"autoExecute": true` on the `duty_create` itself**, on both paths below. Without it
the duty wallet's first Hyperliquid signature (the trading key's `ApproveAgent`) waits on a second
owner card, and it can never be turned on later without one. Tell the owner, when you propose the
duty, that it signs its own Hyperliquid steps from its own wallet; their yes to the duty is the
say-so.

**Default (acp available):** file the duty with its own new wallet (`"wallet": "new"`), its
built-in funding card (`fundUsdc`, USDC on Base) and `"autoExecute": true`. That is one owner card. A duty wallet is
new to Hyperliquid, so its first acp deposit loses about 1.2 USDC (bridge plus a likely
first-send fee): size the card at least the bets + 1.5, never under 5.5, and tell the owner that cost
in the same message you propose the duty ("about $1.2 of the first deposit goes to Hyperliquid and
bridge fees, so about $4.3 of $5.5 arrives"). The duty's deposit step (SKILL.md step 2, `acp trade … --chain-out 1337`) runs
in the duty's session, so it pulls the duty wallet's USDC from whatever chain holds it (Base
here) into the duty wallet's own Hyperliquid account. No Arbitrum funding is needed.

**Without acp (`command -v acp` is empty):** the fallback `deposit.mjs` only moves native USDC
on Arbitrum One (chain 42161), and the built-in card funds Base. So:

1. Create the wallet: `bevo-wallet create --chain ethereum --label <duty name>` (no card).
2. Fund it on Arbitrum: `bevo-wallet fund --wallet <label> --amount <usd> --token usdc
   --chain-id 42161` with at least 5 USDC plus the bets plus 0.5 USDC for the deposit's gas.
   One owner card.
3. Wait until `bevo-wallet list --fresh` shows the USDC on Arbitrum. A lost answer is checked
   with `bevo-read request <key>`, never by funding again.
4. File the duty bound to it: `"wallet": "<label>"`, `"autoExecute": true`, no `fundUsdc`. A
   wallet holding money files a **bind card**; the duty is held until the owner approves it.

Tell the owner which cards they will see before the first one.

## Calling commands from a duty

Every figure the scripts print in `--json` (sizes, prices, fees, `filledShares`, balances) is a
JSON number or `null`, never text. A duty still `float()`s a figure before comparing it, and its
closing note counts fills from `account.mjs` (or a ledger saved in `bevo.state` before each
order), never from a run's own locals, which a crash loses.

A duty calls every command by its bare name (`["acp", "trade", ...]`, `bevo-wallet`, `node`),
never by an absolute path: the duty's own launchers on its PATH carry its session and wallet,
so an absolute path would run without them (the wrong wallet, or no session at all). The script
after `node` keeps its full path (`<skills dir>/outcome-xyz/scripts/place_bet.mjs`).

A duty runs these scripts and `acp` the way the duty-code skill shows and reads the answer from
the result it gives back; it never parses either output by hand. `acp ... --json` puts `code` at
the top and `error` is a sentence, while these scripts nest `error: {code, message, hint}`.

## Reading a bet's result

A duty bets with `bet.mjs` (the `outcome-bet` template does exactly this). Its fields are in
`references/commands.md`; never guess one (`filledSize`, `filled`, `avgPrice` do not exist).

- `status: done` and `orderStatus: "filled"`: it bought `filledShares` at `price`. Save it in
  `bevo.state` and call `bevo.done(...)` in the same run; later ticks read `bevo.state` first.
- `depositing`, `pending_owner_signature`, `in_progress`: run it again next tick with the SAME
  key.
- `NOT_FILLED`: nothing bought; the next try is a new key.
- `ok` is None (timeout, no JSON) or `ORDER_UNKNOWN`: it may have filled. Run it again under
  the SAME key: `already_placed` with `heldShares` says what the account holds.

## Which wallet a run uses

Every script prints `walletScope`. Before the first money step of a duty, read it: `duty` is
the duty's own wallet; `main` means the duty is trading the owner's main wallet. In that case
say so in the duty's first note so the owner sees which wallet it uses. Do not refuse: the
container decides the wallet, the skill only reports it.

## Waiting for a deposit

Deposit once. Save the idempotency key in the duty's state before sending, then only read the
venue status (`status.mjs --need <next step's amount>`) until it no longer says `needs_deposit`,
and continue. Never deposit again: bridge and first-send fees mean the full amount sent never
arrives. If unsure whether the deposit landed, wait and read; never resend with a new key or a
new amount.

## Picking the market

Pick the market in chat, before filing: `markets.mjs --query ...`, then `markets.mjs --id <id>`
for its book, and confirm it with the owner. The duty gets that one market id as a param and reads
only it (`markets.mjs --id <id>`). A duty never scans a list of markets at run time: each read is a
Hyperliquid request, and a 15-market scan per tick hits the 429 rate limit. Scan in the duty only
when the owner asked it to choose by a rule over time ("the first BTC market under 0.4").

## Each tick

A buy: `bet.mjs` (it checks status itself). A sell, a resting order or a cancel:
`status.mjs`, then `place_bet.mjs` or `cancel.mjs` as the owner instructed. Each takes the
tick's slot key as `--idempotency-key` (a re-fire is then `KEY_REUSED` / `alreadyDone` /
`already_placed`, never a second order).

## Errand order

deposit → key → spot → orders → withdraw → retire.

## Close sweep (in the duty's own session, BEFORE it is deleted)

1. `cancel.mjs --all`.
2. Sell open positions at the best bid with `--tif FAK` (no bid: leave them to settle).
3. `ensure_perps.mjs --amount <what will be withdrawn>`.
4. `withdraw.mjs --all` (or acp's move out of Hyperliquid, see `deposit.md`), then `status.mjs`
   until the USDC shows.
5. `revoke_agent.mjs`.

Deleting the duty then returns the wallet's balance to the owner's main wallet.

## Teardown rule

`scripts/venue.mjs` (precheck / withdraw) runs when a duty wallet is closed: it cancels open orders and sells each bet within 10% of fair value (or $1 below it for the whole position) with a bounded limit order; any other bet is kept as `price_too_far` or `no_counterparty`. The cash stays in the Hyperliquid account for the Butler's own sweep. Under `--idempotency-key <key>` each sell's client id comes from the key, the coin, the size still held and an attempt number: a re-run under the same key re-reads the bets and sells whatever is still held (a partly filled or unfilled remainder gets a fresh id), and never re-sends an order that already filled. The answer carries `empty` (true only when nothing is kept or pending), `withdrawalSent: 0` (this venue never transfers) and `holdUntil` (unix seconds: the latest future expiry among kept bets that have not expired, never with `empty: true`).
