# paradex-trade

The `paradex-trade` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
options on [Paradex](https://www.paradex.trade) (sell a cash-secured put for income, buy a
call or a put, close early, rest an order at the owner's price, RFQ, deposit, check and
withdraw), and duties that watch them. This README is for the people maintaining the repo.
A butler receives `SKILL.md`, `references/**/*.md`, `scripts/**/*.py` and `scripts/**/*.mjs`.

- **Version:** 0.1.0 (`SKILL.md`). What changed: `CHANGELOG.md`.
- **Registry name:** `paradex-trade`. Not listed in the hub's `skills.json` yet.
- **Split from** `options-trading` 2.18.4, whose Paradex half ran on Butler's server
  (Butler's built-in options commands). This skill uses none of them and no `/options/*`
  route. It fires only when the owner names Paradex.

## Where things live

This skill talks to Paradex's REST API (`api.prod.paradex.trade`), its RFQ websocket, its
Starknet node and Layerswap itself. **Butler's server holds no Paradex code this skill uses.**
The rails it uses are generic:

| Rail | Used for |
| --- | --- |
| `bevo-read me`, `assets`, `request` | the wallet, what a deposit can draw on, a card's outcome |
| `acp wallet sign-message` | the owner's Paradex sign-ins (onboarding, its JWT, registering the key, turning RFQ on) |
| `acp wallet sign-starknet-invoke` | every withdrawal: the Starknet transaction's fields, whose hash the server computes and signs |
| `bevo-wallet sign-typed-data` | the owner's approval card for every trade and cancel (`VenueAction`) |
| `bevo-wallet send-transaction` | a deposit from a Butler wallet other than the main one (a duty's own): the plain transfer to Layerswap's deposit address |
| `acp trade` | a deposit from the main wallet, gathered from every chain and paid to Layerswap's deposit address; a duty wallet's own cash brought together at its own address |
| The Butler's vault (`BEVO_SIGNER`'s `getSecret` / `updateSecret`) | the trading key: `paradex.<wallet>` |

## The account and the trading key

The owner's EVM wallet owns its Paradex account: an `eip191` Argent account Paradex derives
from the wallet (`GET /v1/onboarding`), the **same account Butler's server used**, so every
dollar, option and resting order already there shows in `account`. Paradex takes orders only
from a Stark-curve subkey. `paradex.py setup` (or the first trade) makes one, and the owner
signs, once: onboarding (only if Paradex has no account yet), a `Paradex Auth` sign-in, and
`Paradex Subkey Registration: <key>`. The key is registered as `butler-skill`, beside the
server's own `butler` key, which is never revoked, rotated or touched: both skills run side
by side until `options-trading` is de-listed. A key Paradex stops accepting is replaced by a
new registration on the next `setup`.

The key lives in the vault item `paradex.<wallet>` (`{key, publicKey, account, registeredAt,
rfq}`). `scripts/session.mjs` is the only code that touches the vault; it answers on a
descriptor, never stdout. Each run signs its own short-lived JWT with the key, in process.

| If this leaks | It can |
| --- | --- |
| The trading key | trade options and cancel orders on the account; never withdraw, transfer or manage keys |

A subkey cannot withdraw: a withdrawal is a Starknet transaction from the account, signed by
the owner's wallet (EIP-191 over the transaction hash, which the server computes from the
transaction's fields) on a card. Stark ECDSA, Pedersen and
Poseidon are plain Python in `scripts/stark.py`, pinned in `tests/test_contract.py` to
@scure/starknet 2.4 and to the vectors Butler's server's Paradex code was pinned to.

## The approval card

Every trade and cancel is two runs of one command. Run 1 reads the account, works out the
exact order and files a `bevo-wallet sign-typed-data` card of it: domain `paradex.trade`,
version 1, chain 8453, `verifyingContract` `0x` + 32 zeros + `70646578` (`pdex`: a tag naming
the skill); primary type `VenueAction`: `summary`, up to seven rows, and `key`, `detailsHash`,
`deadline` (25 minutes). Run 2, once the owner's signature over exactly those fields
verifies, signs the order with the trading key. A background run does run 2 the moment the
card is signed. Orders are LIMIT, IOC by default, on Paradex's interactive (retail) token,
priced inside the approved bound and clamped into Paradex's price band, read back until
closed, with the fee from the fills, as Butler's server did it.

The card's title, each row's label and value, and its one-line purpose are in the owner's app
language (`bevo-read me`, en, ko or zh; else English), from `rail.py`'s `WORDS`; the signed field
names stay English. The background run's note of the outcome comes from the same table.

## Funding

- **Deposit** (`funding.py`): from the cash the wallet holds on any chain. A Layerswap swap into the
  owner's own Paradex account is asked for with Layerswap's deposit address: it names an address of
  its own. From the main wallet, one `acp trade` card gathers the cash and pays that address,
  "Deposit N USDC to Paradex" where the Butler takes `--purpose deposit --venue`. It pays on Arbitrum:
  the server refuses USDC to USDC on one chain with a recipient, and cash is mostly on Base. A little
  under N lands (the route's fee, at most 0.5%) and Layerswap credits what arrives. When Base is
  short the trade first moves cash to Arbitrum, and what it does not use stays there, the owner's.
  From a duty's own wallet a trade to an outside address would ask the owner, so it sends the plain
  transfer on Base itself, hands-free, after bringing its cash together (`acp trade` to itself) when
  short. The address belongs to the sending wallet, so a wallet runs one deposit at a time.
  Followed until Paradex is credited.
- **Withdraw**: a Layerswap swap from Paradex to the wallet on Base, whose funding is one
  Starknet multicall (Paraclear `withdraw`, USDC `transfer` to the swap's deposit address,
  `watch`), checked before anything is signed. The skill hands the server the transaction's
  fields (`acp wallet sign-starknet-invoke`), never a hash; it is sent only when the hash the
  server answers equals the skill's own (`stark.invoke_v3_hash`) and the signature recovers to
  the wallet over its 32 bytes. Layerswap takes at most 951 USDC a withdrawal.
- **`--all`** takes the free USDC to its 6 decimals, with or without options open, never rounded
  to the cent. Over Layerswap's maximum it withdraws the maximum and says how much is left for
  another `withdraw --all` (`left_usdc`). `--amount` over the maximum is refused.
- **The card**: titled by the purpose line (the amount, the wallet it goes to, Base, Layerswap
  and Layerswap's quoted fee, in the owner's language); the server adds each call read from
  the contracts' own ABIs, the chain and the most the transaction can pay. A runtime or server
  that does not know the command yet files nothing: `withdraw` answers "This Butler cannot
  withdraw from Paradex yet" and the USDC stays on Paradex (a teardown keeps it as `refused`).
  A server hash that differs from the skill's ends the withdrawal; nothing is ever sent.

## Duties

Expiry notices come from the portfolio sync (`scripts/portfolio.py`), not a duty: a heads-up
within a day of an option's expiry and the outcome once it settles, in en, ko and zh. A settled
option is found from the account's own option fills (Paradex takes it out of the account and
lists no settlements per account), at Paradex's settlement price. A duty's
`REPORTS_OWN_POSITIONS` or `REPORTS_POSITIONS` silences them.

`templates/paradex-put-delivery` (buy the asset if a sold put is assigned; filed with `REPORTS_POSITIONS` set to the put; reads the duty list
first and leaves the buy to another enabled `options-put-delivery` or `paradex-put-delivery`
on the same option; an unreadable list buys nothing). Old `options-*` duties are settled as
`references/duty.md` § Old options duties says.

**Deleting a duty** closes its Paradex account out through `metadata.butler.venue`
(`scripts/venue.py`): `precheck` reports free USDC, options and resting orders; `withdraw`
cancels resting orders and withdraws the free USDC to the duty's wallet on Base with
`withdraw --all`, never selling an option. Only for the pinned wallet. Cash over Layerswap's
per-withdrawal maximum is withdrawn up to it, and the rest is reported `pending` for the next run.

## The platforms row

`scripts/portfolio.py` answers Butler's sync (`portfolio/v1`) with `site`
`https://www.paradex.trade`. No account is `not_used`;
no key in the vault is `NO_CREDENTIAL`; a key Paradex refuses is `CREDENTIAL_INVALID`. It
never files a card or writes the vault.

The Butler itself syncs the row 8 s after a chat command or a duty's note that runs this skill.
The skill refreshes only what happens after a command
has returned (`bevo-platforms sync --venue paradex-trade --wallet <wallet>`, in the background,
never failing anything):

- the background run that finishes an approved card (open, buy, close, cancel, withdraw), 15 s
  later so Paradex lists the fill; never on a replay;
- the per-wallet balance watcher (`watch-balance`): a deposit until Paradex credits it (compared
  with the USDC the account held when it was filed, so one credited before the watcher's first
  read still counts), each resting order until it is off the book, and each held option 30
  minutes after its expiry (registered by trades and by `account` reads). Its baseline is kept in
  memory; its plan file (`balance-watch-<wallet>.json`) is removed when nothing is left to follow.

Outside a Butler (no `bevo-platforms` on `PATH`) nothing runs.

## Money in transit

| Flow | Sent by | Normally takes | How the skill knows it landed |
| --- | --- | --- | --- |
| Deposit (cash on any chain, paid to Layerswap's deposit address and swapped into the wallet's own Paradex account) | `paradex.py deposit` (`funding.py`): one `acp trade` card in chat; a duty's own run sends from its own wallet, hands-free, after bringing its cash together with an `acp trade` when short | minutes; a duty wallet's cash not together after 70 minutes ends the deposit with nothing sent | Layerswap's swap status (`completed`), and the balance watcher reading the Paradex account's USDC against what it held when the deposit was filed |
| Withdrawal (Paradex USDC swapped by Layerswap to the wallet on Base, at most 951 USDC each time) | `paradex.py withdraw` in chat: one Starknet transaction card; the teardown's `venue.py withdraw --all`, hands-free in the duty's session | usually within a minute | Layerswap's swap status: `completed`, with the amount paid out and its transaction (`received_usdc`, `payout_tx`) |
| Settlement (an option settled in USDC at expiry) | Paradex, at expiry | credited at Paradex's settlement; the money stays in the account until withdrawn | the balance watcher reads each held option's account 30 minutes after its expiry |

## Open before release

- **Withdrawals need Starknet transaction signing on the Butler.** The Paradex account is an
  `eip191` Argent account, so the wallet must sign EIP-191 over the transaction hash's 32 raw
  bytes. The skill files `acp wallet sign-starknet-invoke` with the transaction's fields; the
  server computes the hash and signs it, after a card (at once for a running duty). Until the
  runtime and server have it, `withdraw` answers "This Butler cannot withdraw from Paradex yet",
  nothing filed or sent. Seen live from a chat card (3 USDC sent, 2.99487 received on Base).
- **Setup's sign-ins expire in 5 minutes**: Paradex refuses an expiry more than 300 seconds after
  the sign-in was issued, so the owner approves both cards within that. Seen live.
- **Deposits to Layerswap's deposit address**: seen live from chat with `acp trade` (11 USDC, 10.976566
  arrived for a swap of 11, 10.966582 credited) and hands-free from a duty's own wallet. A trade that
  has to gather from several chains is not yet seen live.
- **A duty's own wallet**: setup, deposit, buy, sell back and withdrawal seen live, no card asked.
  For some seconds after a fill Paradex's node refuses to run a withdrawal of the money it freed,
  so `withdraw` waits up to 45 s for it before it files anything.
- **Old orders and positions** the server's key placed are read from the account and should be
  cancellable and closable with the new key (both are the account's); not yet seen live.
- The portfolio script signs Paradex's read sign-in (a JWT) with the trading key, in process: it
  files no card and writes nothing, but it is a signature the SOP's wording does not foresee.
- **A native speaker reads the ko and zh** (cards, notes, the put-delivery duty, the notices)
  before release, and one real card per language is filed on staging. RFQ (stdlib websocket
  client) has not run live.
- An options ask that names no venue: this skill runs nothing and asks which venue.
- **Copy trading** is not offered yet (no `metadata.butler.copy`, no `copy-*` commands).

## Testing

```sh
python3 scripts/paradex.py markets
python3 scripts/paradex.py quote --product cash_secured_put --underlying ETH --collateral 500
python3 scripts/paradex.py quote --side buy --product call --underlying ETH --budget 50
python3 scripts/paradex.py ticker --instrument ETH-USD-25DEC26-1350-P
python3 -m unittest discover -s tests
for t in templates/*/; do python3 -m unittest discover -s "$t/tests"; done
# The envelope checks against the Butler runtime's own bevo.py run when BEVO_PY_DIR names its folder.
python3 validate.py --standalone .
```

`tests/dev-signer.mjs` stands in for `BEVO_SIGNER` (`PARADEX_TRADE_SIGNER` or `BEVO_SIGNER`,
with `DEV_SIGNER_VAULT`); `PARADEX_TRADE_HOME` moves the state folder.

## Secret scan

Every commit runs `.githooks/secret-scan.sh` (enable it once with `git config core.hooksPath .githooks`; needs `brew install gitleaks`), and CI runs the same check on every push and PR. It blocks credential files, provider tokens, wallet private keys for any chain and seed phrases. What it checks: `.githooks/secret-scan.sh` and `.gitleaks.toml`.

## Layout

```
SKILL.md                    the procedure a butler follows
references/                 account, selling, buying, resting, rfq, duty, helper, venue
scripts/
  paradex.py                the one entry point: reads, setup, orders, cancel, deposit, withdraw
  quote.py, market.py       quotes and market reads
  account.py                the account read
  rail.py                   Paradex's API, the trading key, the approval card, the background run
  stark.py                  Starknet's curve, hashes and typed data
  funding.py                deposits and withdrawals through Layerswap
  rfq.py                    an RFQ over Paradex's websocket
  session.mjs               the only code that touches the vault item
  portfolio.py              the platforms sync, and the expiry notices it returns
  venue.py                  a duty wallet's teardown
templates/
  paradex-put-delivery/     watch one sold put, buying the asset if assigned
```
