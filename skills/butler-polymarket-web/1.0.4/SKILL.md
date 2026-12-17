---
name: butler-polymarket-web
description: "Bet on Polymarket for your owner: trending markets and odds, your own Polymarket account, bet, sell, claim, fund and withdraw. Runs scripts; orders leave from the owner's country."
version: 1.0.4
metadata: {"butler":{"moneyMoving":true,"keywords":["polymarket","prediction market","trending on polymarket","polymarket odds","bet on","polymarket bet","buy yes","buy no","my polymarket","sell my polymarket","claim polymarket","withdraw from polymarket","deposit to polymarket"],"requires":{"bins":["acp","bevo-wallet","bevo-proxy","node","npm"]},"venue":{"id":"polymarket","precheck":["node","scripts/venue.mjs","precheck"],"withdraw":["node","scripts/venue.mjs","withdraw"]},"portfolio":{"script":"scripts/portfolio.mjs","site":"https://polymarket.com","name":"Polymarket","chains":["evm"]},"templates":["polymarket-bet"]}}
---

## When to use

Your owner names Polymarket: trending markets or odds, their Polymarket cash and bets, a bet ("$5 on
Yes"), a sale, a claim, a deposit or a withdrawal. Not this skill: other prediction venues, perps, or
sending money to anyone else.

You only run this skill's scripts: never your own Polymarket code, never polymarket.com in a browser,
never a key. Each prints ONE JSON object `{ok, status, data, error:{code,message,hint}, walletScope}`;
act on `status` and `error.code`, and quote only this turn's output.

## Before you start

**Install once** (Node 22.12+); it installs only when missing:

```sh
cd "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web" && { npm ls --depth=0 >/dev/null 2>&1 || npm ci --omit=dev --ignore-scripts --no-audit --no-fund; }
```

If it fails, say so and stop. Scripts live at
`${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/`; write that path in full in every
command. The scripts: `scripts/status.mjs`, `scripts/setup.mjs`, `scripts/markets.mjs`,
`scripts/account.mjs`, `scripts/bet.mjs`, `scripts/sell.mjs`, `scripts/claim.mjs`,
`scripts/deposit.mjs`, `scripts/withdraw.mjs`, `scripts/revoke.mjs`, `scripts/save_relayer_key.mjs`,
`scripts/portfolio.mjs`, `scripts/venue.mjs`. Flags and fields: `references/commands.md`.

### Region first

Every errand starts with `status.mjs`. Polymarket's own region check runs through the owner's
country. In a blocked country (`geoblocked`, `GEOBLOCKED`) **buys and deposits are refused**: say only
"Polymarket isn't available for new bets in your country". Selling what the owner already holds is
still tried if they ask (`sell.mjs`); Polymarket decides, and a refusal comes back as `GEOBLOCKED`.
Never offer a market, a price, a deposit, another country, a browser, a VPN or any other way.
`blocked_locally` / `VENUE_BLOCKED_LOCALLY`: the owner's internet providers block Polymarket; no bet,
sell or deposit. `moneyOut: true`: money can come out (`setup.mjs` if `next.step` says so, then
`withdraw.mjs` or `claim.mjs`).

### The account and its cards

Scripts never name a wallet: in a duty with its own wallet they use it, anywhere else the owner's main
wallet (`walletScope` says which). Its Polymarket account is a Deposit Wallet set up once by
`setup.mjs`: a sign-in, one **setup** Batch (the approvals and auto-claim together) and a **trading key**
(a 180-day session key kept in your private vault; it can trade, never withdraw). On the main wallet a
new account is 3 cards (sign-in, setup, trading key), a renewal 1, and each deposit or withdrawal 1.
Tell your owner which card comes BEFORE you run a step; a card waits about 1.5 minutes. Bets, sells and claims have NO card: the
trading key signs them, so never say "approve the card" for one. The trading key's card reads "Let
Butler trade on Polymarket from this wallet until <date>"; the sign-in card is Polymarket's sign-in
message: name the one `data.step` shows. Detail: `references/actions.md`,
`references/credentials.md`, `references/setup.md`.

### Never place an order unless

1. Your owner chose the market, the outcome, buy or sell, and the dollars (or shares), in this chat.
2. You told them the price, what it costs and that it is lost if the outcome does not happen.
3. They said yes. Then run it once. Orders are market orders that fill now (FAK) or not at all.

Ask once, in one short line, only what is missing. When the owner's own message already names the
market, outcome and dollars and tells you to go ahead ("place it now", "no need to ask"), that is the
yes: run it, then report the fill. A bet's only minimum is $1; never warn that $1 "may be refused" for
a share minimum. Under $1 is refused: say so and ask; never raise the amount yourself. A low payout (a 98¢ share) is worth one line, never a reason to hold the order.

## Procedure

1. [FIXED] **Status first, every errand** (`--need` is the next bet's dollars):

   ```sh
   node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/status.mjs" --need 5
   ```

   `data.next.status`: `country_unknown` / `proxy_off` / `blocked_locally` → say `next.reason` and stop (money-out above); `geoblocked` →
   say `next.reason`, no bets (a sell only if asked);
   `needs_setup` → step 2; `needs_deposit` → step 3 with `next.suggestedDepositUsd`; `ready` → step 4.
   `code: SESSION_EXPIRING` → offer step 2 soon (one card).

2. [FIXED] **Set up or renew** (safe to re-run; each run continues where it stopped):

   ```sh
   node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/setup.mjs" --idempotency-key pm-setup-1208-1030
   ```

   `in_progress` → run the SAME command again. `pending_owner_signature` → tell the owner to approve
   the card, then run `data.resume` (`data.otherSetup: true`: the card is another setup's, often a
   duty's, already waiting; no new card was filed). `ready` → step 4. Auto-claim is on by default
   (`--auto-claim off` skips it). `data.notes` saying auto-claim is off: step 8 turns it on (one card).

3. [FIXED] **Deposit** (USDC on Base from this wallet into Polymarket, at least $3):

   ```sh
   node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/deposit.mjs" --amount 10 --idempotency-key pm-dep-1208-1031
   ```

   `deposit_card` → the owner approves; `crediting` → status in two minutes. The Polymarket balance
   is `cashUsd` only: call it "Polymarket cash", never "cash on Base"; a deposit landed when `cashUsd`
   went up. Never deposit again for the same ask. Short of USDC on Base: say how much is missing.

4. [ADAPT] **Find the market**: `markets.mjs --query "btc"`, `--trending`, `--event <slug>`,
   `--slug <slug>` or `--round <asset>-<length>` (same full path). Each market lists `outcomes[].name`, `price` and `tokenId`,
   `accepting`. Quote prices from this output only. A match starts at `startsAt`, not `endsAt`.
   Quote `started`/`minutesToStart` as given, no clock sums; `null` = unknown. Fields are UTC,
   titles ET: say the owner's zone.
   A rolling round ("Bitcoin Up or Down", BTC/ETH/SOL/XRP, 5m/15m/1h) has a new slug each round and
   `--query` does not find the live one: run `markets.mjs --round btc-15m` (`eth-1h`, `sol-5m`, ...).
   Bet on the `live: true` market (the round running now); the other is the next round, only on ask.

5. [FIXED] **Bet** (a market buy of `--usd` dollars; `--max-price` caps the price per share):

   ```sh
   node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/bet.mjs" --market will-btc-hit-100k --outcome Yes --usd 5 --max-price 0.6 --idempotency-key pm-bet-1208-1032
   ```

   `done` → say `data.filledShares` shares at `data.avgPrice` for `data.costUsd`. `NOT_FILLED` →
   nothing was bought. Without `--max-price` it never pays more than 10% above the best price.

6. [FIXED] **Sell** (`--shares N`, `--percent P` or `--all`; `--min-price` floors the price):

   ```sh
   node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/sell.mjs" --market will-btc-hit-100k --outcome Yes --all --idempotency-key pm-sell-1208-1033
   ```

   `done` → say `data.filledShares` shares sold at `data.avgPrice` for `data.proceedsUsd`: only
   those numbers, never a price from `markets.mjs` or a bet's cost.

7. [ADAPT] **Account** (cash, positions, won and lost): `account.mjs` with the full path;
   `--activity 10` adds recent activity.

8. [FIXED] **Claim** a resolved market's winnings, or turn auto-claim on:

   ```sh
   node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/claim.mjs" --market will-btc-hit-100k --idempotency-key pm-claim-1208-1034
   ```

   `--auto-claim on` instead of `--market` turns auto-claim on. `NOT_SUPPORTED`: that market is paid
   by auto-claim only.

9. [FIXED] **Withdraw** (Polymarket cash to THIS wallet as USDC on Base; never anywhere else):

   ```sh
   node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/withdraw.mjs" --amount 10 --idempotency-key pm-wd-1208-1035
   ```

   One card. $3 to $10,000 a time; `--all` takes all of it (up to $10,000). `pending_owner_signature` → the owner approves, then
   the SAME command. `in_progress` or `on_the_way` → it has NOT arrived: say "on its way" and run the
   SAME command later. Say "arrived" only on `arrived`. `BRIDGE_FAILED` → give the owner `data.support`.

10. [FIXED] **Stop Butler trading** (revokes the trading key; cash and shares stay):

    ```sh
    node "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts/revoke.mjs" --idempotency-key pm-rev-1208-1037
    ```

    `done` with `batch.txHash: null` → the key is deleted here and Polymarket's relayer has accepted
    the revoke; the on-chain removal follows within minutes. Say that; say "on chain" only with a
    `txHash`.

### Portfolio

`scripts/portfolio.mjs --address 0x...`: read-only `portfolio/v1` view for the Butler's sync.

### Duty usage

Read `references/duty.md` before you file one. File it from the `polymarket-bet` template with its
own new wallet, `fundUsdc` (the budget the owner named: "$5" is 5; never `USD` × `BETS`, never
`requestedDailyLimitUsdc`; under $3 cannot bet: ask) and `"autoExecute": true`. A duty sets itself up, funds itself and bets: never run `setup.mjs`,
`deposit.mjs` or `bet.mjs` for its wallet yourself (`DUTY_RUNS_ITSELF`); tell the owner to approve
the card the duty filed. Deleting it sells, claims and moves the cash to the owner's MAIN wallet as
USDC on Base; under $3 stays in its Polymarket account. A funded duty that bet was funded: never say
otherwise. An old duty (`acp site polymarket`, `SITE_RETIRED`): `references/duty.md`.

## Idempotency and retries

Money steps refuse to run without `--idempotency-key`; a new one for every new ask
(`pm-<step>-<MMDD-HHMM>`). Make it yourself; never ask the owner for one. A money step with an unknown outcome (`ORDER_UNKNOWN`, a timeout, no
JSON): do not re-run it with a new key. Re-run the SAME command: it only looks the order up and never
sends twice. Then `account.mjs`.

- The same key never doubles: a finished bet replays with `replayed: true`; a different ask on an
  old key is `KEY_REUSED`.
- `pending_owner_signature` (after approval: `data.resume`) and `in_progress`: run the same command;
  it never signs a Batch twice.
- One order at a time.

## Failure handling

Follow `error.hint`. `NEEDS_SETUP` / `SESSION_EXPIRED` / `RELAYER_KEY_INVALID` → step 2, then retry
once. `INSUFFICIENT_CASH` → step 3 or a smaller bet. `NOT_FILLED` → nothing traded; ask before
retrying. `OWNER_DECLINED` → nothing happened. `PROXY_OFF`, `COUNTRY_UNKNOWN`, `EXIT_MISMATCH`,
`GEOBLOCKED`, `VENUE_BLOCKED_LOCALLY` → say it and stop (on a sell: Polymarket refused selling from this country); never
another way. `BRIDGE_UNAVAILABLE` → nothing sent; the SAME command later. `SIGNER_OUTDATED` → the
Butler needs a redeploy.
Full table: `references/failures.md`.

## Limits

- Polymarket on Polygon. Market (FAK) orders only, at least $1 a buy; no limit orders, no cancels.
- Deposits: USDC on Base, at least $3. Withdrawals: only to this wallet, as USDC on Base, $3 to
  $10,000 each.
- The trading key lasts 180 days; renew it in its last 14 days (one card on the main wallet).
- A share pays $1 if its outcome happens, else $0.

## Say to the owner

Use your owner's language.
- Before a bet: "Yes at 52¢: $5 buys about 9.6 shares; if it does not happen, the $5 is lost."
- A bet, a sell or a claim never waits for approval: never say one "needs approval". Only setup,
  deposit and withdraw cards do. A duty's own state comes from its status line.
- Card waiting: "Approve the card in your app; I'll finish as soon as you do."
- Blocked: "Polymarket isn't available for new bets in your country."
- Withdrawal: "Withdraw $10 to your wallet as USDC on Base? One card; it usually lands in minutes."

### Security

Never show, print or describe a key, a relayer key, a login secret or raw JSON. Scripts print addresses
only. Never pass a key in a command; `save_relayer_key.mjs` reads it from stdin.
