#!/usr/bin/env node
// AGENT-SIGNED, same-account move. Make sure spot USDC covers --amount by moving
// only the gap from perps ("") to spot with agentSendAsset (destination = the
// same main wallet; an agent cannot send to anyone else). Never changes the
// account mode; in unified mode there is nothing to move.
//
//   node ensure_spot.mjs --amount <usd> [--idempotency-key <key>]
//
// status: done | needs_deposit | needs_agent | authorization_timeout
// Not resumable: a card for repairing a lapsed key that times out is reported as
// authorization_timeout (nothing moved); re-run to file a new card.

import {
  runScript,
  parseArgs,
  okEnvelope,
  loadSigner,
  parseUsdAmount,
  readHlBalances,
  ensureAgent,
  moveUsdcInAccount,
  pendingTrap,
  ceilCents,
  round6,
  sleep,
  SkillError,
  SIGNER_FLAGS,
  idempotencyKeyFrom,
  scriptDeadline,
  PURPOSES,
} from "./lib/common.mjs";

runScript(async () => {
    const args = parseArgs(process.argv.slice(2), { ...SIGNER_FLAGS, amount: { type: "string", required: true } });
    const amount = parseUsdAmount(args.amount, "amount");
    const signerMod = await loadSigner();
    const idempotencyKey = idempotencyKeyFrom(args, "ensure_spot", { isDev: Boolean(signerMod.isDev) });
    const signer = await signerMod.mainSigner({ idempotencyKey, deadline: scriptDeadline(), purpose: PURPOSES.approveAgent });
    const main = signer.address;

    const hl = await readHlBalances(main);
    const base = { mainWallet: main, target: amount, abstraction: hl.abstraction };
    if (hl.unified) {
      if (hl.spotUsdcFree >= amount) return okEnvelope("done", { ...base, moved: 0, spotUsdcFree: hl.spotUsdcFree, note: "Unified account: spot and perps are one balance." });
      throw needsDeposit(amount, hl.spotUsdcFree, base);
    }
    if (hl.spotUsdcFree >= amount) return okEnvelope("done", { ...base, moved: 0, spotUsdcFree: hl.spotUsdcFree });

    const gap = ceilCents(amount - hl.spotUsdcFree);
    if (hl.perpsWithdrawable < gap) throw needsDeposit(amount, round6(hl.spotUsdcFree + hl.perpsWithdrawable), base);

    const { agent } = await ensureAgent({ signerMod, signer });

    await moveUsdcInAccount({
      agent,
      trap: pendingTrap(),
      main,
      sourceDex: "",
      destinationDex: "spot",
      amount: gap,
      errorData: { gap },
    });

    let after = null;
    for (let i = 0; i < 5; i++) {
      after = await readHlBalances(main);
      if (after.spotUsdcFree >= amount - 0.000001) break;
      await sleep(1_500);
    }
    return okEnvelope("done", { ...base, moved: gap, idempotencyKey, spotUsdcFree: after.spotUsdcFree, perpsWithdrawable: after.perpsWithdrawable });
});

function needsDeposit(amount, available, base) {
  return new SkillError("NEEDS_DEPOSIT", `Hyperliquid holds $${available} USDC in total; $${amount} is needed.`, {
    hint: "Run deposit.mjs --amount <at least 5> first.",
    status: "needs_deposit",
    data: base,
  });
}
