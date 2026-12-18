# Changelog

## 1.1.1

- **`precheck` reports `minWithdrawUsd: 3` on below-minimum cash in `held[]`.** When a wallet has no open
  or won Polymarket positions and holds pUSD under the $3 bridge minimum, the `key: "cash"` row in
  `held[]` now carries `minWithdrawUsd: 3` so strategy delete can warn the owner instead of silently
  abandoning the cash. Lost $0 shares do not carry `minWithdrawUsd`.

## 1.1.0

- **A slow withdraw shows as a live activity.** When `withdraw.mjs` answers `in_progress` or `on_the_way` on
  the main wallet and the Butler has the activity helper, it starts one live card (Polymarket, then the bridge
  to Base) and adds a follow_up line to `data.next`, plus `data.liveActivity.activityId`. With no helper, a
  failing helper, the server flag off, a duty wallet, `arrived` or a waiting card, the answer is unchanged.
- **New read-only `withdraw.mjs --check`.** Run by the watcher only. It reads the saved Batch, the relayer, the
  bridge row and the wallet's Base USDC, and prints the stage updates. It never signs and never sends.
- SKILL.md step 9: a follow_up line at the end of `data.next` is done instead of re-running later.

## 1.0.4

- **Money can leave a country whose internet providers block Polymarket.** The proxy's
  `proxy_venue_blocked_locally` error is `VENUE_BLOCKED_LOCALLY` (`status: blocked_locally`, `data.sent:
  false`, `data.country`, `data.moneyOut`). Bet, sell and deposit still refuse on their region check.
  Needs bevo-server's money-out fallback exit (bevo-server #2199).
- `status.mjs` keeps reading the account and cash and returns `blocked_locally` with `next.step`
  `setup` or `withdraw`; it skips the trading-key check.
- `setup.mjs` with `moneyOut: true` does only the sign-in key and the account and returns
  `ready_money_out`: no approvals, no trading key, no trading login. With `moneyOut: false` it stops.
- `withdraw.mjs` and `claim.mjs` are unchanged; a blocked `/submit` comes back as `VENUE_BLOCKED_LOCALLY`.
- Built as 1.0.1 on the old `butler-skill-polymarket-web` repo (PR #16, staging L4 passed 2026-12-14);
  moved here on top of 1.0.3.

## 1.0.3

- **The owner is told when a Polymarket market they held settles.** `portfolio.mjs` now returns
  `notices` on a `done` read, one per market that settled in the last 14 days (key
  `settled:<conditionId hex>`, en/ko/zh text and push). The Butler's platforms sync sends each one once
  as a Butler note with a push. The text says won (and what was paid, or that it waits to be claimed),
  lost, a split payout, or bets on more than one side, with the payout in USD. Auto-claim no longer
  pays out silently.
- Sources: Polymarket's `REDEEM` activity for the Deposit Wallet (one extra Data API read per sync;
  a claim of $0 is a loss), and positions still `redeemable` whose end day has passed. A market that
  resolved before its end day and is not claimed yet is told at its end day, so its notice expiry never
  moves. A failed activity read never fails the portfolio.
- `portfolio.mjs` returns `awakeUntil`: a day after the latest end day among open bets ending within
  the next 30 days, so the Butler stays up to deliver the result; null otherwise. Bets ending later do
  not keep it up.
- `BEVO_NOTICE_PREVIEW=1` (staging notice preview) uses a 30-day window and `preview:` keys.

## 1.0.2

- **A bet that filled nothing is never reported as placed.** When an order's first answer was unclear
  (`ORDER_UNKNOWN`) and the re-run with the same key found it ended with no shares (Polymarket status
  `invalid`, `canceled`, ...), `bet.mjs` and `sell.mjs` answered `ok: true, status: done` with
  `filledShares: 0`. They now answer `NOT_FILLED`, on that re-run and every later one. An order Polymarket
  still shows `live` or `delayed` with nothing filled stays `ORDER_UNKNOWN`.
- **The `polymarket-bet` duty counts a bet only when shares filled.** A zero-fill answer is a miss, so the
  duty tries again with a new key instead of saying "All bets placed" and pausing itself.
- **Every market says when its game starts.** `markets.mjs` adds `startsAt` (UTC, from Polymarket's
  `gameStartTime`, else `eventStartTime`; `null` when it gives none), plus `started` and
  `minutesToStart` worked out at run time. SKILL.md: a match's time is `startsAt`, never `endsAt`, and
  Butler quotes `started`/`minutesToStart` instead of doing clock sums. `endsAt` meant the kickoff for
  football, the scheduled finish for CS2 and days later for cricket, so Butler bet on a CS2 series 46
  minutes after it began while telling the owner it had not started (prod, 2026-12-15).
- Removed a stray `__pycache__` file from the repo (it pushed the file count over the hub's 50).

## 1.0.1

- **Secret scan on every commit, push and PR.** `.githooks/secret-scan.sh` runs as a pre-commit hook and in
  CI (`.github/workflows/secret-scan.yml`), blocking credential files, provider tokens, wallet private keys
  and seed phrases. No change to the skill's behaviour.

## 1.0.0

- **Every venue call says if it needs the proxy.** One helper, `venue(net, url, { needProxy })`, replaces
  `direct` and `proxied`. `needProxy: true` (the CLOB auth and order calls, the relayer writes and key
  calls, the region check) goes through the signer's `venueFetch` to `bevo-proxy`; every other call goes
  direct and never uses the NodeMaven allowance. No skill name is sent. Needs a Butler image with
  `venueFetch`; an older one is `SIGNER_OUTDATED` before anything is sent.
- **A bet under $1 is refused before any order** (`AMOUNT_BELOW_MINIMUM`, `data.minUsd: 1`). Butler
  asks the owner; it never raises the amount itself.
- **A duty's funding is the budget the owner named** (`fundUsdc: 5` for "budget $5"), never `USD` ×
  `BETS`, and never under the $3 deposit.
- **Deleting a duty returns its money to the main wallet,** and Butler says so: the sweep shows as an
  "in" row from the duty's wallet at the delete time.
- **Setup is 3 cards for a new account, 1 for a renewal.** Approvals and auto-claim go in one `setup`
  Batch (18 calls, the auto-claim approval last), then the trading key. The grant stays its own request.
  An old bevo-server that refuses the `setup` kind (`SIGN_TYPE_REFUSED`) falls back to the split.
- **Teardown waits for its sales to settle.** A duty's close-out never splits the cash: it waits for
  the sold shares to leave the wallet on chain before it withdraws, so $3 or more always goes to Base.
  Under $3 stays in its Polymarket account. Money only ever leaves Polymarket as USDC on Base: the
  skill has no Polygon payout.
- **`markets.mjs --round btc-15m`** finds the live rolling round (BTC/ETH/SOL/XRP, 5m/15m/1h), which
  search never returns.
- **Rebuilt on Polymarket's API, in the outcome-xyz shape.** Node scripts in the Butler container
  replace the server's site command (`acp site polymarket`): `status`, `setup`, `markets`, `account`,
  `bet`, `sell`, `claim`, `deposit`, `withdraw`, `revoke`, `save_relayer_key`, `portfolio`, `venue`.
  bevo-server only signs.
- **Setup by API.** Polymarket's sign-in, the relayer key, the Deposit Wallet, approvals, a 180-day
  trading key (a session key kept in the Butler's vault) and auto-claim. Works for a duty's own wallet,
  so own-wallet duties need no browser.
- **Orders signed by the trading key** and sent only through the country proxy (`bevo-proxy`), after
  Polymarket's region check from the owner's country. Market (FAK) orders only. An order whose answer
  was lost is looked up by its hash, never sent twice.
- **Region:** in a blocked country, buys and deposits are refused before anything is sent; sells are
  still sent through the owner's own country and Polymarket decides (a region refusal is
  `GEOBLOCKED`, never re-sent). The exit must always be the owner's country (`EXIT_MISMATCH`,
  `COUNTRY_UNKNOWN`). Owner decision 2026-12-08.
- **Withdraw lands as USDC on Base through Polymarket's bridge, in one card.** One Batch: one pUSD
  transfer to the bridge address that pays this same wallet on Base ($3 to $10,000). The address is
  checked again before sending; statuses `on_the_way` (`arrived: false`) and `arrived` keep "sent"
  apart from "landed". Teardown sends $3 or more the same way; dust under $3 stays USDC.e on Polygon.
  The `acp trade` offer is gone. Owner decision 2026-12-08.
- **The Platforms tab refreshes itself.** After `bet`, `sell`, `claim`, `deposit` and `withdraw`
  succeed, the script starts `bevo-platforms sync` in the background, 15 s later (detached, so the
  reply is not slowed). Not while a card waits for the owner.
- **Venue and portfolio blocks**, and the `polymarket-bet` duty template (its own wallet by default;
  the main wallet only when the owner asks).
- Golden Batch fixtures (`test/fixtures/batches/`) shared with bevo-server's signer rule; tests prove
  byte parity with `@polymarket/client` 0.21.0.
- Removed: the click backup (`references/clicks.md`) and `BENCHMARK.md`.
- Needs: a Butler image with `bevo-proxy` and `proxyFetch`, and bevo-server's Polymarket skill-Batch
  signer rule.

## 0.2.35

- **Region first.** Butler's first command in any Polymarket errand is
  `acp site polymarket region` (bevo-server: Polymarket's own geoblock
  answer for the owner's country, kept a week; one browser check when
  none is kept). Blocked: one line, "Polymarket isn't available in
  <country>", and nothing more: no market, price, cash, deposit or backup.
  Tester 2026-11-24 (US): Butler quoted two BTC markets and offered a $1
  deposit before the card said the US is blocked.
- **No way around a geoblock.** The same tester got "the backup browser
  method connects from a different country and might work". The fallback
  rule now names a geoblock, and Security rule 5 forbids offering another
  country, browser, VPN or the backup clicks.
- Shorter wording in steps 2, 7, 9, 11, 12 to fit the 12,000-char cap.

## 0.2.34

- A top-up no longer counts against a duty's Polymarket budget; only bets do
  (bevo-server: budget counts bets only). It must still fit the budget left.
  Needs that server change: on an older server a top-up still counts.

## 0.2.33

- `maxPerRunUsd` is ONE bet, never a bet plus a top-up. A staging test asked
  for "$1 a bet" with a new sub wallet and Butler filed $6 a bet ($5 top-up +
  $1 bet); the per-bet cap is for bets only.
- With `ownWallet: true` the limit card makes, funds and binds the sub
  wallet. Butler passes no `funding`, `walletBind` or wallet of its own. The
  same test reused an old empty wallet and filed a separate $5 send card
  beside the limit card, which could fund the wallet twice.

## 0.2.32

- A duty's `siteLimit` uses the owner's numbers exactly and never raises them.
  A staging test asked for "$1 a bet, max $2" and Butler filed $12 total and
  $4 a bet. A top-up (min $3) counts against the budget: when one is needed
  and the budget cannot cover it, Butler asks first. Wording trimmed elsewhere
  to stay under the 12,000-character cap.

## 0.2.31

- A Polymarket duty now bets from the owner's MAIN wallet by default. It gets
  its own duty wallet only when the owner asked for a sub wallet: then
  Butler files `siteLimit` with `ownWallet: true` (bevo-server and the app
  take that field; the duty-tool half is virtuals-agent
  `feat/pm-own-wallet-flag`). Without it the limit card sets the limit on the
  main wallet. The cash check and the deposit of the shortfall stay in both
  cases; the delete close-out text is for a duty wallet only.

## 0.2.30

- A deleted duty's leftover (sell, redeem, withdraw) runs with
  `--wallet <its label>`, so it acts on that wallet's own Polymarket account,
  not the main one's. Needs bevo-server #1593. Archive only the wallet the
  owner names: staging Butler archived two others it was not asked about.

## 0.2.29

- SKILL.md says it outright: a duty's Polymarket cash starts at $0, so its
  code deposits (at least $3) before a bet. Two staging builds skipped the
  top-up when the rule lived only in references/duty.md.
- "Run it now": there is no run-now; Butler says when the next tick is
  instead of turning the duty off and on.
- A Polymarket duty bets from its OWN duty wallet and that wallet's own
  Polymarket account, never the main wallet's. The server signs the duty
  wallet up, does Enable Trading, turns auto-claim on and signs its
  deposits (the duty code still asks for a top-up); Butler
  never looks for those steps and never runs `login` or `auto-redeem` in a
  duty. Needs the bevo-server duty-wallet change (feat/pm-duty-own-wallet)
  live first.
- Build order: `duty_create` with `siteLimit` comes FIRST. Its one card
  funds the duty wallet and sets the limit. A refusal (like
  `polymarket_duty_paused`) stops the build at once with a one-line note to
  the owner. On 2026-11-06 a build ran 12 minutes before it hit the pause
  refusal.
- Never `duty_pocket` after `duty_create` with `siteLimit`: it filed a
  second card. The old "`site-limit-needed` → `duty_pocket`" step is gone.
- Deleting a duty: the server sells everything, claims, withdraws and moves
  the cash to the main wallet, and tells the owner what it could not sell.
  Butler does none of it. A leftover the owner asks to sell gets step 5's
  card for that wallet.
- The duty's run rules and its `pm_cash()` / `pm_positions()` code moved
  from SKILL.md and `references/clicks.md` B2 to a new `references/duty.md`
  (keeps the body under the 12,000 cap). Its `ME` is now the duty wallet
  (`acp wallet list`: `bound to duty <id>`), not `user.agentWalletAddress`.
- Chat on the main wallet is unchanged: the owner signs each card.

## 0.2.28

- Step 3's reader (`references/clicks.md` B2) shows cash cut DOWN to the
  cent: $4.996 is `Cash $4.99`, never `$5.00`. A rounded-up figure made
  Butler ask to withdraw more than the account held, and the server refused
  it. The server's `positions` does the same since bevo-server #1510.
- A deposit's run now waits up to 90 s for the bridge to credit the cash
  (bevo-server #1512) and says `Deposited: $X arrived as Polymarket cash`
  (or, when late, not to send it again). The duty rule drops its "wait 3
  min after a deposit": it bets at once when the summary says `Deposited:`,
  else on a later run. Butler had also repeated that wait in chat.

## 0.2.27

- Tagged but never registered: its SKILL.md body was 12,255 chars, over
  the registry's 12,000 cap. 0.2.28 has the same changes, shorter.

## 0.2.26

- Step 3 (cash and bets) runs Butler's own reader (`references/clicks.md`
  B2) instead of `acp site polymarket positions`. Polymarket rate-limits by
  IP, and every Butler's server read shared bevo-server's IP; two owners got
  "rate-limited" on 2026-11-05. The reader finds the Polymarket wallet from
  Polymarket's factory (`predictWalletAddress`, the same address the server
  uses) and the cash through `bevo-rpc`, then reads `/v2/positions` itself.
  Its lines match the server's (`market <slug>`, `won: redeemable`,
  `lost: pays $0`). If it fails, Butler runs `acp site polymarket positions`.
- Duties: the cash check before every bet is `pm_cash()` (clicks.md B2),
  copied into the duty's code: wallet and pUSD through `bevo-rpc` only, no
  Polymarket API. A duty that needs its bets (a sell, or skipping a market
  it holds) calls `pm_positions()`, which reads `/v2/positions` from the
  container. Both read the factory and pUSD addresses from Polymarket's
  contracts page (the registry refuses an address typed in a skill). Only duties filed from now on get it; a filed duty keeps
  its code until it is filed again.
- Bet, sell, claim and auto-claim still read positions on the server.
- Auto-claim offer: a done bet whose summary ends `Auto-redeem: off`
  (bevo-server fix/polymarket-429-retry) makes Butler offer step 13's card,
  once a chat. An owner won a bet on 2026-11-05 and the win sat unclaimed
  because auto-claim was off. Step 13 now also runs when step 9 says so.

## 0.2.25

- The backup positions read (`references/clicks.md` B2) calls
  `data-api.polymarket.com/v2/positions`. Polymarket retired Data API v1: the
  old `/positions` answers `410 "Data API v1 has been retired"` (checked
  2026-11-05). Two owners were told "rate-limited" that morning when their
  Butlers read positions. `/tmp/pmback.py` reads v2's `data` rows (snake_case)
  and drops dust under 0.01 shares itself, since v2 has no `sizeThreshold`.

## 0.2.24

- The reader prints each market as key-value: `question <q> | outcome Yes 32.5c
  | outcome No 67.5c | market <slug>`. It used to print the team first
  (`AS Roma: Yes 30c, No 70c`), and on 2026-11-03 a Butler bet
  `--outcome "AS Roma"` on a Yes/No market; the bet failed after the owner
  tapped the card. A team or person is never an outcome.
- The search and trending lists name each market's first outcome (`Over 57.5c`,
  `AS Roma (Yes 32.5c)`), never a bare price.

## 0.2.23

- Withdraw is crypto only (USDC on Base) to the Butler wallet; never Cash or a
  bank. Polymarket's "Cash withdrawals are unavailable in your region" is the
  fiat tab only, not a block.
- Never tell the owner to withdraw on polymarket.com themselves: their own
  wallet opens a different, empty account. A Butler did this on 2026-11-02
  after its backup withdraw was refused.
- No backup clicks for a withdraw: the page signer never signs a withdraw
  `DepositWallet` `Batch` (bevo-server `pageSign.ts`), so B6 could only end
  in `SIGN_TYPE_REFUSED`. After `not done:`, say nothing
  moved and offer a new try.
- Trimmed wording to stay under the 12,000-char body cap.

## 0.2.22

- Before you start: Polymarket logs in with the Butler wallet only; never an
  email or an inbox. A Butler asked its owner to name a new inbox to sign up
  after a failed wallet log-in (2026-10-29); the rule was only in the backup
  clicks (B1b).

## 0.2.21

- Body back under the registry's 12,000-char cap (was 13,326 since 0.2.17), so
  the skill can be listed in butler-skills.
- The reader's backup-only `cash` and `positions` modes moved to
  `references/clicks.md` B2 (`/tmp/pmback.py`); SKILL.md's reader keeps `list`
  and `event`.
- Cut repeated lines (status-key hints, card rejected/failed, log-in screens,
  B7 note); no rule changed.

## 0.2.20

- Auto-claim: read `positions` first; when its `Auto-redeem` fact is `on`, say it is
  already on and file no card (needs bevo-server fix/pm-card-language deployed).

## 0.2.19

- "Turn on auto-claim" is step 13: `acp site polymarket auto-redeem`, one
  card, only when the owner asks (needs server feat/pm-auto-redeem). Backup
  B8 follows the owner's recorded path: Account → Trading → Enable.
- Backup claim clicks **Claim winnings** on the market page, never the row's
  **Claim** (a "Cash out" sell window, staging 2026-10-28).

## 0.2.18

- The server writes the Polymarket Platforms row after every card (server
  #1325). Butler never writes it, and never says it did: a
  tester's row stayed at $1.00 while Butler said it had updated it.
- Chat bet bigger than the cash: say the cash and the gap, offer a top-up,
  wait for the yes. Never change or re-file a duty, never file a limit card
  for it (a tester's errored duty was raised $5 → $10 and a $19 limit card
  filed, unasked).
- In a duty, a refusal with a code (`SITE_SENDS_ASK`, ...) fails at once: it
  refuses again on every retry. `POLYMARKET_DUTY_NOT_ARMED` still waits.

## 0.2.15

- A duty run before the owner holds the limit card is refused
  `POLYMARKET_DUTY_NOT_ARMED`: the duty waits and keeps no key. A refusal also
  moved nothing, so it is retried under a new key (staging 2026-10-27: the
  first top-up beat the hold, kept its dead key and failed every run after).

## 0.2.14

- A duty's top-up answered `not_done` or `failed` is retried under a new key
  too: a top-up refused for a short Butler wallet kept its dead key, so the
  duty never retried after the owner added USDC (staging 2026-10-27).

## 0.2.13

- A duty waits 3 min after a top-up, not 1: a bet 1 min after a fresh
  deposit came back "never asked to sign the order" (staging 2026-10-27).
- A duty bet answered `not_done` (nothing bought) is tried again on a later
  run under a new key, at most 3 times; never after `unknown_outcome`.

## 0.2.12

- The duty's Polymarket limit goes on `duty_create` itself (`siteLimit`),
  so it is proposed when the duty is filed. `duty_pocket` only when the
  create answers `site-limit-needed`.

## 0.2.11

- After creating a duty, Butler proposes its Polymarket limit with
  `duty_pocket` `siteLimit` (a hold card), instead of sending the owner to
  the duty page.

## 0.2.10

- A bet with a time or schedule ("in 3 minutes", "every day") becomes a
  duty; nothing runs from chat. The duty's code tops up short cash before
  every bet, even when the owner did not ask, and Butler tells the owner to
  set the duty's Polymarket limit.

## 0.2.9

- In a duty: every `acp site polymarket` action runs inside the owner's
  allowance (server: duties get full control, 2026-10-27). Cash short of a
  bet: deposit the shortfall (at least $3) first, wait, check, then bet.

## 0.2.8

- Step 9: after filing a card, Butler no longer asks the owner to tell it
  when they held it. The server posts "working on it" at the hold and the
  result when done (server, running note).

## 0.2.7

- Log in (step 12) is one command, `acp site polymarket login` (server
  #1247): one card, no money; it keeps the login for the next command.
  Before, Butler ran `positions` (no browser) and called it a log-in.

## 0.2.6

- Removed the $50 cap on what Butler holds on Polymarket (owner's call,
  2026-10-27). Every bet, sell, claim, fund and withdraw still needs the
  owner's tap on its card.

## 0.2.5

- Log out (step 11) is one command, `acp site polymarket logout` (server
  #1244): it drops the server's saved login, which since server #1242 is
  the login that counts. No browser, no card. The B7 clicks are only for
  your own browser after a backup run.

## 0.2.4

- Log out (step 11, B7): the browser keeps Polymarket's saved login across
  chats but shows **Log in** until the wallet is connected. Connect the
  wallet first, then check; never answer "already logged out" from the
  header alone.

## 0.2.3

- Step 4 (bet): send the owner the question, price and about how many
  shares **before** `acp site polymarket bet`, which waits for the tap. The
  card stays the yes; no extra question.
- Backup clicks B1c: Rabby can also sit under **Connect Wallet/Social**.

## 0.2.2

- Step 9: a new account's one-time **Enable Trading** (deploy, API keys,
  approve tokens) is signed by the server under the same card; no second tap.
- Backup clicks B1f/B4e: never close Enable Trading; click **Deploy**, then
  each **Sign**, each one a card the owner taps. B1c: on "Connector not
  found", go **Back** and pick **Rabby** again (twice at most).

## 0.2.1

- Step 2: when several markets fit, the Butler asks Jev (`decide`, one
  choice over the rows' titles + "none of these") and uses the top pick at
  0.7 or more; otherwise, or without the tool, it asks the owner. Jev never
  moves money: the card still asks.

## 0.2.0

- Main path is now the server's `acp site polymarket <action>` command
  (`positions`, `bet`, `sell`, `redeem`, `withdraw`, `deposit`; `acp site
  status <key>` for a run still waiting). bevo-server does the clicks in its
  own fresh, logged-out browser; the Butler runs one command, waits up to
  100 s, and reports. It never opens a browser, logs in or logs out for it.
- The card is the owner's yes: no yes/no question in chat first. The Butler
  still asks for what is missing (market, outcome, dollars).
- Step 9 says what each final status means: `done`, `not_done`, `unknown`,
  `rejected`, `failed`, plus `still <status>` and `CODE: message` refusals.
- Fallback rule: the 0.1.30 click steps run ONLY after `not done:` (nothing
  was sent), after a new chat yes, and never in a duty. Never after
  `outcome unknown` (the order may have gone through), `rejected`,
  `failed` or a refusal like `SITE_GEOBLOCKED` / `SITE_NOT_ENABLED`.
- The click steps moved to `references/clicks.md` (B1-B7). The backup
  fund's `bevo-send` stays in SKILL.md step 10, as the validator wants
  money commands in a [FIXED] step of SKILL.md.
- Duties: `bet`, `sell`, `redeem` only, inside the owner's allowance, no
  card; `withdraw` and `deposit` are refused; never the backup.
- The reader's `event` rows now print `market <slug>`, the `--market` value.
- The `acp site` commands are written inline, not in `sh` blocks: the hub
  validator does not list the `site` acp group yet.

## 0.1.30

- Logout (10) ends on one look: **Log in** on top means logged out; reply
  and stop. A wallet logout looped: the header already showed Log in, the
  Butler doubted it and reopened the menu.

## 0.1.29

- Security 4 names Enable Trading's cards: "Unlock trading" (the CLOB
  login; 1 or 2, as a new account first tries to fetch its key, then
  creates one) and the approvals card. Before, the Butler could read an
  "Unlock trading" card as an unexpected one and stop mid-setup.

## 0.1.28

- Step 4 reads cash from the API too, so "my balance" needs no browser.
  `pmweb.py cash <PM_WALLET>` reads the pUSD address from Polymarket's
  contracts page, then `bevo-rpc 137 eth_call` `balanceOf` on Polygon.
  No `cash $` line (RPC down): read **Cash** atop the site, as before.
- Withdraw 9b asks with step 4's cash; the portfolio page opens only after
  the yes. Rule 2 ("They have it") uses step 4's cash.
- `bevo-rpc` added to `requires.bins`.
- Trims to stay under the 12,000-char cap (no rule removed): reader helpers
  deduplicated, failure table as a list.

## 0.1.27

- Wallet login instead of email (branch `wallet-login`, needs virtuals-agent
  PR #269 and bevo-server PR #1227). Step 3: `browser_connect_wallet`, then
  **Log in** → **Rabby**; the sign-in is an owner card, and the Butler checks
  `browser_connect_wallet` every ~20 s for its outcome (up to 5 min).
- Bet and sell: Enable Trading and each order are owner cards; wait as in 3d.
- Claim and withdraw are not signed in this build: say so, stop.
- Security 4: expect only the sign-in, Enable Trading and order cards.

## 0.1.26

- Step 10: log out. Open the portfolio, click the picture, then `browser_act`
  "click Log out in the open menu" at once. Log out sits below the language
  row, off screen, so the Butler used to loop looking for it. If the click
  misses: scroll the open menu down, click once more.
- Trims to stay under the 12,000-char cap (no rule removed).

## 0.1.25

- The Platforms row updates only after a fund or a withdraw, never after
  a bet, sell or claim (those only swap cash and shares). The 0.1.24 bet
  spent 5 steps (~1.5 min) on it. Owner's call, 2026-10-26.
- Buy and sell click with `browser_act` and the button's exact words
  ("click the blue Buy Yes button"): the 0.1.24 bet's first, vaguer
  submit click missed and cost 3 steps. After the click, one check only.

## 0.1.24

- Bet turn on 0.1.23 ($2 Fed No change): 4+ min spent typing into
  **Amount** (typed, re-typed, clicked the field, re-checked). The box
  does not take typing reliably. Step 7b now builds the dollars with the
  form's **+$1** / **+$5** / **+$10** buttons, and 7c reads Amount back:
  not their dollars, stop (a wrong Amount would bet the wrong sum).

## 0.1.23

- Bet and sell now ask from the API, with no browser in the ask turn, and do
  every browser step after the yes, in one turn. Why: the sell test filled
  the form in the ask turn (3m 06s), the owner answered 3 min later, and
  the click turn looped for 8+ min clicking Sell with nothing sold. The
  form had most likely gone stale, or the session had been closed for
  idling. Filling and clicking in the same turn removes that gap, and the
  question comes in seconds.
- The 2¢ rule now compares the form's price with the API price the owner
  said yes to (7c, 8b).

## 0.1.22

- Step 7c: the first-bet pop-up was a trading-terms pop-up, not only
  Enable Trading. It now names both. (The 0.1.19 run's screenshot also
  confirmed the blue **Buy Yes** under "To win" and the form header
  "<row> · Yes".)

## 0.1.21

- First real bet ($3 Lamine Yamal Yes, 0.1.19): the ask was right, but
  after the yes it ran 6+ min and 30+ steps. The form has no **Trade**
  button: the submit is the blue **Buy Yes** / **Buy No** under Amount. It
  hunted for "Trade", clicked Buy Yes several times, hit the Enable
  Trading pop-up, then went looking for its wallet and deposit address to
  read positions.
- Step 7 now names the blue **Buy Yes** / **Buy No** button, clicks it
  once, clicks it once more only after the Enable Trading pop-up, then
  checks only that cash dropped and replies: no positions, no address
  hunts. Sell names the blue **Sell** button. "Trade" is gone everywhere.
- Trims: the `/value` call (positions has each worth), a shorter budget row.

## 0.1.20

- Sell (close a bet) got a click list in step 8: open the position's own
  market page, **Sell**, the outcome, the shares (all: **Max**), one read
  of question/outcome/shares/payout, ask; after the yes read the payout
  again (2¢ rule), **Trade** once, reply with no checks.
- `pmweb.py positions` prints each position's `url`
  (`/event/<eventSlug>/<slug>`, fields checked live on the data API)
  instead of a slug.
- Cut rules the steps now hold: "say the bad case" (the step 6 question
  has it), "they said yes" and "the price held" (steps 7a and 8d), and the
  "price moved" failure row.

## 0.1.19

- Bet got a click list (steps 6 and 7).
- `pmweb.py event` now prints a `url` per row:
  `polymarket.com/event/<event>/<market>` opens a page for that one market
  (checked live: its title is the market's question). No row hunting on
  events with many rows, and step 6c checks the page's question matches
  the row they chose.
- Step 7: one read of "Avg. Price" right before **Trade** (the 2¢ rule),
  then **Trade** once. **Enable Trading** pops up on the first bet: click
  through it once, then **Trade** once more; never look for it. Reply
  with shares and price, no other checks.
- The question names the market, so the owner sees which one.
- Trims to fit the cap: the bad-case rule, the price-held rule and its
  failure row now point at steps 6 and 7 instead of repeating them.

## 0.1.18

- Withdraw $5 took ~5 min / 15 steps on 0.1.17. Half the steps were
  `browser_observe` before each click, which the login rule asked for.
  Clicks now go straight to `browser_act`; observe only when a click misses.
- Base took 3 tries: the chain menu is two clicks (open, then pick).
  Step 9e now says so, for chain and token. It also says "no reads until
  f" (the run read the form 3 times early).
- The withdraw question is now word for word, with the amount, USDC on
  Base and the wallet's first 6 and last 4 (the run asked "confirm the
  $5 site withdrawal").

## 0.1.17

- Claim got a click list (step 8), from the 3m 33s / 14-step redeem run:
  Portfolio → **Redeem** on the row → close the auto-redeem pop-up (never
  turn it on) → **Redeem** in the "Redeem Yes for $X" pop-up → "Cashed
  Out" → close any pop-up and reply. The run lost steps to a double click,
  two early API checks, a button/dialog check and a balance re-check.
- Sell and claim now always ask first: the run took "can you help redeem
  the win" as the yes.
- Trims to fit the cap: When to use is one paragraph; dropped the "Order
  failed" row (Idempotency covers it) and a "Say to the owner" line the
  steps now cover.

## 0.1.16

- Withdraw skipped the question: the owner wrote "withdraw all my cash" and
  the Butler took that as the yes. Step 9b now says always ask, then wait;
  the request is not the yes. Security rule 5 says the yes must answer
  your question.
- Step 9g ends with "Then reply; no other checks", so it stops reading
  positions after the withdraw.
- Dropped the "daily budget" line (the failure table already covers it)
  and a few words to fit the cap.

## 0.1.15

- Withdraw got stuck 5+ min on the token dropdown: it ran a form check
  early, then clicked USDC again and again "to be sure". Step e now says:
  pick chain first, then token; if a value already shows, leave it; one
  click each; no re-click and no check before step f.
- Step f is one `browser_extract` of all four fields. Small word trims to
  fit the cap.

## 0.1.14

- Withdraw: two explicit stops so the Butler never improvises. Step f: the
  address box can't be read back: stop, never a screenshot or a script.
  Step g: the Withdraw click is refused or does nothing: stop, never
  another way.
- Dropped a Limits line that repeated "the account is yours", and shortened
  "your owner only answers yes or no", to fit the cap.

## 0.1.13

- Withdraw (step 9) is a click list a-g from the 2026-10-23 walkthrough:
  `bevo-read me` for the one allowed address, /portfolio, read Cash and ask
  first, then Withdraw, Crypto address, type address + amount (Max for all),
  Receive token USDC, Receive chain Base, check all 42 characters, click
  Withdraw once. Asking before the form means no form left open while the
  owner answers. No screenshot.
- Dropped the screenshot from the bet form and the captcha row.
- Shorter retry rules and wording to fit the 12,000-char cap.

## 0.1.12

- Fund: read the deposit address fresh on every deposit, never one
  remembered from an earlier chat or run. The 2026-10-26 run skipped
  Transfer Crypto and sent to an address it already knew (right this time,
  but wrong if it is ever logged in to another account).

## 0.1.11

- Fund: the 2026-10-26 run took 6 min / 24 steps (re-checked login, opened
  the chain menu, then tried to decode the QR picture and install a QR
  reader). Now: open the site, Deposit, Transfer Crypto, read the field
  under "Your deposit address", send. Never a screenshot, a QR code, or a
  command or package to read the address; leave the chain menu alone.
- Shorter "When to use" and failure table to fit the 12,000-char cap.

## 0.1.10

- Fund (step 5) is a click list a-e like login: Deposit, Transfer Crypto,
  read the one EVM address and the $3 Base minimum, keep the pop-up open,
  send the `bevo-send` card, watch the pop-up's balance update by itself.
  From the 2026-10-23 walkthrough (the chain menu is not needed).
- Trimmed two lines that repeated other rules, to stay under 12,000 chars.

## 0.1.9

- Login (step 3) is now a click list a-g: each line says what to click or
  type, what the screen should show after ("See"), and the one fix to try
  when it does not ("Else"). Buttons are found by their visible words. The
  same list is meant to become a click helper's step list later.
- An Enable Trading pop-up after login is closed, never searched for; it
  comes back at the first bet.

## 0.1.8

- Login: `browser_type_email` (`submit: true`) and `browser_type_code` with
  `fromInbox` (virtuals-agent). The inbox polling, `extract-otp` and the email
  read-back are gone from the skill: about 6 fewer steps. Needs the agent
  build that has both tools.

## 0.1.7

- `acp email extract-otp` takes `--message-id <id>` (acp-cli 1.0.38); the bare
  `<id>` form failed once on every login.

## 0.1.6

- New account: fill "Choose a username" with the email's local part, tick the
  terms, Continue; never ask the owner. The 2026-10-22 run stopped there to ask.

## 0.1.5

- Speed (2026-10-22 run logged in but took 11m 50s, 46 steps):
  - Clear the email field before typing, then read it back. The field kept an
    old address and act typed a second copy after it, so no code was sent.
  - Use only a Polymarket mail that arrived after this Continue. The run took
    a dead code from an earlier attempt.
  - One `browser_observe` per click, no screenshot unless something is wrong.
  - Write the reader only before steps 2 and 4, not before a login.

## 0.1.4

- Login code: type it with `browser_type_code` (virtuals-agent), never
  `browser_act`. Even with the skill, act put the code into polymarket.com's
  search bar twice on 2026-10-22.

## 0.1.3

- Geoblock: compare the check's `country` with the owner's first. A different
  country is a proxy miss (Browserbase falls back to the closest exit, e.g.
  Singapore for Malaysia): set the country again and recheck once, never call
  it a block. 2026-10-22 run told a Malaysian owner Polymarket was closed.

## 0.1.2

- Login code: click Continue once, wait on the inbox without touching the page,
  type the code into the first of the six boxes inside the pop-up (2026-10-22
  staging run typed it into search, which closed the pop-up, and looped for
  20 min re-sending codes).
- Pop-up closed or "Page not found": screenshot, start over once, use only the
  newest code.

## 0.1.1

- Set up the Butler's email before the browser when it has none (`setup_email`,
  owner names it): the browser now refuses only an account step without one.
- Login: type the email inside the Log in pop-up, never the search bar
  (2026-10-22 staging run typed it into search).

## 0.1.0

- First draft for the with-skill / without-skill experiment: trending, search and
  positions through the public API; login with the Butler's own email; deposit with
  `bevo-send`; buy, sell, claim and withdraw on polymarket.com.
