# What each step signs, and who approves it

The account is a Deposit Wallet: a contract on Polygon that runs a `Batch` of calls only when its owner
wallet signs it. Polymarket's relayer pays the gas. bevo-server signs a Batch only in the shapes below,
each keeping money inside the owner's own wallets.

| Step | Signed by | What | Main wallet | Duty's own wallet (`autoExecute`) |
| --- | --- | --- | --- | --- |
| sign-in (`setup.mjs`) | wallet | Polymarket's sign-in message | card | no card |
| account (`setup.mjs`) | nothing | the relayer creates it | no card | no card |
| setup (`setup.mjs`) | wallet | Batch: approvals to Polymarket's exchanges, then the auto-claim approval last | as the server decides | no card |
| trading key (`setup.mjs`) | wallet | Batch: one call, grant the session key for 180 days | always a card | no card |
| trading login (`setup.mjs`) | trading key | Polymarket's login message, locally | no card | no card |
| auto-claim alone (`claim.mjs`; `setup.mjs` on a duty's wallet) | wallet | Batch: three approvals to the auto-redeemer | as the server decides | no card |
| bet, sell | trading key | one order, locally; sent from the owner's country | no card (the owner's yes in chat) | no card |
| claim one market | wallet | Batch: one redeem | as the server decides | no card |
| deposit | wallet | USDC transfer on Base to the account's deposit address | card | no card |
| withdraw | wallet | Batch: one pUSD transfer to Polymarket's bridge, which pays the wallet itself as USDC on Base; bevo-server asks the bridge for the same address before it signs | card | no card |
| revoke | wallet | Batch: one call, revoke the session key | as the server decides | no card |

- Every wallet signature carries its own idempotency key; the same key never signs twice.
- A Batch is signed once per key and kept until it lands; a retry resends the same signed Batch.
- Orders never leave except through the proxy in the owner's country.
