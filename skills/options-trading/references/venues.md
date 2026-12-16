# The three options venues

Facts to say when the owner has not named a venue (SKILL.md step 4). Say only the rows
that bear on their ask, as facts, never as a ranking. Figures such as minimums, prices
and what a venue lists today come from that venue's skill once they pick it.

| | Derive | Paradex | Rysk |
| --- | --- | --- | --- |
| Skill | `derive-xyz` | `paradex-trade` | `rysk-finance` |
| Sell a cash-secured put | yes | yes | yes |
| Buy a call or a put | yes | yes | no |
| Close or buy back before expiry | yes | yes | no: the collateral is locked to expiry |
| At their own price, resting on the book | yes | yes | no |
| Auto-roll (a put sold every week) | yes | no | no |
| Underlyings | crypto, and tokenized gold | crypto, stocks, indices, commodities | what Rysk lists that day |
| Settles | in USDC (cash) | in USDC (cash) | in the asset: an assigned put delivers it |
| Money in | a deposit card, bridged from any chain | a send card from Base or Arbitrum | USDC moved to their own HyperEVM account |
| Money out | to Ethereum, then a card brings it to Base | to Base, through Layerswap, at most 951 USDC each time | from HyperEVM back to Base |

By ask:

- **Earn on USDC, "get paid to buy the dip":** all three sell puts. Derive and Paradex pay
  in cash if the put ends below its strike; Rysk delivers the asset, and holds the
  collateral to expiry.
- **Buy a call or a put, hedge:** Derive or Paradex.
- **Close early, sell back, buy back:** where the option is. No venue named: read all three
  (SKILL.md step 3) and use the venue that holds it.
- **Steady income, every week:** auto-roll is on Derive only. On the others each put is
  its own ask.
- **Deposit or withdraw:** where the money is, or where they want to trade.
- **Stocks, indices, commodities:** Paradex.
