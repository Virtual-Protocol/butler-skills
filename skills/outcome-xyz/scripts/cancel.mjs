#!/usr/bin/env node
// AGENT-SIGNED. Cancel one resting outcome order, or all of them.
//
//   node cancel.mjs --order-id <oid> [--market <id>] [--idempotency-key <key>]
//   node cancel.mjs --all [--market <id>] [--idempotency-key <key>]
//
// status: done | needs_agent | authorization_timeout   (not resumable)

import {
  classifyCancelStatuses,
  isLiveOrderStatus,
  venueOrderStatus,
  runScript,
  parseArgs,
  okEnvelope,
  loadSigner,
  createHip4,
  ensureAgent,
  hip4AgentSigner,
  pendingTrap,
  exchangeSkillError,
  SkillError,
  SIGNER_FLAGS,
  idempotencyKeyFrom,
  scriptDeadline,
  PURPOSES,
} from "./lib/common.mjs";

runScript(async () => {
    const args = parseArgs(process.argv.slice(2), {
      ...SIGNER_FLAGS,
      market: { type: "string" },
      "order-id": { type: "string" },
      all: { type: "boolean" },
    });
    if (Boolean(args["order-id"]) === args.all) throw new SkillError("BAD_ARGS", "Pass exactly one of --order-id <oid> or --all");
    if (args["order-id"] && !/^\d+$/.test(args["order-id"])) throw new SkillError("BAD_ARGS", "--order-id must be numeric");
    if (args.market && !/^\d+$/.test(args.market)) throw new SkillError("BAD_ARGS", "--market must be numeric");
    const signerMod = await loadSigner();
    const idempotencyKey = idempotencyKeyFrom(args, "cancel", { isDev: Boolean(signerMod.isDev) });
    const signer = await signerMod.mainSigner({ idempotencyKey, deadline: scriptDeadline(), purpose: PURPOSES.approveAgent });
    const main = signer.address;

    const hip4 = await createHip4();
    try {
      const { parseSideCoin } = await import("@outcome.xyz/hip4");
      const open = (await hip4.account.fetchOpenOrders(main))
        .filter((o) => /^#\d+$/.test(o.coin) && parseSideCoin(o.coin))
        .map((o) => ({ ...o, marketId: String(parseSideCoin(o.coin).outcomeId) }))
        .filter((o) => !args.market || o.marketId === args.market);

      const targets = args.all ? open : open.filter((o) => String(o.oid) === args["order-id"]);
      if (targets.length === 0) {
        if (args.all) return okEnvelope("done", { cancelled: [], failed: [], alreadyDone: false, note: "No open outcome orders." });
        const venueStatus = await venueOrderStatus(main, Number(args["order-id"]));
        if (venueStatus && !isLiveOrderStatus(venueStatus)) {
          return okEnvelope("done", { cancelled: [], failed: [], alreadyDone: true, orderId: args["order-id"], venueStatus });
        }
        throw new SkillError("ORDER_NOT_FOUND", `Order ${args["order-id"]} is not open (unknown, or in another market).`, {
          hint: "Check account.mjs.",
          data: { orderId: args["order-id"], venueStatus },
        });
      }

      const { agent } = await ensureAgent({ signerMod, signer });

      const trap = pendingTrap();
      await hip4.auth.initAuth(main, hip4AgentSigner(agent, trap));
      let res;
      try {
        // Always pass outcome: without it the SDK cancels on side 0's asset.
        res = await hip4.trading.cancelOrder(targets.map((o) => ({ marketId: o.marketId, orderId: String(o.oid), outcome: o.coin })));
      } catch (err) {
        trap.check(agent);
        throw exchangeSkillError(err?.message ?? String(err));
      }
      trap.check(agent);
      if (res.status !== "ok") {
        throw exchangeSkillError(typeof res.response === "string" ? res.response : JSON.stringify(res.response ?? null));
      }
      const { results, cancelled, alreadyDone, failed } = classifyCancelStatuses(targets, res.response?.data?.statuses ?? []);
      if (failed.length === results.length) throw exchangeSkillError(failed[0].error, { results });
      return okEnvelope("done", {
        cancelled,
        failed,
        alreadyDone: cancelled.length === 0 && alreadyDone.length > 0,
        ...(alreadyDone.length ? { alreadyDoneOrders: alreadyDone } : {}),
      });
    } finally {
      hip4.destroy();
    }
});
