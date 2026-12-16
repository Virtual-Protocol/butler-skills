# Local test with dev/local-signer.mjs

`dev/local-signer.mjs` stands in for the container's signer so the scripts run from a laptop. It is never
published (only `scripts/`, `references/` and the npm pair reach a Butler).

What it does:

- `mainSigner` signs with `DEV_MAIN_PRIVATE_KEY`, only DepositWallet Batches for that wallet's own
  Deposit Wallet, and a withdrawal only back to that wallet. It sends only Base USDC transfers, at most
  `DEV_MAX_USD` (default 10). Every signature is idempotent per key (`dev/.ledger.json`).
- `devSignMessage` signs Polymarket's sign-in with the same key (in the container this is
  `acp wallet sign-message`).
- `agentKey` and the vault helpers keep the trading key, relayer key and login in `dev/.vault.json`
  (0600, gitignored).
- `venueFetch(url, { needProxy: true })` goes to `proxyFetch`; without `needProxy` it is a plain
  `fetch`. `proxyFetch` is a **direct** call from the laptop, tagged with `DEV_PROXY_COUNTRY`. Use it only
  from a country where Polymarket is allowed; the region check still runs and refuses when the country
  differs.

## Setup

Use a throwaway EOA that holds a few dollars of USDC on Base. Never a real owner key.

```sh
cd <the skill worktree>
npm ci --ignore-scripts
export BEVO_SIGNER="$PWD/dev/local-signer.mjs"
export POLYMARKET_MAIN_WALLET=0xYourThrowawayAddress
export DEV_MAIN_PRIVATE_KEY=...        # paste into the shell only; never commit
export DEV_PROXY_COUNTRY=MY            # the country this laptop is in
```

## Run, in this order

```sh
node scripts/status.mjs --need 1
node scripts/setup.mjs --idempotency-key dev-setup-1
node scripts/status.mjs --need 1
node scripts/markets.mjs --trending
node scripts/portfolio.mjs --address "$POLYMARKET_MAIN_WALLET"
```

Money steps (small amounts, one at a time; each prints one JSON):

```sh
node scripts/deposit.mjs --amount 3 --idempotency-key dev-dep-1
node scripts/bet.mjs --market <slug> --outcome Yes --usd 1 --idempotency-key dev-bet-1
node scripts/bet.mjs --market <slug> --outcome Yes --usd 1 --idempotency-key dev-bet-1
node scripts/sell.mjs --market <slug> --outcome Yes --all --idempotency-key dev-sell-1
node scripts/withdraw.mjs --all --idempotency-key dev-wd-1
node scripts/revoke.mjs --idempotency-key dev-rev-1
```

The second `bet.mjs` with the same key must answer `replayed: true` and send nothing. `SKILL_DEBUG=1`
prints stacks on stderr. Script state (signed orders and Batches) is under `$HOME/.cache/polymarket/`.
