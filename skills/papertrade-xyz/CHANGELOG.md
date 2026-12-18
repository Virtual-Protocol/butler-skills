# Changelog

## 2.4.1

- **`closeOut` / `precheck` reports `minWithdrawUsd` on below-minimum cash (`key: "dust"`).** Includes the
  activation fee when due so strategy delete can tell the owner how much is stuck and how much to add
  instead of silently abandoning it. PAPER token and deposit-minimum rows do not carry `minWithdrawUsd`.

## 2.4.0

- **A chat deposit shows as a live activity.** The `card` line `deposit` answers is now
  `scripts/deposit.py`: it checks the deposit address is the one Papertrade gave the wallet, runs the
  same `acp trade` (Base to the deposit address on Hyperliquid, 1337), prints what `acp` printed, and
  right after the card is filed starts one live card (the bridge to Hyperliquid, then Papertrade's
  credit) and prints one more JSON line with `liveActivity.activityId` and `next`. With no helper, a
  failing helper, the server flag off, or in a duty, the output is exactly `acp`'s.
- **New read-only `deposit-check`.** Run by the watcher only. It reads Papertrade's cashflows and, while
  the credit is missing after the bridge, the USDC at the deposit address. A credit finishes the card
  with what Papertrade credited; USDC that arrived under the 10 USDC Papertrade credits is `parked`; a
  failed card with no credit fails the bridge `inTransit`. An unanswered read (a Hyperliquid 429 too)
  exits 1, never a failure. It never signs, files a card or writes the transit record.
- **SKILL.md step 3:** with a `liveActivity` line, do the follow_up line ending its `next`.
- The live card passes its venue and wallet, so the wallet total refreshes as soon as the card ends.

## 2.3.0

- **Withdraw takes an idempotency key** (hub standard #144). `venue.py withdraw --idempotency-key <key>`
  (`^[A-Za-z0-9:_-]{1,96}$`, anything else refused) sends each close under `<key>:close:<n>` and each
  withdrawal under `<key>:withdraw:<n>`, and a run again under the same key never sends a close or a
  withdrawal twice (`~/.papertrade/withdraw-keys.json`). Without a key, unchanged.
- **`empty` and `withdrawalSent`** on every withdraw answer: `empty` once no position, free cash or
  incoming deposit remains (dust under the minimum excepted), `withdrawalSent` the USD sent toward the
  wallet, cumulative under a key.

## 2.2.0

- **The skill never holds a key.** Butler's vault makes the session key and signs with it (`vault.mjs`
  `keygen`, `sign`, `dropkey`, which need a Butler whose vault signs: `VAULT_SIGNS`); the helper sees only
  the key's address and signatures, and checks each signature recovers to that address before anything is
  sent. The vault refuses a value carrying a key, so 2.1's `setup` and close-out stopped working on a
  Butler whose vault signs. A key 2.1 kept in the value is lifted into the vault's own keys under the same
  address, so a key the wallet already registered keeps working with no new card. A new key drops any key a
  stopped setup left. The 1.x key file is no longer read.
- **Every movement listed once in `moves`.** `closeOut` and `precheck` list USDC waiting at the deposit
  address (10 USDC or more) as an `in` move with one id from pending to credited, and each withdrawal as an
  `out` move to `hyperliquid-spot` with `maxFeeUsd`; a finished move stays listed 30 minutes, and a credit
  first seen already done is listed delivered. `inTransitUsd` is the sum of the moves not yet delivered.
  `depositTo` names the deposit address on chain 1337. The money is read before the account.
- **`steps`** in `closeOut` and `precheck`: `cancel_orders` (always skipped), `close_positions`, `withdraw`.
- **Under-minimum deposits held.** USDC under 10 at the deposit address is a `held` row, not money in
  transit, so it no longer blocks a delete forever.
- **Entry no longer net of the activation fee.** `freeUsd` is Papertrade's own cash, so `freeUsd` plus the
  positions is the account's value; the fee rides on the withdrawal's move as `maxFeeUsd`. The portfolio's
  `valueUsd` no longer counts USDC waiting at the deposit address: that is a move now, counted once.
- **Unreadable when a move cannot be told.** A withdrawal with no final status after 2 hours, or money that
  left the deposit address and was not credited within 2 hours, makes the venue unreadable, naming the
  amount and time.
- **A withdrawal is never sent twice.** `withdraw` refuses while another withdrawal card waits under a
  different key, or Papertrade lists a withdrawal neither settled nor failed, and names it; `--another`
  sends it anyway once the owner has heard that.
- **`openedAt` and `chain`.** Each portfolio position carries `openedAt` (the "Opened" detail stays), and
  the portfolio carries `chain: "HyperEVM"`.

## 2.1.0

- **SKILL.md is the index.** The step-by-step detail moved to `references/trade.md`, the failure table to `references/failures.md` and the retry rules to `references/retries.md`; the body keeps every money rule and names each reference by trigger.

- **One close-out view, shared by `portfolio` and `precheck`.** `scripts/portfolio.py` adds a top-level
  `closeOut` (`freeUsd`, `inTransitUsd`, `positions` with size, fair price, the book's close price, entry
  price and `closable`, `orders`, `held`, `holdUntil`) to a `done` answer, and `knownAccount: true` to an
  error answer when the skill knows the wallet has an account. `venue.py precheck` is a thin wrapper
  over the same function. A wallet that never used Papertrade is still one or two requests.
- **`withdraw --all` closes at Papertrade's own fill.** Papertrade fills at Hyperliquid's mid with no price
  bound, so the close price is the mid; a position is kept only as `no_counterparty` when Hyperliquid has
  no two-sided quote (or `price_too_far` past 10% / $1). The cash is withdrawn once, only after every
  position is closed; until then it is reported as pending.

- **A wallet that never used Papertrade is checked in two requests, not 21.** `venue.py precheck` and
  `portfolio.py` first read the account's cashflows and its Exchange balance; with neither, and no deposit
  address handed out by this skill (`account`, `deposit-plan`, `deposit`, `ready`, kept in
  `deposit-addresses.json`), the answer is empty without touching Hyperliquid's info API. Any error there
  falls back to the full read. The full read also asks less: prices only when a position is open, no
  activation-fee lookup, the cashflows read once, and the contract checks not repeated for PAPER.
- **Deposit addresses are always recorded.** A deposit address that cannot be written to the skill's record is not handed out; an address on record is never read as `not_used`. `knownAccount` is true only with cashflow history or a deposit filed. A short's `closeOut` size is negative.

## 2.0.0

The skill now follows the venue-skill architecture Ondo Perps, Outcome and Aster use (the dapp
integration SOP): real scripts, the session key in Butler's vault, a card for every action, duties
on their own wallets, the Platforms tab and teardown.

- **Scripts, not a helper extracted from markdown.** `scripts/papertrade.py` (with
  `papertrade_sign.py`) replaces the script `references/helper.md` carried and `SKILL.md` step 1
  extracted to `/tmp` every turn. `--owner` is optional: the helper reads the wallet in play from
  `bevo-wallet signer`. Every answer is one JSON object with `"ok"`; a refusal is
  `{"ok": false, "error": {...}}` on stdout as well as its `error:` line, exit 1, so a duty's
  `bevo.run` reads both.
- **The session key lives in Butler's vault** (`papertrade.<wallet>`, through
  `scripts/vault.mjs`), one per wallet, never in a file. A key 1.x kept in
  `~/.papertrade/session-key.json` is copied into the vault the first time a chat reads the
  account, so a registered key keeps working with no new card. The old file is left in place:
  farms filed under 1.x run their own copy of the old helper, which signs from it. `key-new`,
  `register-typed-data`, `register-body` and `duty-helper` are gone; `setup` makes the key when
  there is none and files the registration card.
- **A card for every action, and the helper sends.** `open` and `close` file the skill's own
  approval card (`papertrade.xyz asks: Open BTC long · $20.00 margin at 100x`, in the owner's
  language: en, ko, zh); `setup`, `withdraw`, `stake`, `unstake` and `claim` file Papertrade's own
  typed data. `confirm` checks the signature over exactly what the card showed, then sends the
  intent itself: no more `curl` from the model and no `bodyFile`. The signed request is kept with
  the card before it goes out, so a `confirm` run again after an unclear answer sends the same
  request and never signs a second trade. `intent --key` replaces `intents --intent` for "did it
  land".
- **Opens and closes wait for Papertrade.** `confirm` waits up to 30 seconds for an open to show in
  the account (`landed`, `position`) or a close to leave it.
- **Duties trade from their own wallet.** In a duty whose wallet signs by itself every card is
  signed at once. `ready --need --key` is a duty's setup, one step a run: one bridge of the funding
  card's USDC to the wallet's Papertrade deposit address, the wait for the credit, then the wallet
  registers its own session key (and registers it again before it expires). Its send keys carry
  the wallet, so two duties never share one. The deposit is always an owner card, the second after
  the funding card (measured: "this delivers to <deposit address>, not your wallet"): Butler signs no
  Hyperliquid transfer a skill asks for, so it cannot be a hands-free send from the duty wallet.
- **Deleting a duty brings the money home.** `venue.py withdraw` sends the cash to the duty wallet's
  own Hyperliquid account, and Butler's sweep of the freed wallet moves it to the owner's wallet with
  no card (measured: about 20 seconds after the delete).
- **The Platforms tab.** `scripts/portfolio.py` (`metadata.butler.portfolio`, icon
  `assets/icon.png`) reads a wallet's Papertrade account for Butler's sync: free USDC, positions at
  Hyperliquid's mid, and USDC still waiting at the deposit address; `valueUsd` is the equity. It
  reads the chain only: no key, no vault. After an open or close lands, a claim, a withdrawal, and
  the first read that sees a deposit credited or a withdrawal settled, the helper refreshes the
  owner's row at once (`bevo-platforms sync --venue --wallet`).
- **Teardown.** `scripts/venue.py` (`metadata.butler.venue`, id `papertrade`) checks and empties a
  duty wallet's account: `precheck` reads it with no credential; `withdraw --all` closes every
  position with the session key, then the wallet withdraws the free USDC to its own Hyperliquid
  account. Under Papertrade's 10 USDC minimum, PAPER, staked PAPER and unclaimed rewards are listed
  as held, never blocking a delete.
- **`withdraw --all`, to USDC's last unit.** `withdraw` takes exactly one of `--amount` and `--all`;
  `--all` is everything free less any one-time activation fee, never rounded to the cent. `stake`
  and `unstake` take `--all` in place of `--amount all`.
- **Templates in this repo, listed in the skill** (`metadata.butler.templates`), at the skill's
  version: `papertrade-farm` (supersedes `papertrade-farm@1`) now runs on its own wallet, sets
  itself up with `ready`, and words every note in `recipe.json`; its settings take
  `PAPERTRADE_SCRIPTS` in place of `PAPERTRADE_HELPER`, and an optional `DEPOSIT_USD`. New
  `papertrade-trade`: one market, open now or at a price, close at a target, a stop (percent of
  margin) or a time, up to N trades. The farm's own CHANGELOG folds into this one.
- **PAPER staking works again.** Papertrade's app added a nested `exchangeNext:{...}` to its
  contracts block, and 1.x looked for PAPER's addresses only up to the first `}`, so every staking
  command answered "staking is unavailable". The helper now checks pinned addresses on-chain first
  and reads the app only when they fail, past the nested block.
  Its cache is `config-v2.json`, not 1.x's `config.json`: a 1.x farm still running rewrites that
  one without staking, and an updated Butler would have kept reading it.
- **Farms run on the main wallet.** PAPER cannot be moved between wallets (Papertrade's docs), so a
  farm on a wallet of its own would strand its PAPER there for good. `farm-quote` answers
  `farmWallet`: `main` when Butler signs for the main wallet by itself, and the farm is filed there
  with no funding card (key and deposit from chat first); `own` otherwise, offered only with that
  warning. Measured: a main-wallet farm ran 5 cycles hands-free and minted 100.5 PAPER into the main
  wallet for $0.52.
- **PAPER per cycle is Papertrade's own curve.** Since contract set 2 (2026-10-21) a loss with basis g
  mints supply × (e^(c·g) − 1). `farm-quote` computes it from today's supply and the documented c
  (10.58 PAPER per $1 on 2026-12-04, matching live mints exactly) instead of the owner's own past
  losses, so it is never unknown and never from the old rule. A deficit in Papertrade's pool can
  raise it up to 5×; the quote says so.
- **A farm cycle's legs open together.** The farm sent its long and its short as two opens, each
  waiting to land, so they opened about 37 seconds apart at different prices and the losing leg often
  lost (and minted) far less than quoted. `open-pair` puts both on one card and posts them back to
  back.
- **The owner picks the farm's wallet, after hearing PAPER can't be transferred.** `farm-quote`
  always gives `paperStays`, said word for word; the main wallet is the default where Butler signs
  for it by itself, and a wallet of its own is theirs to choose (its PAPER then stays there).
- **Butler offers to stake.** After a trade in chat, when the wallet's unstaked PAPER has reached
  Papertrade's minimum stake (1,000 PAPER today), `confirm` adds `stakeable` and Butler asks whether to
  stake it: one card on a yes. It asks at most once a day, unless the wallet has gained another
  minimum's worth since. The farm, which runs with no one to ask, takes `AUTO_STAKE` and stakes after
  each cycle once the minimum is reached.
- `markets` gives each market's `markPrice`. `quote` warns when the side's open-interest room is
  smaller than the position. Papertrade's minimum position is read from `markets` (it is $500
  today), never written into the docs.

## 1.3.1

- **The farm files from a template.** Found live: asked to start a farm, a Butler tried
  four times to file the 226-line farm program by hand and was refused each time
  (`invalid_payload`: title keys, `statusTemplate`, `statusPlan`/`statusSeen`, a bare
  `{next}`), so no farm started. The program now ships as the duty template
  `papertrade-farm@1` (`templates/papertrade-farm` in this repo, listed in butler-skills
  `templates.json` with that `path`), and `references/farm.md` files it with a recipe
  ref, a timer, a title and six settings.
  The template words its own status line, so there is no status preview to pass.
- **"Stop farming" closes the legs.** Found live: asked to stop, a Butler disabled the
  farm and left both legs open, telling the owner to close them in the Papertrade app;
  the losing leg was at -$5 and drifting toward its wipe-out. The farm now stops itself:
  the Butler sets its `STOP` setting, and the farm closes every leg it opened, waits for
  Papertrade to close them, and ends with a summary. `farm.md` forbids pausing a farm to
  stop it.
- **The bad case says the queue can be slow.** Found live: the farm sent its close
  within seconds of the move, and Papertrade held it for 20 minutes; the losing leg was
  wiped out at 0.96% meanwhile. `farm-quote`'s `badCase` now says a close can wait minutes
  in the queue, and its leverage warning no longer says "up to a minute".
- The helper's new `send` posts one `bodyFile` to `/intents` from inside a duty only; a
  chat still sends with the `curl` in `SKILL.md`. A template may name no URL.

- **A deposit for a farm now lands enough to start it.** Found live: a $20 deposit for a
  $10-per-leg farm landed $19.88, the farm could not open its $20 cycle, and the only fix
  was another 11 USDC (Papertrade credits nothing under 10). `deposit-plan --target <USD>`
  returns the least to send so that much is available after it lands: the gap plus the
  bridge fee and any first-arrival fee, never under the credit minimum. `farm-quote`
  refuses a cycle that does not fit `availableUsd` with that deposit already worked out,
  and returns `farmNeedsUsd` (a cycle's hold plus the budget); when only part of the
  budget fits, it warns how many cycles will run before the farm stops.

## 1.3.0

- **Papertrade's open-interest cap.** `markets` reports `longRoomUsd` and `shortRoomUsd`,
  the room left under each side's cap, in dollars: Papertrade counts the cap in coins, so
  the helper prices it at the Hyperliquid mid. `farm-quote` warns when a leg does not fit. The
  duty opens only when both legs fit, the tighter side first, and otherwise waits with one
  note ("Papertrade is full on BTC longs right now, so your farm is waiting"). A cap that
  fills between the check and the open (`admission_rejected`, `openInterest`) is not
  counted as a failure. Found live: BTC and ETH longs were both over their caps.
- The duty files with a `statusTemplate` (lines of 46 characters at most) and a 28-character
  title, as the Duties list requires; the Butler no longer rewrites the duty to fit.
- **One farm per market.** The Butler reads the owner's duties first and shows a running
  farm on that market instead of a new ticket; a second would take the first one's legs.
- `farm-quote` returns `breakEven` and `breakEvenUsdPerPaper`: the PAPER price the cycle
  only pays off above, said with "it buys PAPER with fees; it is not a return".
- **Farm PAPER, from a ticket.** "I want to farm PAPER" shows the owner a blank ticket of
  five fields: market, margin per leg, leverage, move per cycle and budget. Nothing is
  assumed, even when the owner asks the Butler to pick: they fill in every field, and the
  farm duty is filed only after that. `farm-quote` then says what one cycle costs and
  mints ("Each cycle costs $0.77 for 54 PAPER"), the cost per 1,000 PAPER, about how many
  cycles and how much PAPER the budget buys, and the bad case in dollars, before anything
  is filed (`references/farm.md`).
- **The cost is what the winning legs give back.** A winning leg is paid back about 10%
  less than it made (less still on small moves), then Papertrade's win fee (2% today, read
  live; `markets` now reports it as `winFeeRate`) comes off the rest; a loss costs nothing
  extra. `farm-quote` uses Papergainz' haircut model, which reproduces its published BTC
  cycle ($47,399.20 for 4,290,739 PAPER) to within rounding, plus the win fee that model
  leaves out. PAPER per $1 lost is read from the
  owner's own losing closes; with none yet it is unknown, never guessed.
- **The farm duty** opens a long and a short, closes both once price is `MOVE_PCT` from
  their average entry, notes each cycle in its thread without a push, and repeats until
  the owner says "stop farming" or its closed cycles have lost `BUDGET_USD`. It closes
  every farm leg and stops when price moves 1% inside a minute, and stops between cycles
  once the budget is spent or a cycle no longer fits. It never touches a position it did not open, closes the
  rest at once when a leg is wiped out, closes a part-opened cycle (three in a row and it
  stops), and retries a refused close every minute rather than giving up.
- **Measured:** a $1,000 BTC long closed at -0.22% lost $2.24, paid no fee and minted
  24.08 PAPER (about 10.95 per $1, after Papertrade's 2% carve). The duty is tested
  against a simulated Papertrade in ten cases.
- **Measured live (BTC, $10 x 100x, 0.5%, $8 budget):** the duty filed in about 2.5
  minutes, held the long and the short at once, closed both in one transaction at +0.5%
  ($0.88 for 52.3 PAPER against a quote of $0.77 for 54) and opened the next cycle by itself
  2.5 minutes later.

## 1.2.0

- **PAPER staking.** Stake PAPER, unstake it, and claim its USDC rewards into the
  Papertrade balance (`references/staking.md`). Each is the owner's signature through an
  approval card, signed under PaperStaking's own EIP-712 domain: Papertrade lets no
  session key sign them. `staking` reads the wallet's PAPER, the stake, the rewards and
  the minimum stake, and says in `stakeNote`, `unstakeNote` or `claimNote` why an action
  cannot run, so no card is filed only to be refused. `account` shows the same figures in
  `paper`, which answers "how much PAPER do I have". Measured against Papertrade from a wallet with no
  PAPER: each request reached its balance check (`paperBalance`, `stakedBalance`,
  `noRewards`, `below_minimum_paper_stake`), and one signed under the wrong domain was
  refused as `unauthorized_intent`.
- **One step for owner cards.** Step 8 now covers a withdrawal and the three staking
  actions alike: `<OP>-typed-data`, the card, `<OP>-body`. The helper prints each card's
  `purpose`, the withdrawal's included, so the model never types an amount into it.
- **A withdrawal card shows every digit.** Its reading printed the amount with six
  significant digits, so 12,345.67 USDC read as 12345.7.
- **Staking never stops trading.** PaperStaking's address is checked on-chain like the
  Exchange's. If that fails, only the staking commands refuse; opens and closes go on.
- **Its own nonces.** PaperStaking does not share the session key's nonces; the helper
  takes the contract's next unused one, and never hands the same one out twice.
- **Rewards are not promised.** `references/staking.md` says when rewards dry up: the
  pool's overflow reaches stakers only while it is above its cap, which Papertrade can
  change, and no fees reach them while winners are queued. No APR, no cap figure.
- **`history` past 75 trades works.** Papertrade answers 400 unless the cursor comes
  before `limit` in the query, so every second page failed; `cashflows` too.

## 1.1.0

- **From a duty:** a duty reads the account and closes (or opens) with the same session
  key, with no card: `duty-helper` gives the path it runs, a copy of the helper beside the
  key that every chat run keeps current. `references/duty.md` has a stop-loss and
  take-profit duty, tested against Papertrade. A duty never makes a key, renews one,
  withdraws or files an owner card; the helper refuses those there, and a key that is not
  usable makes a duty notify the owner rather than ask for a card.
- **One writer at a time.** A chat and a duty share the key file, so a nonce is taken and
  the file written under a lock, each write through its own temporary file. Without it,
  three processes racing on one file reused 12 of 450 nonces and lost 269 writes.

## 1.0.1

- **Fund before the key.** Papertrade refuses a session-key registration with `noDeposit`
  until the account has had a deposit, so a card filed earlier can only be refused and
  the owner approves it for nothing. `key-status` now answers `fund-first` for an account
  with no cashflow yet, files no card, and asks for the key once the deposit is credited.
  An unreadable cashflow history counts as funded, so the registration then meets
  Papertrade's own refusal rather than being skipped.
- **A full withdrawal is never refused for dust.** Papertrade's balance carries 18
  decimals and a withdrawal asks in USDC's 6; `availableUsd` and `maxWithdrawUsd` were
  rounded to the nearest, so a balance just under a cent boundary read a hair high and a
  withdrawal of all of it answered `funding`. Both now round down, and `withdraw-typed-data`
  checks the amount in whole USDC units.
- **The activation fee is said, and counted the way Papertrade counts it.** Step 8 tells
  the owner about the one-time 1 USDC fee before the card, and `maxWithdrawUsd` leaves it
  out. A past withdrawal is now read from `/funding`'s items, which are all withdrawals; the
  old check looked for a `kind` field those items do not have.

## 1.0.0

First release: trade BTC and ETH perpetuals on Papertrade (papertrade.xyz).

**What it does**

- **Look:** balance and open positions; `account` reads the chain directly.
- **Fund:** `deposit-plan`, then `acp trade --chain-out 1337 --recipient <deposit address>`.
  The plan counts what already waits at the deposit address, the one-time 1 USDC fee to
  open its HyperCore account, and a 1 USDC bridge margin, never under the trading bot's
  5 USDC floor. It refuses an amount that would sit uncredited, and `account` reports
  `pendingDepositUsd`.
- **Open:** `quote` first, which signs nothing and supplies `badCase`. Then `open`, signed
  by a session key, and a `curl` to Papertrade's relayer.
- **Close:** with no card, so a close is never delayed.
- **Withdraw:** `WithdrawToCore`, signed by the owner through `acp wallet sign-typed-data`
  (an approval card), to the owner's own Hyperliquid account. It counts as done at
  `cashflows` `settled`.
- **History:** `history` lists closed positions with PnL exactly as Papertrade's app
  computes it: the adjusted PnL less the fee, and minus the margin for a liquidation.
  `cashflows` lists deposits and withdrawals. Both follow `nextCursor`, and a repeated
  cursor is reported as incomplete.

**Design, and why**

- **A session key signs opens and closes.** Papertrade refuses an owner-signed trade
  (`403 unauthorized_intent`, measured). The key cannot withdraw. It lives in
  `~/.papertrade/session-key.json`, outside the skill directory that `hub_update`
  replaces, and is never printed.
- **Renewal a day ahead, on every read.** It needs an owner card. Re-registering the same
  key extends it a full 30 days (measured), so a second key is never made.
- **The helper is extracted with `awk`, never retyped.** That saves about 8k output tokens
  a turn, and keeps the code byte-identical to the tested script.
- **Every build writes its own files** (`/tmp/pt-<id>-*.json`), so two conversations never
  send each other's request.
- **The helper writes the sentences smaller models got wrong in testing:**
  - `badCase`, from `quote`;
  - `withdrawNote`, when nothing can be withdrawn;
  - `sessionKey.todo`, when the key needs an owner card;
  - `deposit-plan`'s `why`;
  - owner cards' `--reading`.
- **A card exists only once `bevo-read request` finds it.** In tests an agent claimed
  cards it never filed.
- **"Accepted but not landed"** (`intents --intent`): a `201` that never appears is
  reported as still queued or as did-not-go-through, and is never re-sent.
- **Papertrade's contract address is read from its app** and refused unless the chain
  agrees, both the session-key manager and the EIP-712 domain.
