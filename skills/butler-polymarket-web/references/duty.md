# Running this skill in a duty

A duty bets on Polymarket from its own wallet, with a Polymarket account of its own, and runs the same
scripts as a chat. One outcome bet up to N times is the `polymarket-bet` template (SKILL.md, Duty usage),
with no code to write. Anything else: write the program the way the duty-code skill shows, with the rules
below.

## Before filing: the owner's yes

A duty has nobody to ask, so everything SKILL.md asks before a bet is settled when the duty is proposed,
in the owner's own words: the market, the outcome, the dollars per bet, how many bets, the most per share
(if any), and the most it is funded with. Butler does not choose any of these. Then say, before they agree:

- the duty's wallet gets its own Polymarket account, set up by itself;
- it signs its own Polymarket steps from its own wallet, with no card each time;
- a share pays $1 if its outcome happens and $0 if not, so every bet can be lost in full.

Their yes to the duty is the say-so for every bet it makes inside those rules.

## Filing it

File the duty with its own new wallet (`"wallet": "new"`), its funding card (`fundUsdc`, the owner's
figure, USDC on Base) and `"autoExecute": true`. Send `fundUsdc` even where `duty_create` says to leave it
out "for a trading duty": that line is for `acp trade` duties, and a Polymarket duty is not one. Without
it the duty waits on a Start card that proposes a guessed figure. Leave `requestedDailyLimitUsdc` out: any
number there (such as the help example's 50) is what the owner sees. That is one owner card. Without
`autoExecute` every Polymarket step waits on a card.

`fundUsdc` is the budget the owner named, as they said it: "budget $5" is `fundUsdc: 5`, "$4" is 4. Never
work it out from `USD` × `BETS` when they named a budget, and never send a smaller figure. Only when they
named none, ask; you may suggest `USD` × `BETS` plus a little for fees, at least $3. The duty deposits
at least $3 into Polymarket before its first bet, so a budget under $3 cannot bet: say so and ask for at
least $3. Never say a figure under $3 "covers" the deposit.

## On the main wallet

A duty filed with no wallet of its own signs as the owner's main wallet. Its Polymarket account is then
**the owner's own**, the one chat bets in. Prefer its own wallet. File it on the main wallet only when the
owner asks, and tell them first:

- it bets with all the Polymarket cash in their own account, next to anything they hold there from chat.
  It must touch only what it bought: keep its bets in `bevo.state`;
- a deposit from the main wallet is always a card, `autoExecute` or not; so is the trading key's grant;
- deleting the duty sells and withdraws nothing there: Butler closes a venue out only for a duty's own
  wallet. Its shares stay in their account.

`walletScope: "main"` on the first answer: say in the duty's first note that it bets from the owner's
main wallet.

## Calling the scripts from a duty

- Call each by `node <PM_SCRIPTS>/<script>.mjs`, with the full folder `echo
  "${BEVO_SKILLS_DIR:-$HOME/skills}/butler-polymarket-web/scripts"` prints in the chat that files it.
  Never `~` or `$HOME` in the duty.
- Keys use the duty's own id: `polymarket-setup:<duty>`, `polymarket-deposit:<duty>`,
  `polymarket-bet:<duty>:<n>`.
- Only the duty runs `setup.mjs` and `deposit.mjs` for its wallet (they refuse anyone else with
  `DUTY_RUNS_ITSELF`). A setup card that expires or is replaced is filed again, once, on the next
  tick; a declined one ends the duty (`declined`).
- `setup.mjs` runs above the trigger loop and on every tick until `ready`. Then one deposit, ever. Then
  bets. `ORDER_UNKNOWN`: run the same key again on the next tick (a look-up only); never a new key for it.
- `GEOBLOCKED` on a bet ends the duty with one note. At delete, the close-out still tries to sell in a
  blocked country; a position Polymarket refuses to sell there stays in the account.

## Ending it

When the owner deletes the duty, Butler closes its Polymarket account out by itself: it sells every open
position, waits for the sales to settle on chain, claims what it can, and withdraws the cash to the
duty wallet as USDC on Base through Polymarket's bridge, from where it comes home with the wallet.
The server then moves the duty wallet's USDC into the owner's MAIN wallet, with no card: in
`bevo-read wallet-transfers` it is an "in" row from the duty's wallet at the delete time. So deleting
a duty DOES return its money to the main wallet; never say it put nothing back.
Under $3 in all (the bridge minimum) stays in that wallet's Polymarket account; a later Polymarket duty
on that wallet can use it. Never run
that yourself, and touch nothing in the account while it closes out.

A duty that was funded and bet was funded: never say otherwise. If an older teardown left USDC.e on
Polygon in a duty wallet, say the amount and that it sits there as USDC.e on Polygon; never file a
withdraw, transfer or bridge call for it: it stays there.

## An old duty

An old duty is one whose code calls `acp site polymarket` (a run fails `SITE_RETIRED`). When you see
one, tell the owner it was built on the old Polymarket version and stopped working, and offer once to
set it up again from `polymarket-bet` with the same market, side, amount and schedule. On a yes, file
the new duty first, then delete the old one. Its money is safe in the owner's Polymarket account;
never say it is lost.
