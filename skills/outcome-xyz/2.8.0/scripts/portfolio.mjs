#!/usr/bin/env node
// Read-only. One wallet's Outcome (Hyperliquid HIP-4) bets as portfolio/v1.
//
//   node portfolio.mjs --address 0x...              full envelope, bets only
//   node portfolio.mjs positions --address 0x...    bets held
//   node portfolio.mjs orders --address 0x...       open outcome orders (chat only)
//   node portfolio.mjs balances --address 0x...     Hyperliquid spot USDC (chat only)
//   The Butler also passes --walletid <walletId>; --wallet 0x... (deprecated) still reads that address.

import { runScript } from "./lib/common.mjs";
import { portfolioEnvelope } from "./lib/portfolio.mjs";

await runScript(async () => portfolioEnvelope(process.argv.slice(2)));
process.exitCode = 0;
