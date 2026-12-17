# options-account (retired)

Version 8 is the last. Earlier versions kept each options venue's account (Derive, Paradex, Rysk) on the wallet's Platforms tab and said when a resting order's price had fallen behind the market. The options-trading skill has been split into one skill per venue (derive-xyz, paradex-trade, rysk-finance). Each venue skill's portfolio sync writes that venue's Platforms rows (the same site and account, so the rows carry on), so this duty has nothing left to do.

## What it does

Nothing is read and no command runs. On its first check after it starts it sets its status to "Retired", sends one note in the owner's app language (English, Korean or Chinese) saying the venue skills do this now, and finishes.

## How it arrives

It is never filed by hand: no skill files `options-account` any more. Every `options-account` duty on an older version (`options-account@1` to `@7`) is moved onto `@8` by the registry's forced update, since it never spends; a fork (the owner's own edited code) is left alone. Its settings are unchanged, so every older duty's settings still fit. The venue skills also delete any `options-account` duty they find, without asking.
