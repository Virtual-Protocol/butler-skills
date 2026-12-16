# Commands

Every script lives in `${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/`. Each prints ONE
JSON object on stdout: `{ok, status, data, error: {code, message, hint}, idempotencyKey?, walletScope}`.
The exit code is 0 when `ok` is true, 2 for `BAD_ARGS`, else 1. Shared code: `scripts/lib/common.mjs`
(envelope, args, cache), `scripts/lib/pm.mjs` (Polymarket calls and encoders), `scripts/lib/vault.mjs`,
`scripts/lib/batch.mjs` (wallet Batches), `scripts/lib/order.mjs`,
`scripts/lib/portfolio.mjs`, `scripts/lib/venue.mjs`.

## status.mjs `[--need USD]`

Reads; signs nothing. Region first (through the owner's country), then the account, the vault (names
only), approvals, auto-claim and cash. `status` equals `data.next.status`:

| `next.status` | Meaning |
| --- | --- |
| `country_unknown`, `proxy_off` | stop; say `next.reason` |
| `geoblocked` | no bets or deposits; the account is still read, and `next.canSell` says a sell may be tried |
| `blocked_locally` | the owner's internet providers block Polymarket; no bet, sell or deposit. `next.moneyOut` true: money already there can come out; `next.step` is `setup` (sign-in key or account missing) or `withdraw` (then `withdraw.mjs` or `claim.mjs`). `moneyOut` false: nothing can move; say the money is safe. `cashUsd` is still read |
| `needs_setup` | `next.step`: `relayer_key` (sign-in), `account`, `approvals`, `session_key`, `clob`; `next.card` says whether a card comes |
| `needs_deposit` | `next.suggestedDepositUsd` (at least 3) |
| `ready` | `next.code: SESSION_EXPIRING` when the trading key has under 14 days; `next.notes` (auto-claim off) |

`data`: `wallet`, `depositWallet`, `region.country`, `account {deployed, approvals, autoClaim}`,
`trading {relayerKey, sessionKey, clobLogin, sessionValidUntil, daysLeft, verified}`, `cashUsd`
(the Polymarket cash: pUSD inside the Polymarket account, the only Polymarket balance).

## setup.mjs `--idempotency-key K [--auto-claim on|off] [--rotate]`

Steps, each skipped when already done: sign-in (Polymarket's own sign-in message, signed by the wallet)
and a relayer key; the account (Deposit Wallet); one setup Batch (approvals and auto-claim; `data.step`
`approvals`); the trading key (a session key, granted for 180 days); the trading login (made by the
session key itself, no card). On the main wallet a new account is 3 cards, a renewal 1. When only
auto-claim is missing, the main wallet gets `data.notes` and no card. `in_progress` with
`data.step`: run the same command again. `pending_owner_signature`: approve, then `data.resume`.
`ready`: `data.sessionValidUntil`. `ready_money_out`: the owner's internet providers block Polymarket, so only the sign-in key and the account were done (no approvals, trading key or trading login); next is `withdraw.mjs` or `claim.mjs`. With no money-out fallback, setup stops with `VENUE_BLOCKED_LOCALLY`. `--rotate` makes a new trading key.

## markets.mjs `[--query TEXT | --slug SLUG | --event SLUG | --round ROUND | --trending] [--limit N]`

Public reads. Each market: `slug`, `question`, `option`, `outcomes[] {name, tokenId, price}`,
`negRisk`, `tickSize`, `accepting`, `closed`, `startsAt` (UTC, when the game starts: Polymarket's
`gameStartTime`, else `eventStartTime`; `null` when it gives none, as for most non-sports markets),
`started` and `minutesToStart` (worked out by the script at run time; negative = minutes since the
start), `endsAt` (UTC, when trading may stop: for a game it can be the kickoff, the scheduled finish
or days later, so it is never the match time), `volume24h`. `--round` is
`btc|eth|sol|xrp` with `-5m|-15m|-1h` (`btc-15m`): the round running now (`live: true`) and the
next one (`live: false`), each with `secondsLeft`. Search (`--query`) does not return the live round. A bet's only minimum is $1:
Polymarket's share minimum is for resting orders, and these orders fill now or not at all.

## account.mjs `[--activity N]`

`cashUsd` (the Polymarket cash), `positionsValueUsd`, `walletPolygonUsdcE` (USDC.e in the wallet itself
on Polygon, outside Polymarket: never the Polymarket balance, never a deposit source), `positions[]`,
`wonUnclaimed[]`, `lostResolved[]`, `activity[]`.

## bet.mjs `(--market SLUG --outcome NAME | --token ID) --usd N [--max-price P] --idempotency-key K`

Region check, cash check, one FAK buy signed by the trading key, sent through the proxy. `data`:
`filledShares`, `avgPrice`, `costUsd`, `orderHash`, `orderStatus`, `limitPrice`, `market`, `outcome`.
Re-run with the same key: `replayed: true`, or a look-up by `orderHash` after an unknown answer.

## sell.mjs `(--market SLUG --outcome NAME | --token ID) (--shares N | --percent P | --all) [--min-price P] --idempotency-key K`

One FAK sell of what the wallet holds. `data.proceedsUsd` instead of `costUsd`. In a blocked country the
sell is still sent (the exit must still be the owner's country); Polymarket decides. Its region refusal
(a 4xx, or an order answer, whose `error`/`errorMsg` says the region is restricted) is `GEOBLOCKED` with
`data.sent: true`, and the same key never sends again.

## claim.mjs `(--market SLUG | --auto-claim on) --idempotency-key K`

`--market`: one redeem Batch for a resolved market (`data.claimed`, `data.expectedUsd`).
`--auto-claim on`: the auto-claim approval. `NOT_RESOLVED`, `NOT_SUPPORTED` (auto-claim only).

## deposit.mjs `--amount USD --idempotency-key K`

At least 3. Gets Polymarket's deposit address for the account, sends that much USDC on Base from the
wallet, then waits up to 90 s for the cash. `deposit_card` (main wallet), `crediting`, `credited`.

## withdraw.mjs `(--amount USD | --all) --idempotency-key K`

Polymarket's bridge pays it out on Base, usually within minutes. $3 to $10,000 (`--all` takes the cash, capped at $10,000: `data.restUsd` and `next` say the rest stays on
Polymarket, for a run with a NEW key). Asks Polymarket's
bridge for this wallet's withdraw address (USDC on Base, paid to the signing wallet itself), saves it in
the vault as `bridge.withdrawAddress`, then one Batch: ONE pUSD transfer to that address. The address is
asked again just before the Batch is sent; if it changed, nothing is sent (`BRIDGE_ADDRESS_CHANGED`). The
wallet's Base USDC is read at that moment too. Only a bridge row created after the Batch was sent counts
for this withdraw; a rise in Base USDC counts as arrived only next to such a row, or when it is 95-101% of
the amount.
The same key never signs twice and never re-reads the amount: a re-run only follows the withdraw.

`withdraw.mjs --check --idempotency-key K` is internal: the live-activity watcher runs it, never the model.
It only reads (the saved Batch, the relayer, the bridge row, the wallet's Base USDC): it never signs and never
sends. It prints ONE JSON object, `{"updates":[...], "expectBy": ISO|null, "final": bool}`, with the whole
known picture each time; it exits non-zero when it cannot read.

| `status` | `data` | Meaning |
| --- | --- | --- |
| `pending_owner_signature` | `amountUsd`, `approvalId` | a card waits; nothing has left Polymarket |
| `in_progress` | `arrived: false`, `batch` | the relayer has it, not confirmed yet |
| `on_the_way` | `arrived: false`, `amountUsd`, `to`, `chain: "base"`, `asset: "USDC"`, `bridge {address, status}`, `polygonTxHash`, `quote?`, `note?`, `support?` | it left Polymarket and has NOT arrived; `bridge.status` is `not_seen`, `DEPOSIT_DETECTED`, `PROCESSING`, `ORIGIN_TX_CONFIRMED` or `SUBMITTED`; after 30 minutes `note: "BRIDGE_DELAYED"` and `support` |
| `arrived` | `arrived: true`, `amountUsd`, `receivedUsd?`, `baseTxHash`, `to`, `chain`, `asset` | the USDC is in the wallet on Base |

`BRIDGE_FAILED` (`ok: false`): `data.bridge.status: "FAILED"` and `data.support`, the bridge provider's
help page. `quote` (`estOutputUsd`, `minReceivedUsd`, `etaSeconds`) is information only.

## revoke.mjs `--idempotency-key K`

Revokes the trading key on chain, then forgets it and the trading login. The relayer key stays.

## save_relayer_key.mjs

Fallback only (`references/setup.md`): reads `{"apiKey","address"}` from stdin, checks it with
Polymarket, saves it. Never pass the key as an argument.

## portfolio.mjs `--address 0x... [--walletid ID]`

`portfolio/v1`, read-only: no signer, no proxy. It reads the Deposit Wallet of that address:
`availableUsd` is its pUSD cash, `valueUsd` is cash plus every open or won position at its mark price;
lost positions are left out. A `done` read also carries `notices` and `awakeUntil` (the Butler's
sync delivers them; you never quote them): one notice per market that settled in the last 14 days,
key `settled:<conditionId hex>`, saying won (paid, or waiting to be claimed), lost, split or both
sides, with the payout. Sources: Polymarket's `REDEEM` activity (a claim, auto-claim included; a $0
claim is a loss) and positions still `redeemable` once their end day has passed. `awakeUntil` is a
day after the latest end day among open bets ending within 30 days, else null.
`status: "not_used"`: the wallet never used Polymarket. Errors:
`RATE_LIMITED`, `VENUE_DOWN`, `UNEXPECTED`, `BAD_ARGS`. The Butler's sync also passes `--walletid`.

## venue.mjs `precheck|withdraw --walletid ID --address 0x... [--all|--cash]`

The Butler's teardown only. Never run it yourself.

## Polymarket calls, and which leave through the proxy

For maintainers. The scripts make every call; the Butler never does.

| Call | Route | Why |
| --- | --- | --- |
| region check `polymarket.com/api/geoblock` | proxy | must be seen from the owner's country |
| CLOB order, look-ups, trading login, session-signer list | proxy | every authenticated or writing CLOB call |
| relayer `/submit`, session-signer grants and revokes, relayer key list and mint | proxy | each owner gets their own exit IP |
| CLOB order book | direct | public read |
| relayer nonce, `/deployed`, transaction status | direct | public reads |
| Gamma markets and sign-in | direct | public; sign-in proven direct in Step 0 |
| Data API positions and activity (v2) | direct | user agent `butler-polymarket/1.0`, never `node` |
| bridge deposit and withdraw addresses, quote, status | direct | public; no builder code |
| Polygon RPC | direct | our own endpoint, never the SDK's default |

There is no direct fallback for any proxy call. A proxy error carries `sent` (`false`, `true` or
`unknown`); after `true` or `unknown` an order is only looked up by its hash, and a Batch is resent only as
the same signed Batch.

Encoders are our own (`scripts/lib/pm.mjs`) on pinned viem. `@polymarket/client` is a dev dependency
only: the tests prove the Batch typed data, the order's typed data, its signature wrapper and the
request headers equal the SDK's byte for byte, and the seven golden Batches in
`test/fixtures/batches.json` (one entry per kind; each prints byte for byte as bevo-server's per-kind file) is the contract with bevo-server's signer rule.
