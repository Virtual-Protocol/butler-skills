# Changelog

## 2.4.0

- **A chat deposit shows as a live activity.** A deposit took about 4 minutes from approval to done
  (4.97716 USDC, 2026-12-17), so `deposit` now goes through the new `scripts/deposit.py`. It files the
  same `acp site variational deposit` card and prints what `acp` prints. Right after `acp` prints the
  card's `approvalId`, it starts one live card linked to that approval (one stage: the deposit into
  Variational) and, when `acp` ends, prints one more JSON line with `liveActivity.activityId` and
  `data.next`. With no helper, a failing helper, the server flag off, or in a duty, the output is
  unchanged. A withdrawal gets no card: it took 57 s.
- **New read-only `deposit.py --check`.** Run only by the live card's watcher. It makes one
  `acp site status <KEY>:deposit` read per tick and prints the stage updates: `running` is active,
  `done` is done with received = amount less the card's fee, `not_done` and `rejected` fail with the
  money still in Butler's wallet, `unknown` and a failed run fail as in transit. It never files a card.
- SKILL.md step 3 files the deposit through the script; step 4: do the follow_up line ending `data.next`.

## 2.3.6

- Butler never names Variational's own top leverage. No read gives one, so Butler had made one
  up ("Variational goes up to 20x", VP-4033 retest, 2026-12-09). It still says 1x to 5x is
  Butler's own limit.
- The Limits list drops its leverage line: rule 3 already says it.

## 2.3.5

- "What can I trade on Variational?" and "does it have crypto?" are one `markets` read. It now
  lists the perps too: how many, and the 25 most traded (BTC, ETH, SOL...). Before, it named
  only swaps, and Butler said Variational had no crypto (VP-4033 retest, 2026-11-27).
- `Trading now` and `Closed now` are swaps only, never all of Variational's markets.
- 1x to 5x is Butler's own limit, not Variational's. Butler no longer says Variational only
  offers 1x to 5x.
- Needs the server whose `markets` read has `Perps listed`; an older one lists swaps only.

## 2.3.4

- `variational-open`: files with a 1-minute timer instead of 5. It still sends one step a tick,
  so a new wallet opens in about 10 minutes instead of about 40. A quiet tick opens no browser
  session, so the browser sessions used stay the same.
- After an unclear answer it waits 5 minutes before it tries again, so 6 unclear answers in a
  row still take about 30 minutes before it gives up, as with the 5-minute timer.

## 2.3.3

- `variational-open`: the status that waits out the owner's browser allowance
  (`VARIATIONAL_DUTY_BROWSER_RESERVE`, `SITE_BROWSER_BUDGET`) is now `browser_limit`,
  "Browser limit reached · next try {next}". It used to read "Variational busy", which sent
  testers looking at Variational when the limit was the owner's own daily browser sessions.

## 2.3.2

- `variational-open`: `market_closed`, `saving_sessions`, the fee retry and the deposit recheck
  pass `next_at`, so the status line shows the real retry time. `saving_sessions` now reads
  "Variational busy". The README says how to write the title (fund as a number, never the check
  interval). `references/setup.md` lists both signup summaries.

## 2.3.1

- New duty template `templates/variational-open/` (`metadata.butler.templates`): opens one
  Variational position from the duty's own wallet and holds it. Strict order: read, sign up only
  on `Account: none yet`, move Base USDC to Arbitrum only once the account exists, deposit once,
  open, done. At most one send a tick; every key saved before it is sent; an unclear answer is
  read again, and a failure is reported only after 6 in a row. Filed as
  `variational-open@2.3.1` with `"wallet": "new"`, `fundUsdc` and `"autoExecute": true`.
- `fundUsdc` is exactly the money the owner named. With no `SIZE_USD`, the position is
  `cents_down(Balance * 0.9 * LEVERAGE)` after the deposit (`references/duty.md`). `SIZE_USD` may be
  at most that much: `cents_down((funds - fee) * 0.9 * LEVERAGE)` before money moves and
  `cents_down(Balance * 0.9 * LEVERAGE)` after the deposit; a bigger one stops with `too_big`.
- An open whose result is unclear twice, with no position on the read, stops with `open_failed`.
  A read that already shows a Variational balance goes straight to the open, with no second
  move or deposit.
- A duty never hand-writes `signup`, `deposit`, `open` or `tpsl`: the Butler refuses that code at
  filing and names the template. Needs the Butler version with that check.
- Unit tests for the template (`tests/test_template_variational_open.py`) run in CI.

## 2.2.0

- New read `acp site variational points`: last drop's points, weekly points, next drop and the
  $VAR Airdrop Terms status (`references/account.md`). A duty may call it once per UTC day
  (`references/duty.md`). Butler never signs the terms; the owner is told once.
- A wallet with a Variational account cannot be archived (`wallet_airdrop_hold`,
  `references/failures.md`). The account read now shows an `Airdrop terms` line when the terms are due.
- Duties can run Variational from their own wallet, with no card per step. File the duty with
  `"wallet": "new"`, `fundUsdc` and `"autoExecute": true` (`references/duty.md`). A duty on the
  main wallet is still refused.
- New `scripts/venue.py`: when a duty is deleted, it cancels orders, closes positions and
  withdraws from the duty's Variational account. It needs `python3`.
- New failure codes in `references/failures.md`.
- Teardown fixes in `scripts/venue.py`: the withdraw amount rounds down to cents (Omni refuses
  more than the max), an `unknown` withdraw or an old state entry (over 20 minutes) no longer
  blocks teardown, and precheck uses the same cash minimum as withdraw.
- Needs the server and Butler versions that allow duty runs.

## 2.1.1

- Variational opened to everyone and needs no access code any more. The skill says so
  instead of "the server fills it in"; if Variational ever asks for one again, the server
  still handles it. Nothing Butler does changes: never ask for a code, the owner only
  approves the `signup` card.

## 2.1.0

- The sign-up card needs no access code: the server fills in Variational's code itself, and
  the owner only approves the card (it accepts Variational's Terms). Butler never asks for a
  code, and no longer points owners at Variational's Discord.
- A failed sign-up is one answer, "Couldn't set up Variational right now": try again later,
  only when the owner asks.
- Needs the server that fills in the code; on an older one the card still asks for it.

## 2.0.9

- An owner with no access code is told where one comes from: someone who uses Variational,
  or Variational's Discord, https://discord.gg/variational (from Variational's official
  links page). Never a code, a code-listing site or a referral link.
- No server change needed: the sign-up card still only says to type the code, so Butler is
  the one who says where to get it.

## 2.0.8

- "Which swaps are open or closed?" is one `acp site variational markets` read, in seconds
  and with no sign-in, never one `account --market` read per market. It can be up to 10
  minutes behind; before filing on a market, its `account --market` line is still the answer.
- Needs the server with the `markets` read; an older one does not know it.

## 2.0.7

- "How much more can I add?" comes from the `Market` line, which now says how much more
  each side takes. Never price an order the owner did not ask for to find it, and never
  say how a figure was read.
- Price an open with its `--leverage` too: a room is only for the leverage it names (an
  unused market sits at Variational's default, 20x on NVDA, where far more fits than at 1x).
  Never offer a room at another leverage.
- Needs the server whose `Market` line carries each side's room and whose read takes
  `--leverage`; an older one says "how much more it takes is unknown" or refuses the flag.

## 2.0.6

- The `Estimate` line also says how much more Variational takes on that side now. An open
  above it ("THIS OPEN IS TOO BIG") is not filed: Variational would take it and then turn it
  down on a risk check. Never judge that from withdrawable or balance: the leverage limit is
  not in them.
- A turned-down order now ends `not_done` with Variational's reason ("took the order, then
  failed …", "refused the order: …"): read again and offer what fits.
- Variational can't be reached: nothing was sent; try once more later.
- Margin: `--amount` is the new total to the cent (the read's margin plus the change),
  and after it say only what the result says about each liquidation.
- "none given by Variational" is a position the read gave no liquidation price for; say
  that, never "unknown" or "safe".
- The failure table moved to `references/failures.md` (unchanged rows, plus the two above),
  keeping SKILL.md under the hub's 12,000-character body limit.
- Needs a server version whose estimate shows the side's room and whose results give
  Variational's reason. With an older one the skill still works, without the check.

## 2.0.5

- Before an open, or a deposit meant for one, read `account --market <SYMBOL>`. Closed,
  close-only or not listed: say so and file nothing.
- The minimum is the `Market` line's smallest order, never Hyperliquid's $15 perp minimum.
- For an open, the read also takes its `--side` and `--usd`/`--size`. Its `Estimate` line is
  Variational's price, fee and liquidation for that open, and the open's card shows the same.
  An open whose live liquidation estimate is much closer than its card's ends `not_done` with
  nothing sent.
- Liquidation direction comes only from the read ("13% below the mark") or the margin
  card's result ("closer"), never from comparing two liquidation prices yourself.
- Before adding isolated margin, name any cross position: its liquidation moves closer.
- Each position's TP/SL is on its own line; never lend one position's to another.
- Needs a server version whose account read supports `--market`, `--side` and
  `--usd`/`--size`.

## 2.0.4

- A wrong access code: tell the owner and wait. File a new `signup` card only when they ask
  to try another code, never on your own.

## 2.0.3

- Deposits and withdrawals pass `--fee`, Variational's `Transfer fee` from this errand's
  account read, and the card shows it. Tell the
  owner the fee before filing. A fee read as `unknown` means no deposit or withdrawal yet.
- A gap the size of the card's fee after a deposit or withdrawal is that fee, never missing
  money.
- Never write a Platforms row for Variational: nothing keeps it current.
- Needs a server version that supports `--fee`.

## 2.0.2

- Reads (`account`, `orders`) take no idempotency key, so every read is live.
- Every card's key is made from the errand: market, side, size and the date and time of
  the ask (`var:eth:long:50usd:20261027-1244`), plus the step (`:open`, `:deposit`). The
  same ask at another time gets a new card, not "already filed".

## 2.0.1

- The description names the reads too (balance, positions, orders, read live every time),
  so a "what's my balance" ask picks this skill instead of answering from memory.
- Figures are never taken from memory or an earlier chat, and never saved to memory.
- No internal names in the skill: no repositories, and the platform is "the server".
- Say to the owner: a read in plain words, and never internal terms such as an
  idempotency key or an approval id.
- The description is a quoted string, so it can hold a colon.

## 2.0.0

- Every act is `acp site variational <action>`, the reads are
  `acp site variational account` and `orders`, and a card is followed with
  `acp site status <key>`. The command's own output and codes say what to do; this skill
  adds only what is Variational's.
- Sign-up is its own card (`signup`); the owner types the access code on it.
- A deposit the wallet can't cover ends `not_done` after approval: read the wallet first.
- No pushed fill notes: `orders` lists resting orders and those that filled or were
  cancelled in a day.
- `references/flows.md`: errands that take more than one card.

## 1.0.1

- A deposit the wallet can't cover is refused before any card
  (`VARIATIONAL_INSUFFICIENT_USDC`): read every chain's USDC before offering a bridge, and
  never offer more than a chain holds.
- The account read is relayed in plain words, never field names: a wallet with no account
  answers `hasAccount: false` with a `hint` to say instead.

## 1.0.0

- First version. The playbook that was six rows in the built-in `acp` skill, as a hub
  skill: read the account and resting orders, then file each act with
  `acp variational …` and follow its card.
- Every command in `references/commands.md`.
- The first card on a new account comes back for the access code; the owner enters it on
  the card (`references/setup.md`).
