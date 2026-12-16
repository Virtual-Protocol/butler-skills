# Credentials

Everything lives in one vault item per wallet, `polymarket.<wallet>`, in the Butler's private vault.
Scripts read and write it; you never fetch, print, paste or describe a value.

| Field | What it is | Can it move money? |
| --- | --- | --- |
| `agent_key` | the trading key: a session key made by the Butler, granted by the wallet for 180 days, scope CLOB | It can buy and sell in this account. It can never withdraw or send. |
| `clob` | the trading login, made by the trading key itself | No. It only lets the trading key's orders through. |
| `relayer` | Polymarket's relayer key for this wallet, made after its sign-in | No. Every Batch also needs the wallet's own signature. |
| `session` | when the grant ends, and its transaction | No. |
| `bridge` | `depositAddress` (money on its way in) and `withdrawAddress` (Polymarket's bridge address that pays this wallet on Base) | No. |

- The trading key is the new trust: anyone with the container shell could read it and trade the
  account's cash away. That is why its grant from the owner's main wallet is always a card.
- A vault waiting for the owner's phone (`VAULT_PENDING`) has no key here; `setup.mjs` makes a fresh one.
- `revoke.mjs` revokes the grant on chain and forgets the key and the login.
- Only Polymarket's sign-in message, the Batches listed in `references/actions.md` and the trading key's
  own orders and login are ever signed.
