# Failures

| `error.code` | What happened | Do |
| --- | --- | --- |
| `GEOBLOCKED` | On a bet or deposit: Polymarket's region check says blocked, nothing was sent. On a sell: Polymarket refused the order for the region (`data.sent: true`, nothing traded) | Say "Polymarket isn't available for new bets in your country" (a sell: "Polymarket refused selling this from your country"). Do not retry. Nothing else. |
| `VENUE_BLOCKED_LOCALLY` | The owner's internet providers block Polymarket (`data.country`), so the proxy could not reach it. Nothing was sent (`data.sent: false`). `status.mjs` shows it as `blocked_locally` | Never bet, sell or deposit, and never retry a bet. Never suggest a VPN or another country. `data.moneyOut: true`: money already on Polymarket can still come out, so run `status.mjs`, then `setup.mjs` if `next.step` says `setup` (it makes only the sign-in key and the account, `ready_money_out`), then `withdraw.mjs` or `claim.mjs`. `data.moneyOut: false`: say the money is safe on Polymarket and stop. |
| `EXIT_MISMATCH` | Polymarket saw a different country than the proxy's | Nothing was sent. Try once more in a minute; then say trading is unavailable now. |
| `COUNTRY_UNKNOWN` | The owner's country is not known or too old | Ask the owner to open the Bevo app once, then try again. |
| `PROXY_OFF` | The country proxy is off for this Butler | Say Polymarket trading is unavailable right now. Never another way. |
| `RATE_LIMITED` | Too many requests | Wait a few minutes; try once more. |
| `VENUE_DOWN` | Polymarket or the network did not answer | Try again in a minute. For a money step, re-run the SAME command. |
| `VENUE_REFUSED` | Polymarket answered no | Say why (`message`). A new attempt needs a new key. |
| `ORDER_UNKNOWN` | The order may have reached Polymarket | Never a new key. Re-run the same command (look-up only), then `account.mjs`. |
| `NOT_FILLED` | Nothing matched at the allowed price | Nothing traded. Ask before trying again. |
| `KEY_REUSED` | The key already ran a different ask | Run `account.mjs`; a new ask needs a new key. |
| `NEEDS_SETUP` | No trading key, login or sign-in | `setup.mjs`, then retry once. |
| `SESSION_EXPIRED` | The 180-day trading key ran out | `setup.mjs` (one card on the main wallet). |
| `RELAYER_KEY_INVALID` | Polymarket refused the relayer key | `setup.mjs` signs in again and makes a new one. |
| `INSUFFICIENT_CASH` | Polymarket cash is short | Deposit, or bet or withdraw less. |
| `INSUFFICIENT_FUNDS` | Not enough USDC on Base for a deposit | Tell the owner how much is missing. |
| `AMOUNT_BELOW_MINIMUM` | A bet under $1, or a deposit or withdraw under $3 | Nothing was sent. Say the minimum and ask the owner; never raise the amount yourself. |
| `BRIDGE_UNAVAILABLE` | Polymarket's bridge did not answer (also the signer's `POLYMARKET_BRIDGE_UNAVAILABLE`) | Nothing was sent. Re-run the SAME command in a few minutes. |
| `BRIDGE_UNTRUSTED` | The bridge gave an address that is not checksummed, is zero, or is one of this wallet's own | Nothing was sent. Tell the owner; do not retry. |
| `POLYMARKET_BRIDGE_REFUSED`, `POLYMARKET_BRIDGE_UNTRUSTED` | The signer would not trust the bridge's answer | Nothing was sent. Tell the owner; do not retry. |
| `BRIDGE_ADDRESS_CHANGED` | The bridge gave a different address just before sending | Nothing was sent. Tell the owner; a new attempt needs a new key. |
| `BRIDGE_FAILED` | The cash left Polymarket but the bridge failed it | Never withdraw again for it. Give the owner `data.support`. |
| `NOTHING_TO_SELL`, `NOTHING_TO_WITHDRAW` | Nothing held | Say so. |
| `MARKET_CLOSED`, `NOT_RESOLVED` | The market is closed, or not resolved yet | Say so; `claim.mjs` after it resolves. |
| `NOT_SUPPORTED` | A market type paid by auto-claim only | `claim.mjs --auto-claim on` if it is off. |
| `OWNER_DECLINED` | The owner rejected or let the card expire | Nothing happened. Ask before trying again. |
| `CARD_EXPIRED` | A setup card ended before it was signed | Nothing was sent. Run setup.mjs again (same key): it files one new card. |
| `DUTY_RUNS_ITSELF` | setup or deposit was run for a duty's wallet outside the duty | Nothing was sent. Never run them for a duty; tell the owner to approve the card the duty filed. |
| `AUTHORIZATION_TIMEOUT` | No card answer in time | Nothing happened; a new key if still wanted. |
| `VAULT_PENDING`, `VAULT_UNAVAILABLE` | The Butler's vault is not ready | `setup.mjs` makes a fresh key; else retry in a minute. |
| `SIGNER_OUTDATED` | The Butler runs an older image | The Butler needs a redeploy; tell the owner. |
| `IDEMPOTENCY_KEY_REQUIRED`, `BAD_ARGS` | The command was wrong | Fix it from `references/commands.md`. |
| `UNEXPECTED` | Anything else | Run `status.mjs` before anything that moves money. |

Never: retry a money step with a new key after an unknown outcome, deposit twice for one ask, sign a
message or approval the scripts did not ask for, or offer a way around a blocked region.
