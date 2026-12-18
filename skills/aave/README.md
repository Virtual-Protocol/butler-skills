# aave

The `aave` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
lend idle stablecoins as USDC on [Aave V3](https://aave.com) (Base), check what is lent
and how much of it is interest, and take it out. This README is for the people
maintaining the skill. A butler receives `SKILL.md`, `references/**/*.md` and
`scripts/**/*.py`.

- **Version:** 0.1.0 (`SKILL.md`). What changed in each release: `CHANGELOG.md`.
- **Registry name:** `aave`. Listed in `skills.json`.
- **Replaces** `stable-earn`, which was written for several
  lending venues and only ever had Aave. `stable-earn` and its `earn-account` duty template
  were de-listed when this one was listed.

## Where things live

Every Aave detail is in this folder. The Butler's rails it uses are generic:

| Rail | Used for |
| --- | --- |
| `bevo-read me` | the owner's wallet address |
| `acp wallet balance` | their cash (`cashUsd`), for "keep $500 free" and "half" |
| `acp trade --dry-run`, `acp trade` | planning and moving cash into USDC on Base, one card |
| `acp wallet send-transaction` | `approve`, `supply`, `withdraw`, a card each; run by `aave.py`, never by the model, which once dropped a byte retyping calldata |
| `bevo-automation list`, `delete` | retiring `stable-earn`'s old row duty (below) |
| The Platforms sync | running `scripts/portfolio.py` for the wallet's Aave row |

| File | What it does |
| --- | --- |
| `scripts/aave.py` | `status`, `quote`, `supply`, `withdraw`: the market and balances read on-chain, transactions for the pinned contracts built and handed to the wallet |
| `scripts/aavekit.py` | Aave's API (AaveKit): what is lent split into put in and earned, and the row's balance and APY when Base cannot be read |
| `scripts/refresh.py` | started by `aave.py` when it files a lend or withdrawal card: waits for the owner to approve it, then refreshes this wallet's Aave row |
| `scripts/portfolio.py` | the Platforms row, `portfolio/v1`: balance and APY read on-chain in one batched request, the split from `aavekit.py` |
| `references/aave.md` | the market, every field, the risks, what to say |
| `references/explain.md` | where the yield comes from, in plain words |

## Where the figures come from

Money moves only on what the chain says. `aave.py` reads Aave's address book at a pinned
commit, checks the Pool against the address provider and aUSDC against the Pool, and
reads balances, the allowance and the market's flags with `eth_call` before building any
calldata.

### Put in and earned

Put in is what went in less what came out since the wallet last held nothing, between 0
and the balance; earned is the rest. `aavekit.py` adds up AaveKit's history of the
wallet's USDC supplies and withdrawals, oldest first. A withdrawal carries interest, so
once withdrawals catch up with what went in the wallet has taken everything out and the
count starts again: interest from a closed position never shows as earned on a new one.

There is no split (`null`, and the row leaves both lines out) when the history cannot be
read, when it trails a change made a moment ago, or when it cannot explain the balance:
aUSDC sent to or from the wallet directly is not in it. Interest beyond 30% a year on what
went in is taken for a supply the history has not caught up with, and refused.

## The Platforms row

`metadata.butler.portfolio` declares `scripts/portfolio.py` with `site:
https://app.aave.com`. Keep that site: the row is keyed by its host, and the server hides
aBasUSDC from the wallet's tokens while an `app.aave.com` row stands for it, so the money
counts once. The Butler runs the script hourly, and about 8 seconds after any chat
command naming `aave/scripts`, so `status` after a supply refreshes it. The balance
and the APY are read on Base (pinned contracts, checked as `aave.py` checks them), so that
refresh shows a supply AaveKit has not indexed yet; its split follows once it has. Only a
hub install is synced; a link install never shows a row.

A card is approved after Butler's turn has ended, so that sync reads the row before the money
moves. When `supply` or `withdraw` files a card (not the allowance, and not a replay of one
already filed), `aave.py` starts `refresh.py` in the background. It reads the card with
`bevo-read request <key> --route execute` every 10 s, then every minute after 10 minutes,
and once it is `confirmed` runs `bevo-platforms sync --venue aave --wallet <address>`. A card
rejected, failed, expired or superseded, or not settled within two hours, syncs nothing; the
hourly sync covers it.

## Wallets

Chat only, from the owner's main wallet: `aave.py` lends for, and withdraws to, the address
it is given, and Butler signs from chat with the main wallet. There are no duty commands and
no duty template. A duty must not run these scripts: its own wallet would sign, so a supply
would take its USDC and lend it into the main wallet's position. The Platforms row still
covers every wallet the sync reads, duty wallets included. Duties (a standing "lend idle cash
weekly", say) would need the SOP's duty rules first: asking Butler which wallet signs, both
cards in one run, the `ok` envelope, and what deleting the duty does to aUSDC in its wallet.

The row is one position, USDC lent, with `lines` (put in, earned, APY, about a week;
each labelled in English, Korean and Chinese) and the same four as English `details` for
apps that do not show `lines` yet. Two more lines, never shown (`show: "none"`), say which
token it is: `chain_id` 8453 and `token`, USDC's contract on Base. A position has no field of
its own for either, and the server drops unknown ones. The portfolio's own `chain` is left
out: it names one chain for the whole row, and an Aave row could hold markets on several. `pnlUsd` is the interest earned. Once everything is
taken out the row says $0: the server leaves a row as it was on `not_used`, so only a
wallet that never lent answers that.

### Moving owners off stable-earn

`stable-earn` wrote the same row from a duty, `earn-account@2`, on the same key (owner,
`app.aave.com`, wallet). The server keeps it from writing over the synced row, but left
running it can still delete the row when it reads $0, until the next sync puts it back.
`aave.py status` lists the owner's duties and deletes every `earn-account@*`
one, which only ever read; `old_duty` says how it went. The row itself is not removed:
the sync writes over it.

## Tests

```sh
python3 -B -m unittest discover -s tests -v
```

Everything is stubbed: the address book, every `eth_call`, AaveKit and
`bevo-automation`. From the repository root, `python3 scripts/validate.py skills/aave`.

To read a real wallet (read-only):

```sh
python3 -B scripts/portfolio.py --address <0x...>
python3 -B scripts/aave.py status <0x...>
```
