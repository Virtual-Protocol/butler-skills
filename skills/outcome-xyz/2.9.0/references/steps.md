# Procedure step details

Opened from `SKILL.md` § Procedure.

## Status

`status.mjs --need <usd>` answers `data.next.status`:

- `needs_deposit`: deposit (step 2) with `next.suggestedDepositUsdc`.
- `needs_agent`: set up the trading key (step 3); `--rotate` only for `AGENT_EXPIRING`. `VAULT_UNAVAILABLE`: retry in a minute.
- `needs_spot`: step 4 with `next.suggestedSpotAmount`.
- `ready`: step 5. If `next.code` is `AGENT_EXPIRING`, first ask the owner to renew.

After steps 2-4, run status again.

## Trading key

Plain `setup_agent.mjs`: a key Hyperliquid lists gives `alreadyApproved: true`; none or an invalid one makes a fresh key with one wallet signature. `--rotate` replaces it at once: only to renew, on your owner's yes.

## Retire

`revoke_agent.mjs` only after the withdrawal landed and no orders are open. A throwaway approval stays under our name (`placeholder: true`) until the next setup replaces it; other names (`ours: false`) are not ours.

## Portfolio commands

| Command | Prints |
|---|---|
| `portfolio.mjs --address 0x...` | the full envelope: bets only, `availableUsd: null`, `orders: null` |
| `portfolio.mjs positions --address 0x...` | the bets held |
| `portfolio.mjs orders --address 0x...` | open Outcome orders (chat only) |
| `portfolio.mjs balances --address 0x...` | Hyperliquid spot USDC (chat only) |

The Butler's sync also passes `--walletid <walletId>`; the read uses `--address` only. A lone `--wallet 0x...` (deprecated) still reads that address. "My positions on Outcome": run `positions` for the owner's wallet and quote this turn's output; for orders or cash run `orders` or `balances`.
