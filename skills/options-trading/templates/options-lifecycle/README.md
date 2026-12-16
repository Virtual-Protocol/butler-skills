# options-lifecycle (retired)

Version 13 is the last. Earlier versions watched every option the owner held on Derive, Paradex and Rysk to expiry, with a heads-up the day before and the outcome once it settled. The options-trading skill has been split into one skill per venue (derive-xyz, paradex-trade, rysk-finance). Each venue skill's portfolio sync sends the heads-up before an option expires and its outcome, so this duty has nothing left to do.

## What it does

Nothing is read and no command runs. On its first check after it starts it sets its status to "Retired", sends one note in the owner's app language (English, Korean or Chinese) saying the venue skills do this now, and finishes.

## How it arrives

It is never filed by hand: no skill files `options-lifecycle` any more. Every `options-lifecycle` duty on an older version (`options-lifecycle@1` to `@12`) is moved onto `@13` by the registry's forced update, since it never spends; a fork (the owner's own edited code) is left alone. Its settings are unchanged, so every older duty's settings still fit. The venue skills also delete any `options-lifecycle` duty they find, without asking.
