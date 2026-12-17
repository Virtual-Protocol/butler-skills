import {
  KEY_FLAGS,
  SkillError,
  badArgs,
  fromMicro,
  idempotencyKeyFrom,
  loadSigner,
  okEnvelope,
  parsePrice,
  parseArgs,
  parseUsdAmount,
  readCache,
  runScript,
  setWalletScope,
} from "./lib/common.mjs";
import { assertRegion, depositWalletOf, netFrom, readBalances } from "./lib/pm.mjs";
import { TARGET_FLAGS, placeMarketOrder, resolveTarget, sharesToSell } from "./lib/order.mjs";
import { requireTrading } from "./lib/vault.mjs";

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), {
    ...KEY_FLAGS,
    ...TARGET_FLAGS,
    shares: { type: "string" },
    percent: { type: "string" },
    all: { type: "boolean" },
    "min-price": { type: "string" },
  });
  const key = idempotencyKeyFrom(args, "sell");
  const picked = [args.shares !== undefined, args.percent !== undefined, args.all].filter(Boolean).length;
  if (picked !== 1) throw badArgs("pass exactly one of --shares N, --percent P or --all");
  const shares = args.shares !== undefined ? parseUsdAmount(args.shares, "shares", 2) : null;
  const percent = args.percent !== undefined ? parseUsdAmount(args.percent, "percent", 2) : null;
  if (percent !== null && percent > 100) throw badArgs("--percent is at most 100");
  const limit = parsePrice(args["min-price"], "min-price");
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const { agent, value } = await requireTrading(signerMod);
  setWalletScope(agent.walletScope);
  const owner = agent.signerWallet;
  const wallet = depositWalletOf(owner);
  await assertRegion(net, { allowBlocked: true });
  const target = await resolveTarget(net, args);
  const request = { side: "SELL", tokenId: target.tokenId, shares, percent, all: args.all, limit };
  let amount = 0;
  if (!readCache("orders", key)) {
    const { shares: held } = await readBalances(net, { wallet, tokenIds: [target.tokenId] });
    amount = sharesToSell({ heldMicro: held[target.tokenId], shares, percent, all: args.all });
    if (!(amount > 0)) {
      throw new SkillError("NOTHING_TO_SELL", "This wallet holds none of that outcome.", { hint: "Run account.mjs to see what is held.", data: { heldShares: fromMicro(held[target.tokenId]) } });
    }
    if (shares !== null && fromMicro(held[target.tokenId]) + 1e-9 < shares) {
      throw new SkillError("NOTHING_TO_SELL", `Only ${fromMicro(held[target.tokenId])} shares are held.`, { hint: "Sell at most what is held (--all sells everything)." });
    }
  }
  const fill = await placeMarketOrder({ net, agent, creds: value.clob, wallet, request, amount, key });
  return okEnvelope("done", {
    ...fill,
    market: target.market?.slug ?? null,
    question: target.market?.question ?? null,
    outcome: target.outcome,
    wallet: owner,
    depositWallet: wallet,
  });
}, { syncPlatforms: true });
