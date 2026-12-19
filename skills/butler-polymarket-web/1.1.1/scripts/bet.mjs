import {
  KEY_FLAGS,
  SkillError,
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
import { TARGET_FLAGS, placeMarketOrder, resolveTarget } from "./lib/order.mjs";
import { requireTrading } from "./lib/vault.mjs";

const MIN_BET_USD = 1;

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), { ...KEY_FLAGS, ...TARGET_FLAGS, usd: { type: "string", required: true }, "max-price": { type: "string" } });
  const key = idempotencyKeyFrom(args, "bet");
  const usd = parseUsdAmount(args.usd, "usd", 2);
  if (usd < MIN_BET_USD) {
    throw new SkillError("AMOUNT_BELOW_MINIMUM", `The smallest Polymarket bet is $${MIN_BET_USD}.`, {
      hint: `Nothing was sent. Ask your owner for a bet of at least $${MIN_BET_USD}; never raise the amount yourself.`,
      data: { minUsd: MIN_BET_USD, askedUsd: usd },
    });
  }
  const limit = parsePrice(args["max-price"], "max-price");
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const { agent, value } = await requireTrading(signerMod);
  setWalletScope(agent.walletScope);
  const owner = agent.signerWallet;
  const wallet = depositWalletOf(owner);
  await assertRegion(net);
  const target = await resolveTarget(net, args);
  const request = { side: "BUY", tokenId: target.tokenId, usd, limit };
  if (!readCache("orders", key)) {
    const { pusdMicro } = await readBalances(net, { wallet });
    const cash = fromMicro(pusdMicro);
    if (cash + 1e-9 < usd) {
      throw new SkillError("INSUFFICIENT_CASH", `Polymarket holds $${cash} cash; this bet needs $${usd}.`, {
        hint: "Nothing was sent. Deposit first (deposit.mjs), or bet less.",
        status: "needs_deposit",
        data: { cashUsd: cash, needUsd: usd },
      });
    }
  }
  const fill = await placeMarketOrder({ net, agent, creds: value.clob, wallet, request, amount: usd, key });
  return okEnvelope("done", {
    ...fill,
    market: target.market?.slug ?? null,
    question: target.market?.question ?? null,
    outcome: target.outcome,
    wallet: owner,
    depositWallet: wallet,
  });
}, { syncPlatforms: true });
