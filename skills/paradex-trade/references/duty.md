# Paradex duties

## The templates

The portfolio sync tells the owner of every option's expiry, in every wallet: a heads-up the
day before and the outcome once it settles. Nothing is filed for that.

Each template is filed with `recipe_search` and no code. `PARADEX_SCRIPTS` is what
`echo "${BEVO_SKILLS_DIR:-$HOME/skills}/paradex-trade/scripts"` prints in the chat that files it;
`LANGUAGE` is that chat's language (`en`, `ko`, `zh`).

| Template | What it does | When |
| --- | --- | --- |
| `paradex-put-delivery` | Watches one sold put and, if it is assigned, buys the asset with `acp trade`. | Only when the owner asked, before the open, to end up owning the asset (`references/selling.md` § Settlement and delivery). |

No other Paradex duty is offered: no order manager, no rule that trades by itself. Asked for
one ("sell a put every week", "buy if ETH drops"), say this skill does not run one yet, and
offer the trade now.

## Old options duties

The `options-trading` skill filed duties of its own before this skill existed. Each time
`duty_list` is read (SKILL.md Duty usage, or before filing any duty here), settle them first:

- **`options-lifecycle` and `options-account`**: they only read and report. Delete each with
  `duty_delete`, without asking, and say so in one line ("I removed your old options watcher;
  the portfolio sync tells you about expiries now").
- **`options-put-delivery` (with `VENUE: paradex` or any other), `options-order-manager`, or any
  options duty with a wallet of its own**: it moves money. Never delete it unasked, and never
  file a `paradex-put-delivery` for an instrument it names: two duties would both buy on
  assignment. Tell the owner what it does and ask whether to delete it; on their yes,
  `duty_delete`. Its teardown brings its wallet's Paradex money home
  (`references/account.md` § A duty's own wallet), and the delete finishes once the account
  is empty; an open option settles at expiry.
- A duty they wrote themselves that trades Paradex: ask, the same way.

`paradex-put-delivery` also checks at settlement, before it buys: another enabled duty whose
recipe is `options-put-delivery` or `paradex-put-delivery` naming the same `INSTRUMENT` is left
to buy, and a duty list it cannot read buys nothing that run.

## A duty's own wallet

In a duty, `paradex.py` asks Butler which wallet signs there and acts as that one, hands-free: pass no
`--wallet` and no `--auto-execute` (a duty that still does must name its own wallet). Only `account` reads
the main wallet unless `--wallet <address>` names one. A duty on the owner's main wallet, or one whose own
wallet is missing, is refused and nothing is done: file it with its own wallet. Its program
runs `setup` above its trigger loop and at the top of each tick, and trades nothing until it
answers `ready: true` (the wallet's own sign-ins, once). Its deposit brings its own cash together at its own
address when needed (`acp trade`, no `--recipient`) and sends it with its own `bevo-wallet send-transaction`,
so the funding card is the only card the owner sees. Withdrawals land in that wallet on Base.
