import {
  KEY_FLAGS,
  SkillError,
  assertDutyRunsItself,
  fromMicro,
  idempotencyKeyFrom,
  loadSigner,
  okEnvelope,
  parseArgs,
  parseUsdAmount,
  readCache,
  runScript,
  setWalletScope,
  sleep,
  stepBudgetMs,
  toMicro,
  writeCache,
} from "./lib/common.mjs";
import {
  BASE_CHAIN_ID,
  BASE_USDC,
  MIN_DEPOSIT_USD,
  assertRegion,
  baseUsdcBalance,
  bridgeDepositAddress,
  depositWalletOf,
  netFrom,
  readBalances,
  usdcTransferData,
} from "./lib/pm.mjs";
import { patchItem } from "./lib/vault.mjs";

const CREDIT_WAIT_MS = 90_000;

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), { ...KEY_FLAGS, amount: { type: "string", required: true } });
  const key = idempotencyKeyFrom(args, "deposit");
  const amount = parseUsdAmount(args.amount, "amount", 2);
  if (amount < MIN_DEPOSIT_USD) {
    throw new SkillError("AMOUNT_BELOW_MINIMUM", `The smallest Polymarket deposit is $${MIN_DEPOSIT_USD}.`, { hint: `Deposit at least $${MIN_DEPOSIT_USD}.` });
  }
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const signer = await signerMod.mainSigner({ idempotencyKey: `${key}:dep`, skill: "polymarket" });
  setWalletScope(signer.walletScope);
  assertDutyRunsItself(signer.walletScope);
  const owner = signer.address;
  const wallet = depositWalletOf(owner);
  const amountMicro = toMicro(amount);
  let rec = readCache("deposits", key);
  if (rec && (rec.amountMicro !== amountMicro.toString() || rec.owner !== owner)) {
    throw new SkillError("KEY_REUSED", "This --idempotency-key already filed a different deposit; nothing new was sent.", { hint: "Use a NEW key for a new deposit." });
  }
  if (!rec) {
    await assertRegion(net);
    const baseHeld = await baseUsdcBalance(net, owner);
    if (baseHeld < amountMicro) {
      throw new SkillError("INSUFFICIENT_FUNDS", `This wallet holds $${fromMicro(baseHeld)} USDC on Base; the deposit needs $${amount}.`, {
        hint: "Nothing was sent. The wallet needs that much USDC on Base first, or deposit less.",
        data: { baseUsdc: fromMicro(baseHeld) },
      });
    }
    const evm = await bridgeDepositAddress(net, wallet);
    await patchItem(signerMod, owner, { bridge: { depositAddress: evm } });
    const { pusdMicro } = await readBalances(net, { wallet });
    rec = { owner, wallet, evm, amountMicro: amountMicro.toString(), baselineMicro: pusdMicro.toString(), state: "built" };
    writeCache("deposits", key, rec);
  }
  if (!rec.sent || (!rec.sent.hash && rec.sent.status === "manual_signing_required")) {
    const sent = await signer.sendTransaction({
      chainId: BASE_CHAIN_ID,
      to: BASE_USDC,
      data: usdcTransferData(rec.evm, BigInt(rec.amountMicro)),
      purpose: `Deposit $${fromMicro(rec.amountMicro)} USDC to your Polymarket account`,
    });
    rec = { ...rec, sent: { hash: sent.hash ?? null, status: sent.status ?? null, approvalId: sent.approvalId ?? null }, state: sent.status === "manual_signing_required" && !sent.hash ? "card" : "sent" };
    writeCache("deposits", key, rec);
  }
  const base = { amountUsd: fromMicro(rec.amountMicro), depositWallet: rec.wallet, bridgeAddress: rec.evm, chain: "base" };
  if (rec.state === "card") {
    return okEnvelope("deposit_card", {
      ...base,
      approvalId: rec.sent.approvalId,
      next: "A card for the owner. After they approve it, run status.mjs: the cash shows on Polymarket 1-2 minutes later. Never deposit again for this.",
    });
  }
  const want = BigInt(rec.baselineMicro) + (BigInt(rec.amountMicro) * 90n) / 100n;
  const until = Date.now() + stepBudgetMs(CREDIT_WAIT_MS);
  let cash = 0n;
  for (;;) {
    cash = (await readBalances(net, { wallet })).pusdMicro;
    if (cash >= want || Date.now() + 6_000 >= until) break;
    await sleep(6_000);
  }
  return okEnvelope(cash >= want ? "credited" : "crediting", {
    ...base,
    txHash: rec.sent.hash,
    cashUsd: fromMicro(cash),
    next: cash >= want ? "Ready to bet." : "Sent; Polymarket credits it in 1-2 minutes. Run status.mjs; never deposit again for this.",
  });
}, { syncPlatforms: true });
