# Running this skill in a duty

A duty trades Papertrade from its own wallet, with a Papertrade account and a session key of its own,
and runs the same helper commands as a chat. Read this before filing one. One position opened now or
at a price and closed at a target, a stop or a time, up to N times, is the `papertrade-trade`
template; farming PAPER is `papertrade-farm` (`references/farm.md`). Both need no code; everything
below about the owner's yes and filing still applies to them. Anything else: write the program the
way the duty-code skill shows.

## Before filing: the owner's yes

A duty has nobody to ask, so everything `SKILL.md` asks for before an open is settled when the duty
is proposed, in the owner's own words: the market, long or short, the margin and the leverage of
each open; what opens a position and what closes it (a price, a result, a time); how many; and the
most it is funded with. Butler does not choose any of these. Then say, before they agree:

- the duty's wallet gets its own Papertrade account, and its own session key that the wallet
  registers (opens and closes only, never a withdrawal);
- they approve two cards: the funding card, then the deposit into Papertrade, which Butler always
  asks for because it sends to Papertrade's deposit address, not the duty's own wallet; after those
  two, nothing else asks;
- the bad case in dollars (`badCase` from `quote`), and that Papertrade keeps no stop orders: the
  duty checks once a minute, and at high leverage a fast move can wipe a position out before a check
  sees it.

Their yes to the duty, after hearing this, is the say-so for every open it makes inside those rules.

## Filing it

File the duty with its own new wallet (`"wallet": "new"`), its funding card (`fundUsdc`, the owner's
figure, USDC on Base) and `"autoExecute": true`. **Always send `"autoExecute": true` on the create
itself**: without it the key's registration and every open wait on a card.

Size the funding card for the margin of every position the duty may hold at once, plus 2 USDC (the
bridge's fee and Papertrade's one-time 1 USDC to open the deposit address), and never under 12 USDC:
Papertrade credits nothing under 10. Tell the owner the two cards they will see before it is filed:
the funding card, and a few seconds after they approve it, the deposit card (`acp trade` to the
Papertrade deposit address, shown as delivering to an address that is not their wallet: that is
expected). Once both are approved the duty waits for the credit (a few minutes), registers its key by
itself, then trades with no more cards.

## On the main wallet

A duty filed with no wallet of its own signs as the owner's main wallet, so its Papertrade account
is **the owner's own**, the one chat trades in. Prefer its own wallet, except for a farm: PAPER can't
be transferred, so the owner chooses, after hearing that, and the main wallet is the default when
Butler can sign for it by itself (`farm-quote` answers `farmWallet: "main"`; `references/farm.md`).
Anything else goes on the main wallet only when the owner asks. Say first: it trades next to what they hold there from chat and must
close only what it opened; register the key (`setup`) and deposit from chat before filing, since the
deposit from the main wallet is a card; deleting the duty closes nothing at Papertrade. Where Butler
cannot sign for the main wallet by itself (`bevo-wallet signer` answers `approval: card`), every open
would be a card and the duty stops at its first one. `status` and `ready` answer `walletScope: "main"`
then.

## Calling the helper from a duty

- Every command by its bare name (`python3`, `acp`, `bevo-wallet`). The helper's own path is the one
  exception: write in full the folder `echo "${BEVO_SKILLS_DIR:-$HOME/skills}/papertrade-xyz/scripts"`
  prints in the chat that files it. Never `~` or `$HOME` in the duty.
- Never pass `--owner`: the helper reads the duty's wallet from Butler's server.
- One command at a time.
- It prints one JSON object, which `r = bevo.run([...])` reads: `r.ok` is `True` for every answer,
  whatever `status` says (`ready`'s step). Only `r.ok is False` is a refusal (`r.message`);
  `r.ok is None` (no answer) is unknown: look an open up with `intent --key` before anything is sent
  again.

## Setup: `ready`, above the loop and on each tick

```python
got = bevo.run(["python3", HELPER, "ready", "--need", "20", "--key", "x:%s:setup:0" % bevo.SERVICE_ID])
```

`status` is one step at a time: `waiting_funds` (the funding card's USDC has not landed),
`depositing` / `deposit_card` (the move to Papertrade is on its way, or waits for the owner),
`crediting`, `registering`, then `ready`. Trade only on `ready`. `setup_card` (the wallet does not
sign by itself), `deposit_failed`, `setup_failed` and `short` end the duty with their `why`. It
deposits once per `--key`, ever.

## What a duty may run

Everything a chat runs. In a duty whose wallet signs by itself, `open`, `close`, `withdraw` and the
staking commands sign and confirm at once and answer `done: true`; an answer with `needsApproval`
still set means the wallet did not sign by itself: end the duty with a note. Keys a duty passes
contain `bevo.SERVICE_ID`, one per open or close (`x:<SERVICE_ID>:open:<n>`), never reused.

An open answers `landed: true` with its `position` (keep its `id`), or `landed: false` while it waits
in Papertrade's queue: find it on a later tick among `account` `positions` that were not there
before, or ask `intent --key`. A position never closes itself except by a wipe-out: watch
`pnlUsdBeforeFees` against the owner's levels and `close --ids <id>` when one is reached.

## When it is deleted

Butler empties the duty's Papertrade account (`scripts/venue.py`): it closes every position with the
session key, then the duty's wallet withdraws the free USDC to its own Hyperliquid account, the only
place Papertrade pays out to. Butler's sweep of the freed wallet then moves it to the owner's wallet
with no card, within a minute: the money comes all the way home. Under Papertrade's 10 USDC minimum,
the rest stays and is listed. PAPER the duty minted stays in its wallet and is listed too. Each answer
says `empty` (nothing left to empty) and `withdrawalSent` (USD sent toward the wallet); under a
copy Stop's `--idempotency-key`, a run again never sends a close or a withdrawal twice.
