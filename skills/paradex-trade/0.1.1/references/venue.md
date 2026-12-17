# Paradex: what is different, and funding

## The market

- **Names** are `ETH-USD-25DEC26-1350-P`; a decimal strike is written with `_`
  (`HYPE-USD-6NOV26-72_5-P`). Pass them exactly as the quote gives them.
- **What it lists**: crypto, stocks, indices and commodities, each by ticker with its `name`
  and `kind` (`MU` is Micron Technology, a stock; `CL` is WTI crude oil). Say those as given;
  a `null` one by ticker alone, never a guess.
- **Sizes** are in the asset, on each market's step (`size_step`), and an order is worth at
  least the market's minimum of the underlying ($20 on ETH): the quote's `min_size` has both.
- **Fees**: Butler's orders are Paradex retail orders; the quote's `fee_usd` is what
  applies, and it is often 0. Virtuals takes no platform fee on Paradex. Retail orders can
  fill against quotes shown only to them, so a fill at or better than the quote is normal.
- **Price band**: an order may pay no more than the mark plus the market's band (40%), or
  sell for no less than the mark less it. A price outside it quotes `tradeable: false`;
  never chase it with a wider bound.
- **Only order-book markets.** An RFQ-only market is never quoted on the book.
- **Expiries** settle in cash (USDC) into the Paradex account, at the time each market
  sets: a stock, index or commodity option at its market's close. Say the time the quote or
  `expiresIn` gives.
- **Listed is not priced.** A stock, index or commodity option often has no bid or ask at
  all: its quote says `no live ask` or `no live bid`. Run one more quote at another expiry
  and no third: when both say it, say the asset has no price on Paradex now and stop. Never
  offer RFQ for it.
- **Paradex holds USDC only**: no covered call. A call is only bought.

## The trading key

`setup` (or the first trade) asks for two cards from the owner's wallet, three if Paradex
has no account for it yet: opening the account, a sign-in, and registering a trading key.
They are sign-ins: nothing moves. The key trades options on the account and cannot withdraw,
transfer or manage keys. It is added beside any key Butler used before; none is removed.

## Funding

`deposit --amount <USDC>`: at least $11, into the owner's own Paradex account through
Layerswap, the bridge Paradex's app uses.

- From the cash the owner holds on any chain: they never pick one, and never move money first.
  One `acp trade` card gathers it and pays Layerswap. Not enough anywhere: nothing is filed, and the
  reason says so.
- The money goes to Layerswap's own deposit address, checked before the card is filed.
  The route costs a few cents (about $0.03 on $11), so a little less is credited; Paradex credits it within minutes of the approval. The
  outcome's `deposit_status` is `completed` with `credited_usd`, or still on its way: run the same
  command again, never deposit again to find out. One deposit at a time from a wallet.
- No account or trading key yet: `run setup first`, nothing filed.

## Withdrawing

`references/account.md` § A withdrawal: to the owner's wallet on **Base**, one card, at
most 951 USDC each time.
