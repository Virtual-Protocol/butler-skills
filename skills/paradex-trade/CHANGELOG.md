# Changelog

## 0.1.1

- **In a duty, the skill asks Butler's server which wallet signs there** instead of trusting the `--wallet` the
  duty's code names. `--wallet` and `--auto-execute` are no longer needed on `paradex.py`; a duty that still passes
  them works as before when it names its own wallet, and is refused when it names another.
- **A duty on the owner's main wallet is refused**, and so is one whose own wallet is missing: nothing is signed,
  placed or moved. `account` still reads the main wallet unless `--wallet` names one. Chats are unchanged.

## 0.1.0

- First release: options on Paradex, split from `options-trading` 2.18.4's Paradex half. The
  skill talks to Paradex itself; it uses none of Butler's built-in options commands and no `/options/*` route.
- The trading key is a Paradex subkey (a Stark key) this skill makes, registers once with the
  owner's sign-in cards, and keeps in Butler's vault as `paradex.<wallet>`. It cannot withdraw.
  It attaches to the same Paradex account Butler's server used, beside the server's own key,
  which it never revokes.
- Stark ECDSA, Pedersen and Poseidon in plain Python (`scripts/stark.py`), pinned to
  @scure/starknet and to the vectors Butler's server's Paradex code was pinned to.
- Trades (open, buy, close; IOC, GTC, post-only, RFQ) and cancels behind a `VenueAction`
  approval card; the background run finishes it once approved.
- Deposits from the owner's cash on any chain through Layerswap;
  withdrawals to Base, signed by the owner's wallet: the skill files
  the Starknet transaction's fields (`acp wallet sign-starknet-invoke`), the server computes the
  hash and signs EIP-191 over its 32 bytes, and the skill sends it only when that hash equals its
  own and the signature recovers to the wallet. Where the runtime or server does not sign
  Starknet transactions yet, `withdraw` answers "This Butler cannot withdraw from Paradex yet",
  nothing filed. The card's title says the amount, the wallet, Base, Layerswap and its quoted fee
  in en/ko/zh; the server shows each call. A running duty's signature, which comes back at once
  with no card, is used as it came instead of waiting on a card.
- **`withdraw --all` takes every free unit of USDC**, to its 6 decimals, with options open too
  (`freeUsdc`), never rounded to the cent. Over Layerswap's 951 USDC a withdrawal it takes 951
  and answers `left_usdc`; the teardown reports the rest `pending` for its next run.
- **Every card is in the owner's app language** (en, ko, zh): the title, each row's label and
  value, and the purpose, setup's sign-ins and the withdrawal included; so is the background
  run's note of the outcome (`rail.py` `WORDS`).
- **Every read answers in the envelope a duty's `bevo.run` reads**: `ok` on each answer (a
  listing's rows under `rows`), and a refusal or failed read as `{ok: false, error}` on stdout
  as well as its line on stderr.
- **Expiry notices come from the portfolio sync; there is no lifecycle duty.** `scripts/portfolio.py`
  returns `notices` (a heads-up within a day of an option's expiry and the outcome once it settled,
  each once, in en, ko and zh, with `placedFrom` when the skill recorded where the order was placed
  from) and `awakeUntil`, seven hours past the latest expiry held. Paradex takes a settled option out
  of the account and lists no settlements per account, so a settled option is one the account's
  option fills (`/v1/fills`, `asset_kind=OPTION`, 200 days back, settlement transfers left out) still
  net a size in, that has expired within 72 hours and is no longer held; it is told at Paradex's
  settlement price. A duty's `REPORTS_OWN_POSITIONS` or `REPORTS_POSITIONS` silences them.
- The `paradex-put-delivery` template; the put-delivery leaves the buy to an old
  `options-put-delivery` on the same put, and is filed with `REPORTS_POSITIONS` set to its put.
  Its settlement outcome is a note with its own lock-screen line, then a short closing note.
- `--wallet` acts for another Butler wallet inside that wallet's own duty, and from a chat only
  for a free Butler wallet (by its label, id or address) and only to bring money out (`cancel`,
  `close`, `withdraw`, and the key setup they need): every card is filed for that wallet by its id.
  A wallet bound to a duty is refused: its teardown empties it. A runtime that cannot name a wallet
  on a signature gets "cannot sign for that wallet yet", nothing filed and nothing retried without it.
- **An account opened before this skill comes home in its duty's teardown.** Paradex shows an
  account only to its owner's sign-in (its node masks account state to everyone else), and a
  teardown's vault keeps no new key. With no key held for the wallet, `venue.py withdraw` signs in
  with the wallet's own `Paradex Auth` message (hands-free in the tearing-down duty), reads and
  cancels under that sign-in, and withdraws as always (the wallet signs the transaction's hash): no
  subkey is needed. It keeps its last read (figures only) as the wallet's reading for 30 minutes.
  `venue.py precheck` signs nothing: it answers that reading, or one unread row that is never empty,
  so the teardown always runs `withdraw`. A withdrawal the server will not sign is kept as `refused`.
- The Platforms row is refreshed only for what the Butler cannot see: the background run that
  finishes an approved card, and the balance watcher (a deposit crediting, a resting order
  filling, an option settling). A chat command's own refresh is the Butler's; no account-read
  change detection or state file.
- **Every duty note is written in the duty's language**, with a lock-screen line that says what
  happened. The words live in the template's `duty.py` (`WORDS`, reviewed en, ko and zh), never in
  the duty's env; `LANGUAGE` is set at filing to the chat's language, and unset the duty speaks the
  owner's app language. The values (the option's venue name, prices, sizes, wallet labels) are
  never translated, and a part whose value is unknown is left out, not guessed.
- **Setup's sign-in messages expire after 5 minutes**, the most Paradex accepts; their cards say so.
- **A deposit uses the cash the owner holds on any chain**, in one card, and nobody picks a chain. It
  is one `acp trade` to Layerswap's deposit address, "Deposit N USDC to Paradex"; a duty's own wallet
  sends it itself, with no card. One deposit at a time from a wallet.
- **A withdrawal right after a trade waits for it to settle**, up to 45 s, before anything is filed;
  still not settled, it says so and nothing is sent.
