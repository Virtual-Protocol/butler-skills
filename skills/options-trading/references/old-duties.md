# Old options duties

Before 2.19.0 this skill traded through Butler's old options commands and filed duties of
its own. Those commands are being retired, and the venue skills (`derive-xyz`,
`paradex-trade`, `rysk-finance`) replace every duty. SKILL.md step 1 reads `duty_list` and
settles each one below by its `recipe`, never by its title. Settle them in the turn the
skill is loaded, once.

## Read-only: delete without asking

- **`options-account`** (any version) kept the options rows on the Platforms tab.
- **`options-lifecycle`** (any version) sent the heads-up before an option expired and its
  outcome.

Neither spends. `duty_delete` each, without asking, and say so in one line. Each venue
skill's portfolio sync now writes that venue's Platforms row and sends the expiry notices.
The registry also moves every unforked one onto its last version (`options-account@8`,
`options-lifecycle@13`), which says once that it has retired and finishes; delete those
too. A fork (the owner's own edited copy) is deleted the same way: it reads only.

## Moves money: ask first

Never delete one of these unasked. Tell the owner what it does, in one or two bullets,
and offer to replace it with the venue skill's own duty. On their yes, follow the steps
below in this turn; on a no, leave it running and say it stops working once Butler's old
options commands are gone. Ask once per duty; never again in a later turn unless they
bring it up.

- **`options-put-delivery`** watches one sold put (`INSTRUMENT`) on Derive or Paradex
  (`VENUE`, Derive when unset) to expiry, and buys the asset if the put is assigned. The
  replacement is that venue's delivery duty: `derive-put-delivery` (`derive-xyz`) or
  `paradex-put-delivery` (`paradex-trade`). On their yes: `duty_delete` the old one first,
  then open that venue's skill and file its delivery duty for the same put, as its
  `references/selling.md` says. Never the other way round: a new delivery duty leaves the
  buy to a live old one on the same put, and two duties must never both buy. Its put has
  expired or was bought back: delete it, nothing to replace.
- **`options-order-manager`** works one Derive order (`INSTRUMENT`, `ACTION`, `SIZE`) from
  a wallet of its own for a better price. The replacement is `derive-order-manager`
  (`derive-xyz`); no other venue has one. On their yes: set its `STOP` to `true` with
  `duty_update` (the only way to take its order off Derive's book), wait for its receipt,
  bring its money home (§ Its money), then `duty_delete` it. If they still want the rest
  worked, open `derive-xyz` and offer its order manager from a fresh quote.
- **A duty the owner built with this skill** (an own-wallet or main-wallet duty that sells
  or buys options on a rule, or an auto-roll): it ran this skill's quote helper, which
  2.19.0 removed, so it trades nothing now: when its rule fires it says once that it cannot
  quote. Its money
  stays where it is. Offer to rebuild it with the venue skill it traded on (its `VENUE`
  setting, Derive when unset): that skill's `references/duty.md`. On their yes: bring its
  money home (§ Its money), `duty_delete` it, then open the venue skill and build the new
  one from the owner's rule.

## Its money

A duty with a wallet of its own keeps its money in that wallet's account on the venue.
Butler refuses to delete it while that account holds money or an option. The venue skill
takes it out: `references/account.md` § A duty's own wallet in `derive-xyz` or
`paradex-trade`. Rysk puts were only ever sold from the main wallet, so no old duty wallet
holds Rysk money. An open option is never sold to free it: it settles at expiry, and the
duty is deleted then.

Do this while Butler's old options commands still work: a withdrawal from an old duty's
venue account goes out the way it went in.

## Say to the owner

- Read-only: "I removed your old options watcher; each venue's skill tells you about
  expiries now."
- Delivery: "Your duty 'ETH 30 Oct put' buys ETH if that Derive put is assigned. It runs
  on Butler's old options commands, which are being retired.
  Replace it with Derive's own delivery duty?"
- Order manager: "Your order manager is still working a buy of 0.5 ETH-20261204-3000-P on
  Derive from its own wallet. It runs on Butler's old options commands, which are being
  retired.
  Stop it and bring its money home now?"
- Own duty: "Your duty 'Weekly ETH puts' cannot trade any more: it used the old options helper.
  Its $480 stays in its wallet on Derive.
  Rebuild it with the Derive skill?"
