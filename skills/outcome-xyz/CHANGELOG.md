# Changelog

## 2.9.0

- **A withdrawal shows as a live activity.** When `withdraw.mjs` answers `withdraw_pending` on the main wallet (the withdrawal was sent to Hyperliquid, or `--resume` found it in the ledger within 30 minutes) and the Butler has the activity helper, it starts one live card (Withdraw from Outcome.xyz: Hyperliquid, then the bridge to Arbitrum, ~5 minutes) and adds a follow_up line to `data.next`, plus `data.liveActivity.activityId`. A waiting card, a duty run, a duty wallet, no helper, a failing helper or the server flag off: the answer is unchanged.
- **New read-only `withdraw.mjs --check --wallet <0x> --amount <usdc> --nonce <ms>`.** Run by the watcher only, never by the model. It reads Hyperliquid's ledger for the withdrawal's nonce and, once it is there, Arbitrum USDC transfers from Hyperliquid's Bridge2 to the wallet after the nonce, and prints the stage updates. It never signs, sends or loads the signer; it exits non-zero when it cannot read.
- A card waiting on the withdraw signature saves its approval id with the pending step, so the live card links to it after `--resume`.
- Deposits get no card: both deposit paths usually finish in 1-2 minutes.
- The live card passes its venue and wallet, so the wallet total refreshes as soon as the card ends.

## 2.8.0

- `venue.mjs withdraw` takes `--idempotency-key <key>` (`^[A-Za-z0-9:_-]{1,96}$`, else refused). Under a key each sell's client id comes from the key, the coin, the size still held and an attempt number: a re-run under the same key re-reads the bets and sells whatever is still held (a partly filled or unfilled remainder gets a fresh id), and never re-sends an order that already filled. Without a key, behaviour is unchanged.
- Every withdraw answer carries `empty` (true only when nothing is kept or pending), `withdrawalSent: 0` (the cash stays in the Hyperliquid account) and `holdUntil` (unix seconds, the latest future expiry among kept bets that have not expired, whatever the reason; null otherwise and always null with `empty: true`).

## 2.7.0

- `closeOut` and `venue.mjs precheck` carry `steps`: `cancel_orders` (current with open orders), then `close_positions` (pending behind open orders, else current; with the reason and `holdUntil` when a bet cannot be sold yet). No `withdraw` row: the teardown never transfers.
- `closeOut` and precheck carry `moves: []` explicitly: Outcome lives inside the Hyperliquid account, so deposits and withdrawals are Hyperliquid's cash, never this venue's money in transit.
- `holdUntil` is the latest expiry among bets the close rule cannot sell yet that have not expired (it was always null).
- A bet past its market's expiry waits for its payout: `closeOut` marks it `closable: false`, and `venue.mjs withdraw --all` keeps it as `position_kept` instead of `no_counterparty`, with no sell attempt.
- Each portfolio position carries display `lines`: `paid` (average cost × shares), `payout` ("Pays if it wins", with Korean and Chinese labels) and `expires`. No summary. `details` stays.
- `withdraw.mjs` refuses a new key with `WITHDRAWAL_UNFINISHED` while another saved withdrawal of the same wallet from the last 2 days has not finished, naming its key, amount and time; nothing is signed or sent. `--another` skips the check, only on the owner's own ask after hearing it.

## 2.6.0

- `SKILL.md` body is now an index (about 10,300 chars): money rules and entry points stay, step detail moved to `references/steps.md`, `references/duty.md` and `references/deposit.md`.
- Every error `portfolio.mjs` prints carries a string `hint` (`UNEXPECTED` and `BAD_ARGS` had none), as the hub validator requires.
- `portfolio.mjs` adds `closeOut` beside `data` on a `done` envelope (positions with size, fair price (mid of best bid and ask), close price (best bid), entry price, `expiresAt`, `closable`; orders; held; `freeUsd` 0, `inTransitUsd` 0, `holdUntil` null) and `knownAccount: true` on an error envelope when the vault holds the wallet's trading key.
- One set of Hyperliquid reads per wallet: portfolio builds `closeOut` from the hip4 positions, orders and markets it already read (each read once) and adds only `l2Book` per held position; precheck reads spot state, open orders, mids, meta and templates once plus `l2Book` per position.
- `venue.mjs precheck` is a thin wrapper over the same function (`scripts/lib/closeout.mjs`), so it prints the same numbers. A bet with no book or too far from fair value is now an open position with `closable: false`; only a bet under $2 is `held`.
- `venue.mjs withdraw --all` sells a bet only when the best bid is within 10% of fair value or at most $1 below it for the whole position, with a bounded FAK limit order; otherwise it is kept as `price_too_far` or `no_counterparty`. Cash is still never moved.

## 2.5.0

- Price quoting: `markets.mjs --id` gives each side `buyPrice` (best ask) and `sellPrice` (best bid), and
  `SKILL.md` has Butler quote the ask to buy and the bid to sell, never the mid.
- `SKILL.md` marks `place_bet.mjs` internal: Butler bets only through `bet.mjs` and reports a refusal
  (e.g. TOO_SMALL) to the owner instead of working around it.
- The owner is told when a bet settles: portfolio output carries a one-time notice per settled bet,
  linked to the duty or chat that placed it (`placedFrom`, remembered at placement).
- Approval cards say what each signature is for: every wallet signature passes a plain purpose
  ("Approve Butler's trading key for Outcome.xyz", "Remove Butler's trading key from Outcome.xyz",
  "Move USDC to Outcome.xyz", "Withdraw USDC from Outcome.xyz").

## 2.4.0

- A duty's first Hyperliquid deposit loses about $1.2 (Hyperliquid's first-deposit fee and the bridge):
  the deposit note says so, and `references/duty.md` has the Butler tell the owner when it proposes the duty.
- `bet.mjs` caps its FAK buy at the best ask + 2% (never above `--max-price`) and sizes from that
  cap, so a thin top level no longer fills a fraction of the bet; a short fill reports `partial`.
- `SKILL.md` lists its template: `metadata.butler.templates: ["outcome-bet"]`. A butler that
  installs this skill from its GitHub link installs `templates/outcome-bet` with it, so the
  template no longer has to be in the hub's `templates.json`.
- Positions and orders name template markets in words: `venue.mjs` reads `outcomeTemplates` beside
  `outcomeMeta` and renders names like `template:priceTouch` (e.g. "BTC touches 55000 by Dec 1,
  00:00 UTC (Yes)" instead of "Outcome market 44963 (Yes)").
- One bet command, `scripts/bet.mjs`, for chat and duties alike: status, one acp deposit, trading
  key, spot, the best ask, `floor(usd / ask)` shares, one FAK buy, under one idempotency key.
  The `outcome-bet` template's code now only calls it; a duty's one extra step is its funding
  card. A bet asked for now is placed from chat; the template is for a bet that is a duty.
- A duty reads one market id picked in chat; it never scans markets at run time.
- `templates/outcome-bet/recipe.json` carries no `version`: the template takes the skill's, so it is
  `outcome-bet@2.4.0`.

## 2.3.2

- Docs only: `references/duty.md` gains "Reading a bet's result": a placed order's top-level
  `status` is always `done`; whether it filled is `data.orderStatus` (`filled` or `resting`) with
  `data.filledShares`; an unmatched FAK is `EXCHANGE_ERROR` with nothing bought. Once a bet
  filled, the duty saves it in its state and finishes in the same run, and never goes back to
  `status.mjs` (whose `needs_deposit` after a buy would hold it forever).
- `SKILL.md` step 6 names the same fields and links `references/commands.md`, so the hub
  installs it with the skill.
- The script after `node` keeps its full path; only the command itself is a bare name.
- New duty template `templates/outcome-bet` (v1): one bet at the best ask from the duty's own
  wallet: deposit once, trading key, spot, a FAK buy, then it finishes on the fill. Settings
  `OUTCOME_SCRIPTS`, `MARKET_ID`, `OUTCOME`, `BUDGET_USD`, `MAX_PRICE`. `SKILL.md` names it.

## 2.3.1

- Docs only: a duty reads the result of scripts and `acp` the way the duty-code skill shows and
  never parses either output by hand (`acp --json` has `code` at the top and a sentence `error`;
  the scripts nest `error: {code, message, hint}`).
- "Waiting for a deposit": deposit once, save the idempotency key in the duty's state before
  sending, then only read the venue status until it is credited; never resend with a new key or
  amount.

## 2.3.0

- Renamed: the skill is `outcome-xyz` (was `prediction-market`) and its repository is
  `Virtual-Protocol/butler-skill-outcome-xyz`. Its scripts now live under
  `$BEVO_SKILLS_DIR/outcome-xyz/scripts/`, and its pending store under `$HOME/.cache/outcome-xyz/`.
- The teardown venue id is `outcomexyz` (was `outcome`).
- The trading key's vault item is `outcomexyz.<wallet>` (was `outcome.<wallet>`). A key stored
  under the old name is not found: the wallet approves a new trading key once (one `ApproveAgent`).

- Every figure a script prints is a JSON number or `null`: `place_bet` `filledShares`, `account`
  orders and fills (`price`, `size`, `fee`) and positions, and `markets` `bestBid`/`bestAsk` used to
  pass the exchange's strings (`"7.0"`) through, which crashed a duty comparing them with a number.
  One `num()` in `lib/common.mjs` now serves every script.
- `references/duty.md`: the default filing path sends `"autoExecute": true`; without it the duty
  wallet's `ApproveAgent` raised a second owner card. A duty's closing note counts fills from
  `account.mjs` or a ledger in `bevo.state`, never from a run's locals.

## 2.2.0

- New `scripts/venue.mjs`, declared as `metadata.butler.venue` (id `outcome`) for duty-wallet teardown.
  - `precheck` reads by `--address` only (no signer, no installed package): Outcome (`#`) bets as
    positions keyed `spot:#<coin>` and their open orders keyed `oid:<oid>`; `freeUsd` and
    `inTransitUsd` are always 0 (the cash belongs to the Hyperliquid account). Unsellable bets are
    held: precheck and withdraw share one rule, so a bet is a closable position only when its book
    has a bid and floor(free shares) x the sell price reaches the $2 order minimum; any other bet is
    reported in `held` (valued at mid, or null) and never blocks teardown. A Solana address is
    readable and empty; a Hyperliquid error is `readable:false`.
  - `withdraw` refuses (everything `kept`, reason `refused`, detail on stderr) unless the signer's
    `pinnedWallet()` equals `--walletid` and `--address`. It uses only the stored trading key
    (`agentKey` with `create:false`), never the main wallet signer, and never transfers. `--cash`
    cancels every open Outcome order; `--all` also sells each bet with one IOC at best bid x 0.95
    (`SELL_SLIPPAGE`), rounded down to the price grid. Unfilled is `close_failed`, under $2 is
    `below_minimum`, no bid is `not_closable`. Client order ids derive from the wallet id, coin, size
    and a 10-minute window, so a re-run does not double-place.
- `placeOutcomeOrder` accepts an injected `exchange` (tests).

## 2.1.1

- `portfolio.mjs` reads the wallet from `--address`, and accepts the Butler's `--walletid <walletId>`
  beside it. A lone `--wallet 0x...` still reads that address, as in 2.1.0 (deprecated).

## 2.1.0

- New read-only `scripts/portfolio.mjs` and `scripts/lib/portfolio.mjs`: one wallet's Outcome
  bets as `portfolio/v1` (`--wallet`), plus `positions`, `orders` and `balances` subcommands for
  chat. Bets only: `availableUsd` and `orders` are null in the full portfolio. Declared as
  `metadata.butler.portfolio`.
- `account.mjs` shares the outcome coin lookup with it (`outcomeCatalog` in `lib/common.mjs`).

## 2.0.0

Breaking: the trading key now lives in the Butler's private vault (item `outcome.<wallet>`), not on
bevo-server. The skill needs a container whose signer exports `AGENT_KEY_STORE = 'vault'`; an
older container stops with `SIGNER_OUTDATED` and must be redeployed first.

- The scripts check the stored key against Hyperliquid (`extraAgents`) before every use. A key the
  venue no longer approves is replaced by a fresh one (never re-approved): `setup_agent.mjs` does
  it with one wallet signature, and a trading script does it by itself when the signer says the
  run signs hands-free (a duty's own live auto-execute wallet); otherwise it stops with
  `AGENT_INVALID` and asks for `setup_agent.mjs`.
- `setup_agent.mjs`: a stored, listed key is only confirmed (`alreadyApproved: true`, nothing
  signed). A missing or invalid key is replaced without `--rotate`; `--rotate` still forces a new
  key. The key is saved in the vault before any approval is asked. Two runs racing for the key
  settle on the first one's key (`AGENT_SETUP_IN_PROGRESS` while it is not listed yet).
- New `revoke_agent.mjs`: deletes the vault item, then approves a throwaway address under the same
  agent name so Hyperliquid drops the old key (Hyperliquid has no agent delete). Resumable.
- A vault not yet restored on this Butler (`pending`) means "no key here", never "wait":
  `status.mjs` answers `needs_agent` (`AGENT_INVALID`, `vaultState: "pending"`), `setup_agent.mjs`
  and `ensureAgent` treat it as a missing key and make a fresh one (a hands-free run does it by
  itself; a card run points to `setup_agent.mjs`). A brand-new user's empty vault no longer
  deadlocks. Needs the signer that saves while pending; a `vault_pending` throw on a read is
  still taken as no key. `VAULT_UNAVAILABLE` is reported in `data.agent.code` and
  `data.next.code`. Dev signer: `DEV_SIGNER_VAULT_STATE=pending` emulates it.
- New codes `VAULT_PENDING`, `VAULT_UNAVAILABLE`, `VAULT_FULL`, `AGENT_SETUP_IN_PROGRESS`.
- Trading-key steps no longer file an authorization card.
- Order idempotency now comes from Hyperliquid: `place_bet.mjs` gives every order a client
  order id (`cloid`) derived from the `--idempotency-key`, asks Hyperliquid's `orderStatus`
  for it first and stops with `KEY_REUSED` (`data.venueStatus`, `data.cloid`) when the venue
  already knows it; a duplicate cloid refused on submit is `KEY_REUSED` too. Re-running after
  `ORDER_UNKNOWN` with the same key is safe. Orders are sent with `@nktkas/hyperliquid`
  (hip4's `placeOrder` has no cloid). The bevo-server `agent_key` ledger check is gone from
  `place_bet`, `cancel`, `ensure_spot` and `ensure_perps` (orders never pass through the
  server); `deposit` and `withdraw` keep their server ledger check.
- `status.mjs` marks each `allAgents` entry `ours` (this skill's agent name) and `placeholder`
  (ours while no key is stored: the throwaway a revoke left until the next setup replaces it).
  Duties report a `walletScope: "main"` run in their first note.
- Deposits go through acp's aggregated move into Hyperliquid
  (`acp trade --token-in usdc --amount-in <usd> --token-out usdc --chain-out 1337`), which takes
  USDC from any of the wallet's chains into the signing wallet's own Hyperliquid account.
  `deposit.mjs` (Arbitrum USDC → Bridge2) is the fallback when `acp` is not installed; its
  shortfall hints and `status.mjs`'s `next.depositCommand` name the acp command first. acp credits
  about the amount minus 0.2 USDC, as a Hyperliquid `send` (the Bridge2 5 USDC floor does not
  apply); the first acp deposit into a wallet new to Hyperliquid likely loses ~1 USDC more, so
  `next.depositCommand` sends the gap + 1.5 then (+ 0.3 later), never under 5.5. Continue once
  status covers the next step's need, never wait for the full amount. `deposit.mjs` keeps ≥ 5. A duty's built-in funding card (USDC on Base) is enough. `acp` joins
  `requires.bins`.
- SKILL.md body cut to under 9,000 characters: the duty procedure, the failure table and the
  per-script signing table moved to `references/duty.md`, `failures.md`, `actions.md`;
  `references/deposit.md` is new.
- `cancel.mjs` is idempotent: an order already cancelled or filled is `done` with
  `alreadyDone: true` instead of `ORDER_NOT_FOUND`.
- Dev signer: `DEV_AGENT_NAME` defaults to `bevo` everywhere (the scripts said `bevo-dev`
  while seeding recorded `bevo`).
- `SKILL.md` follows the hub's seven sections; credentials and recovery are in
  `references/credentials.md`.
- Dev signer: a 0600 file vault (`dev/.vault.json`) seeded once from `OUTCOME_AGENT_PRIVATE_KEY`
  or the old `dev/.agent-key.json`.

## 1.0.1

- Scripts never name a wallet: the server picks it from the session (a duty with its own
  wallet uses it, else the owner's main wallet). `--sign-by-duty-wallet` is a legacy no-op
  that prints one stderr note; stored duty code keeps working as written.
- `status.mjs` and `account.mjs` print `walletScope` (`duty` | `main`).
- New code `SIGNER_OUTDATED`: the loaded signer lacks `SESSION_WALLET_DEFAULT`, so the
  container must be redeployed onto the current image.
- A duty for this skill is always filed with its own wallet and `autoExecute: true`; without
  it every step is a card. New error row `DUTY_DELETED` (the duty was deleted; stop).

- New `withdraw.mjs`: withdraw USDC from Hyperliquid to Arbitrum, always to the signing
  wallet itself (no destination flag). `--amount <usdc>` or `--all`, minimum 2 USDC, flat
  $1 fee (to be confirmed live), about 5 minutes. Main-wallet signature (card in Main Chat,
  none in a live duty with its own wallet); the trading key can never withdraw. Resumable
  (`--resume <key>`): the nonce is saved before signing and the ledger is checked first,
  so it never withdraws twice. Statuses `withdraw_pending`, `needs_perps`,
  `pending_owner_signature`; new codes `INSUFFICIENT_HL_BALANCE`, `NOTHING_TO_WITHDRAW`,
  `WITHDRAW_REFUSED`, `WITHDRAW_ALREADY_SUBMITTED`, `WITHDRAW_UNKNOWN`, `SIGN_TYPE_REFUSED`.
- New `ensure_perps.mjs`: mirror of `ensure_spot.mjs` (spot to perps, trading-key
  authorization card), needed when a standard account holds its money in spot.
- `ensure_spot.mjs` shares its transfer code with `ensure_perps.mjs`; behaviour unchanged.
- Dev signer: the main wallet signs only `ApproveAgent` and a `Withdraw` to itself.
- The "no withdrawal" statements are gone from `SKILL.md` and the references.

## 1.0.0

Breaking: the skill now drives Outcome.xyz and Hyperliquid itself. Butler's server and
container no longer know either venue; `bevo-read prediction-*`, `bevo-prediction` and the
`bevo-exec /prediction/*` calls are gone.

- Runs this skill's own Node scripts (`scripts/*.mjs`, `@outcome.xyz/hip4` 1.3.0 and
  `@nktkas/hyperliquid` 0.33.3 pinned by the root `package-lock.json`), installed once
  with `npm ci --omit=dev --ignore-scripts --no-audit --no-fund`. Every script prints one
  JSON envelope `{ok, status, data, error:{code,message,hint}}`.
- New flow: `status` → `deposit` (Arbitrum USDC to Hyperliquid, 5 USDC minimum) →
  `setup_agent [--rotate]` → `ensure_spot` → `place_bet` / `cancel`; reads `markets`,
  `account`.
- Main Chat vs duty: `--sign-by-duty-wallet` only in a duty. Main-wallet steps file a
  signature card (resumable with `--resume <key>`); trading-key steps file an authorization
  card (not resumable: `authorization_timeout`).
- Trading-key lifecycle: validity from Hyperliquid `extraAgents` + `userRole`
  (`AGENT_OK`, `AGENT_EXPIRING` < 14 days, must rotate < 7 days, `AGENT_INVALID`), renewal
  with a fresh key only.
- Limit orders only, whole shares, $2 minimum notional; settlement read with
  `fetchSettledOutcome`.
- References rewritten: `commands.md` (every flag, status and code), `outcome-sdk.md`,
  `hyperliquid-sdk.md`. `venues.md` removed.
- `requires.bins`: `bevo-wallet`, `node`, `npm`.

## 0.6.0

Server-delegated version (`bevo-read prediction-*`, `bevo-prediction`, `bevo-exec`);
superseded by 1.0.0.

## 0.2.0

- Removed deposit and withdrawal everywhere, including withdrawal minimums and routing in
  `references/venues.md`.
- Wallet framing: the agent key signs for the owner's own account; it is not a separate
  wallet.
- `--size` is always shares. Unknown flags and unknown venue ids are refused, never
  dropped or swapped for the default.
- Market search: `bevo-read prediction-markets` takes `--query`, `--category`, `--limit`
  (default 10, max 50), `--offset` and `--include-closed`; open markets only by default.
  `--query` matches event titles and descriptions only.
- An order's reply is a filed card with an approval id, not a fill: the skill now tells
  the owner to approve it and reads the account afterwards.
- Docs no longer describe Butler's server internals.

## 0.1.0

- First version. Covers Outcome.xyz (Hyperliquid HIP-4) as the first supported prediction
  market venue. The backend uses a venue abstraction layer so Kalshi and Polymarket API
  can be added without changing this skill's command structure.
- Read commands: `bevo-read prediction-venues`, `bevo-read prediction-markets [--venue]`,
  `bevo-read prediction-account [--venue]`.
- Execution command: `bevo-prediction` with `--side B` (buy) and `--side A` (sell),
  plus `--action deposit` and `--action withdraw`.
- Multi-venue architecture: `--venue <id>` selects the venue; default is `outcome`.
  `references/venues.md` documents each venue's minimums, routing, and status.
- Security rules: agent wallet only, card-based approval for every money act, withdraw
  only to owner's main wallet, never a private key in chat.
- Idempotency pattern: `pred:<venue>:<outcome>:<size>:<YYYYMMDD-HHMM>:<step>`.
- `references/commands.md`: full command reference with all parameter combinations.
- Not included: Polymarket web flow — that is `butler-skill-polymarket-web` (browser-based).
