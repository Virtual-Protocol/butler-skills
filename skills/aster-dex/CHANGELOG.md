# Changelog

## 0.2.1

- **A copy sets up in one run.** `copy-setup` goes from step to step (the key's approval, the move to
  BNB Chain USDT, the deposit) and checks every 5 seconds for the swap to land and Aster to credit it,
  starting no new step after 4 minutes. Before, each run did one step and the platform asked again a
  minute later, so a copy took about a minute per step. A setup not done in one run resumes in the next.

## 0.2.0

- Copy trading (`metadata.butler.copy`, `references/copy.md`).
  A leader's duty reports each confirmed fill and says when it is ready; `copy-setup` and `copy`
  fund and trade a copy with no card; `copy-watch` and `copy-grant` read an account for the platform
  on a key that cannot trade, move or withdraw.
- **A skipped copy says why in the copier's language.** `copy` answers a skip with `message`, in the
  owner's app language (English, Korean or Chinese): Aster's smallest order and about how much money
  would follow the trade when the copy's share is too small, and a line for every other reason.
- `venue.py withdraw` takes `--idempotency-key`. Under one, closes are labelled with it, the money
  leaves only once every position is closed, and the answer adds `empty` and `withdrawalSent`.
- The `aster-trade` template can be filed again: its notes were longer than the platform takes for
  one setting, so every filing was refused. To fit, its open and close notes no longer set a
  lock-screen line of their own.
- A duty filed from `aster-trade` can be shared for copying. The platform looks for
  `aster-dex/scripts/aster.py` in the duty, and the template only ever wrote it in two pieces.
- A close is priced inside Aster's own limit around the mark price. Closing a duty out asked for 5%,
  and Aster refuses more than 2% to 4% on 37 markets (BTC, SOL and ASTER among them), so the position
  was never closed.
- A close-out waits for money on its way: `precheck` counts a withdrawal Aster has not paid yet, and a
  deposit it has not credited. Before, a deleted duty finished at once and its last withdrawal
  landed in a wallet nobody swept.
- A trade's result reads "-$0.01" in the notes, not "$-0.01".
- The portfolio script sends `closeOut`. A position on a duty's Platforms row shows its size and prices
  right after a trade, not "0", and deleting a duty while its first deposit is still landing waits for
  it: that account read as empty.
- A signature that only failed (a timeout) is tried again. It read as "this wallet does not sign by
  itself", so one slow moment ended an `aster-trade` duty for good.
- Platforms shows a position's size and liquidation price rounded.

## 0.1.0

First version. Aster DEX perpetual futures, futures only (no spot):

- A link install now gets every file. `SKILL.md` names `references/helper.md` and
  `references/venue.md` as plain paths, and `helper.md` names the three scripts the helper
  needs (`aster.py`, `aster_sign.py`, `vault.mjs`). Before this, an install from the GitHub link
  left those five files out. The agent then fetched the scripts itself, and since they had no
  recorded hash, the Platforms sync and a duty's close-out treated the skill as edited.
- `tests/test_bundle.py` follows the link-install path rules and fails if any shipped reference
  or script can't be reached from `SKILL.md`.
- Platforms: an open position is now worth its margin plus unrealised PnL, never below zero, so
  the row's Cash and positions add up to the account total. Before this, a position showed its
  full size: a $6.50 position on $1.33 of margin read $6.50 under a $1.66 account. The size stays
  as a "Size (USD)" detail. The teardown report (`venue.py`) values a position the same way; it
  used to count margin only, without PnL.
- The Platforms row shows Aster's logo: `assets/icon.png`, Aster's roundel from its media kit
  (docs.asterdex.com/resources/media-kit), unaltered, declared as the portfolio's `icon`. The
  Butler never installs it; the app loads it from this public repo.
- `withdraw` takes exactly one of `--amount <USDT>` and `--all`, as outcome-xyz's `withdraw.mjs`
  does. `--all` asks for Aster's own `maxWithdrawAmount` exactly, and Aster takes its fee out of
  that. The teardown (`venue.py withdraw`) and its precheck no longer round that figure down to
  the cent, so a deleted duty leaves no sub-cent dust at Aster.
- `setup`: the wallet approves Butler's own trading key for its Aster account (futures only, no
  withdrawal, a year), one card that must be approved within about 2 minutes, because Aster accepts
  the approval only while its nonce is fresh. The key is kept in Butler's vault (`aster.<wallet>`).
- Reads: `markets`, `market`, `status`, `account`, `position`, `order`, `fills`.
- `quote`, then `open` / `close` / `stops` / `cancel` on the owner's `VenueAction` card
  (`asterdex.com asks: …`), carried out by `confirm` with that signature. Isolated margin by
  default (multi-asset mode is turned off first, as Aster requires).
- `deposit`: one card sending USDT on BNB Chain to Aster's vault, which credits the sender's
  futures account in about a minute.
- `withdraw`: two cards, Aster's withdrawal `Action` and then the request itself, which must be
  approved within about 2 minutes; the USDT lands in the wallet on BNB Chain, less Aster's fee.
- Duties: `ready` (key approval, Base USDC to the wallet's own BNB Chain USDT, the send to Aster,
  the credit), `open --margin` with percent stops, `position --since`, and the `aster-trade`
  template. `scripts/venue.py` closes a duty wallet's account out on delete; `scripts/portfolio.py`
  is the Platforms row.
- Needs bevo-server to accept a skill's typed data with a zero `verifyingContract` and string
  fields up to 1024 characters (Aster signs its whole request as one `msg`).
