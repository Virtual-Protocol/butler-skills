# aave-lending

The `aave-lending` skill for [Butler](https://github.com/Virtual-Protocol/butler-skills):
lend idle stablecoins as USDC on [Aave V3](https://aave.com) (Base), check what is lent
and how much of it is interest, and take it out. This README is for the people
maintaining the skill. A butler receives `SKILL.md`, `references/**/*.md` and
`scripts/**/*.py`.

- **Version:** 0.1.0 (`SKILL.md`). What changed in each release: `CHANGELOG.md`.
- **Registry name:** `aave-lending`. Listed in `skills.json`.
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
| `scripts/ledger.py` | what is lent, split into put in and earned: the wallet's aUSDC changes read back on-chain to the last time it held nothing |
| `scripts/aavekit.py` | Aave's API (AaveKit): the transaction hashes that help `ledger.py` find its blocks, and the row's balance and APY when the chain cannot be read |
| `scripts/portfolio.py` | the Platforms row, `portfolio/v1` |
| `references/aave.md` | the market, every field, the risks, what to say |
| `references/explain.md` | where the yield comes from, in plain words |

## Where the figures come from

Money moves only on what the chain says. `aave.py` reads Aave's address book at a pinned
commit, checks the Pool against the address provider and aUSDC against the Pool, and
reads balances, the allowance and the market's flags with `eth_call` before building any
calldata.

### Put in and earned

Put in is what went in less what came out since the wallet last held nothing, between 0
and the balance; earned is the rest. `ledger.py` reads it on-chain, with keyless RPCs.
aUSDC stores the pool's income index at a wallet's last change. The index only rises, so
it names one block; the block before it shows the change, and the index of the one before.
The walk stops at a zero balance. AaveKit's history is not added up because it

- lists no aUSDC sent or received directly, which made about 3 wallets in 10 wrong;
- runs over every position the wallet ever had, so interest from one closed long ago
  would show as earned a minute after a new supply.

It mainly offers transaction hashes, which turn a search of about 25 reads into 3. Every
change found is kept in `$BEVO_SKILL_DATA_DIR/aave-lending/<wallet>.json` (90 days unread,
then removed), so an unchanged wallet costs three reads. A run stops after 20 seconds and
the next goes on from there; until the walk is done there is no split (`null`, and the row
leaves both lines out).

With the chain unreadable the row shows AaveKit's balance and APY, unsplit.

Checked live on 2026-12-17 on 32 Base wallets: 21 matched figures proven from receipts,
none differed, 9 had nothing to compare with, and 2 long ones needed more runs.

## The Platforms row

`metadata.butler.portfolio` declares `scripts/portfolio.py` with `site:
https://app.aave.com`. Keep that site: the row is keyed by its host, and the server hides
aBasUSDC from the wallet's tokens while an `app.aave.com` row stands for it, so the money
counts once. The Butler runs the script hourly, and about 8 seconds after any chat
command naming `aave-lending/scripts`, so `status` after a supply refreshes it. Only a hub
install is synced; a link install never shows a row.

The row is one position, USDC lent, with `lines` (put in, earned, APY, about a week;
each labelled in English, Korean and Chinese) and the same four as English `details` for
apps that do not show `lines` yet. `pnlUsd` is the interest earned. Once everything is
taken out the row says $0: the server leaves a row as it was on `not_used`, so only a
wallet that never lent answers that.

### Moving owners off stable-earn

`stable-earn` wrote the same row from a duty, `earn-account@2`, on the same key (owner,
`app.aave.com`, wallet). Left running, it would overwrite the synced row every 15
minutes. `aave.py status` lists the owner's duties and deletes every `earn-account@*`
one, which only ever read; `old_duty` says how it went. The row itself is not removed:
the sync writes over it.

## Tests

```sh
python3 -B -m unittest discover -s tests -v
```

Everything is stubbed: the address book, every `eth_call`, AaveKit and
`bevo-automation`. From the repository root, `python3 scripts/validate.py skills/aave-lending`.

To read a real wallet (read-only):

```sh
python3 -B scripts/portfolio.py --address <0x...>
python3 -B scripts/aave.py status <0x...>
```
