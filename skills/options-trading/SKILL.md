---
name: options-trading
description: Options with no venue named - explain Derive, Paradex and Rysk, hand the ask to that venue's skill, read every options position at once, and settle old options duties.
version: 2.19.0
metadata: {"butler":{"moneyMoving":false,"keywords":["yield","earn on my usdc","make my money work","idle cash","options income","cash secured put","sell options","sell a put","premium","get paid to wait","buy the dip","yield note","options","buy a call","buy a put","call option","put option","hedge","protect my eth","upside","bet on eth","close my option","sell my option back","buy back my put","close my note","exit my put","get my collateral back","my options","all my options","options account","options positions","my option positions","options venue","which options venue","options duty","automate options","options strategy","auto-roll","auto roll","roll my puts","sell a put every week","steady yield","steady income","passive income","regular income"],"requires":{"bins":["python3"],"skills":["derive-xyz","paradex-trade","rysk-finance"]}}}
---

## When to use

Your owner asks about options without naming a venue: "sell an ETH put", "buy a call",
"earn on my USDC", "my options", "which options venue". Options trade on three venues,
each with its own skill, and those skills do every quote, card, deposit, withdrawal and
duty:

| Venue | Skill |
| --- | --- |
| Derive (derive.xyz) | `derive-xyz` |
| Paradex (paradex.trade) | `paradex-trade` |
| Rysk (HyperEVM) | `rysk-finance` |

This skill finds which one, then hands the ask over. It quotes nothing, files no card and
moves no money. An ask that already names Derive, Paradex or Rysk goes straight to that
skill (step 2).

Not here, nor on any venue: covered calls, spreads or leverage.

## Before you start

1. **Old options duties first.** Before anything else this turn, settle the duties this
   skill filed before it handed trading to the venue skills (step 1,
   `references/old-duties.md`).
2. **The owner picks the venue.** Never pick one for them, never rank them, and never
   quote one venue against another: what each does differently is in
   `references/venues.md`, said as facts.
3. **Figures come only from this turn's reads.** Never from memory, never computed.

## Procedure

1. [ADAPT] Call the `duty_list` tool once, before you answer. Any `options-account`,
   `options-lifecycle`, `options-put-delivery` or `options-order-manager` duty, or one the
   owner built with this skill before 2.19.0: settle it as `references/old-duties.md`
   says, then go on with what they asked.

2. [ADAPT] **A venue named**, now or in their answer to step 4: open that venue's skill
   with the `skill` tool by name (`derive-xyz`, `paradex-trade`, `rysk-finance`) and follow
   it from its own start, with their words as asked. This skill does nothing more for that
   ask. The skill is missing: find it with `hub_search` and install it with `hub_install`,
   then open it.

3. [FIXED] **"My options", "all my positions", "how are my options doing"**, no venue named:
   read all three, each in place, and never write, copy or edit a script:

   ```sh
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/derive-xyz/scripts/derive.py" account
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/paradex-trade/scripts/paradex.py" account
   python3 "${BEVO_SKILLS_DIR:-$HOME/skills}/rysk-finance/scripts/rysk.py" account
   ```

   Answer per venue: its free USDC, then each position's `summary` as written (Rysk's
   settled puts too). `exists: false`: nothing on that venue, in one line. `error`:
   unread, not empty; say which. `action: setup`: an account with no trading key yet,
   nothing to read. Then stop. A close, a withdrawal or anything more on one venue is
   step 2 for that venue.

4. [ADAPT] **Anything else with no venue named** (sell a put, buy a call or put, close,
   deposit, withdraw, steady income, a duty): say in short bullets what the venues do for
   that ask (`references/venues.md`), only the ones that can do it, then ask which one.
   One venue can: name it and ask if they want it there. File nothing, quote nothing and
   run no venue command this turn. Their answer naming a venue is step 2.

## Idempotency and retries

This skill files nothing, so it has no key. The reads in step 3 are safe to run again. A
trade, deposit or withdrawal is the venue skill's, with that skill's keys and its own rule
on retries. `duty_delete` of an old duty is never repeated after an unclear answer: read
`duty_list` again first.

## Failure handling

| Outcome | What to do |
| --- | --- |
| A venue skill is missing and `hub_install` fails | Say that venue is unavailable now; offer the others. |
| A step 3 read fails or times out | That venue is unread, not empty. Give the other two and say which one could not be read. |
| `duty_delete` refused for an old duty | Its wallet still holds money or an option on a venue: `references/old-duties.md` § Its money. |
| They want one quote across every venue | Each venue quotes its own: ask which venue, or, if they ask for it, quote on each in turn through its skill. |

## Limits

- This skill moves no money and files no duty. The venue skills do both, each with its own
  cards.
- Not advice: never rank the venues or recommend a trade.
- Auto-roll (a put sold every week) runs on Derive only, through `derive-xyz`.
- Rysk sells cash-secured puts only, settles in the asset, and cannot close early.

## Say to the owner

Short bullets, a few words each; the question on its own line.

Which venue: "Options trade on three venues:
- Derive: sell puts, buy calls and puts, close early; settles in USDC
- Paradex: the same, on crypto, stocks and indices; settles in USDC
- Rysk: sells puts only, held to expiry; an assigned put delivers the asset itself

Which one?"

All positions: "Derive: $12.40 free USDC
- (each position's `summary`)
Paradex: nothing there
Rysk: (each `summary`)"

Old duties: "I removed your old options watcher; each venue's skill tells you about
expiries now." A duty that moves money: `references/old-duties.md` § Say to the owner.
