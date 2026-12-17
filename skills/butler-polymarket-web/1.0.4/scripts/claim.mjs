import { KEY_FLAGS, SkillError, badArgs, idempotencyKeyFrom, loadSigner, okEnvelope, parseArgs, runScript, setWalletScope } from "./lib/common.mjs";
import { autoRedeemCalls, depositWalletOf, isV2PositionId, marketBySlug, netFrom, positionsOf, readSetupState, redeemCalls } from "./lib/pm.mjs";
import { batchStatus, publicBatch, runBatch } from "./lib/batch.mjs";
import { readItem, relayerReady } from "./lib/vault.mjs";

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), { ...KEY_FLAGS, market: { type: "string" }, "auto-claim": { type: "string" } });
  if ((args.market === undefined) === (args["auto-claim"] === undefined)) throw badArgs("pass --market <slug> or --auto-claim on");
  if (args["auto-claim"] !== undefined && args["auto-claim"] !== "on") {
    throw badArgs("--auto-claim takes only on: turning it off is not something Butler signs");
  }
  const key = idempotencyKeyFrom(args, "claim");
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const probe = await signerMod.mainSigner({ idempotencyKey: `${key}:probe` });
  setWalletScope(probe.walletScope);
  const owner = probe.address;
  const wallet = depositWalletOf(owner);
  const { value } = await readItem(signerMod, owner);
  if (!relayerReady(value, owner)) {
    throw new SkillError("NEEDS_SETUP", "Polymarket sign-in is missing for this wallet.", { hint: "Run setup.mjs first.", status: "needs_setup" });
  }
  if (args["auto-claim"] === "on") {
    const chain = await readSetupState(net, wallet);
    if (chain.autoClaim) return okEnvelope("done", { autoClaim: true, alreadyOn: true });
    const rec = await runBatch({
      signerMod,
      net,
      relayer: value.relayer,
      owner,
      wallet,
      kind: "autoRedeem",
      calls: autoRedeemCalls(),
      key: `${key}:autoclaim`,
      metadata: "Enable auto-redeem",
      purpose: "Let Polymarket claim your winnings automatically",
    });
    return okEnvelope(batchStatus(rec), { autoClaim: rec.state === "confirmed", batch: publicBatch(rec) });
  }
  const market = await marketBySlug(net, args.market);
  if (!market.conditionId) throw new SkillError("UNEXPECTED", "The market has no condition id.");
  if (market.outcomes.some((o) => isV2PositionId(o.tokenId))) {
    throw new SkillError("NOT_SUPPORTED", "This market type is claimed by Polymarket's auto-claim only.", { hint: "Run claim.mjs --auto-claim on if it is off; the winnings then arrive by themselves." });
  }
  const held = (await positionsOf(net, wallet)).filter((p) => p.conditionId === market.conditionId);
  if (held.length === 0) return okEnvelope("done", { market: market.slug, claimed: false, reason: "nothing of this market is held (already claimed, or auto-claim took it)" });
  if (!held.some((p) => p.redeemable)) {
    throw new SkillError("NOT_RESOLVED", "This market has not resolved yet; nothing can be claimed.", { hint: "Sell instead (sell.mjs) or wait for the result." });
  }
  const rec = await runBatch({
    signerMod,
    net,
    relayer: value.relayer,
    owner,
    wallet,
    kind: "redeem",
    calls: redeemCalls(market.conditionId, market.negRisk),
    key: `${key}:redeem`,
    metadata: `Redeem ${market.slug}`.slice(0, 200),
    purpose: `Claim your Polymarket winnings: ${market.question}`.slice(0, 140),
  });
  return okEnvelope(batchStatus(rec), {
    market: market.slug,
    claimed: rec.state === "confirmed",
    expectedUsd: held.reduce((s, p) => s + (p.valueUsd ?? 0), 0),
    batch: publicBatch(rec),
  });
}, { syncPlatforms: true });
