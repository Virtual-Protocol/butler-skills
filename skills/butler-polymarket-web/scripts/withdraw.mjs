import {
  KEY_FLAGS,
  SkillError,
  badArgs,
  currentCommand,
  floorCents,
  fromMicro,
  idempotencyKeyFrom,
  isPendingOwnerAction,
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
  BRIDGE_SUPPORT,
  MAX_WITHDRAW_USD,
  MIN_WITHDRAW_USD,
  baseUsdcBalance,
  bridgeQuote,
  bridgeTxFor,
  bridgeWithdrawAddress,
  depositWalletOf,
  netFrom,
  readBalances,
  withdrawToBaseCalls,
} from "./lib/pm.mjs";
import { BRIDGE_CHANGED, batchStatus, bridgeRecheck, publicBatch, runBatch } from "./lib/batch.mjs";
import { patchItem, readItem, relayerReady } from "./lib/vault.mjs";

const KIND = "withdrawToBase";
const POLL_MS = 30_000;
const DELAYED_MS = 30 * 60_000;
const IN_FLIGHT = new Set(["not_seen", "DEPOSIT_DETECTED", "PROCESSING", "ORIGIN_TX_CONFIRMED", "SUBMITTED"]);

async function safeBaseBalance(net, owner) {
  try {
    return await baseUsdcBalance(net, owner);
  } catch {
    return null;
  }
}

function landedOnBase(amount, before, now, rowSeen) {
  if (before === null || now === null) return false;
  const delta = now - before;
  if (delta < (amount * 95n) / 100n) return false;
  return rowSeen || delta <= (amount * 101n) / 100n;
}

async function watchBridge(net, rec) {
  const amount = BigInt(rec.amountMicro);
  const before = rec.baseBeforeMicro === null || rec.baseBeforeMicro === undefined ? null : BigInt(rec.baseBeforeMicro);
  const until = Date.now() + stepBudgetMs(POLL_MS);
  let last = { status: "not_seen", txHash: null, seen: false };
  for (;;) {
    try {
      last = await bridgeTxFor(net, rec.bridgeAddress, amount, rec.submittedAt);
    } catch {
      last = { ...last };
    }
    if (last.status === "COMPLETED" || last.status === "FAILED") break;
    if (before !== null) {
      const now = await safeBaseBalance(net, rec.owner);
      if (landedOnBase(amount, before, now, last.seen)) return { status: "COMPLETED", txHash: null, baseNowMicro: now };
    }
    if (Date.now() + 5_000 >= until) break;
    await sleep(5_000);
  }
  if (last.status === "COMPLETED" && before !== null) {
    const now = await safeBaseBalance(net, rec.owner);
    return { ...last, baseNowMicro: now };
  }
  return last;
}

function received(rec, baseNowMicro) {
  if (rec.baseBeforeMicro === null || rec.baseBeforeMicro === undefined || baseNowMicro === null || baseNowMicro === undefined) return null;
  const delta = BigInt(baseNowMicro) - BigInt(rec.baseBeforeMicro);
  return delta > 0n && delta <= BigInt(rec.amountMicro) ? fromMicro(delta) : null;
}

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), { ...KEY_FLAGS, amount: { type: "string" }, all: { type: "boolean" } });
  if ((args.amount === undefined) === !args.all) throw badArgs("pass --amount N or --all");
  const key = idempotencyKeyFrom(args, "withdraw");
  const asked = args.amount === undefined ? null : toMicro(parseUsdAmount(args.amount, "amount", 2));
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const probe = await signerMod.mainSigner({ idempotencyKey: `${key}:probe` });
  setWalletScope(probe.walletScope);
  const owner = probe.address;
  const wallet = depositWalletOf(owner);
  const batchKey = `${key}:withdraw`;
  const prior = readCache("batches", batchKey);
  if (prior && (prior.kind !== KIND || (asked !== null && BigInt(prior.amountMicro) !== asked) || prior.owner !== owner)) {
    throw new SkillError("KEY_REUSED", "This --idempotency-key already filed a different withdraw; nothing new was sent.", {
      hint: "Re-run it with its own amount to follow it, or use a NEW key for a new withdraw.",
    });
  }
  const { value } = await readItem(signerMod, owner);
  if (!relayerReady(value, owner)) {
    throw new SkillError("NEEDS_SETUP", "Polymarket sign-in is missing for this wallet.", { hint: "Run setup.mjs first.", status: "needs_setup" });
  }
  let extra;
  if (prior) {
    extra = { amountMicro: prior.amountMicro, bridgeAddress: prior.bridgeAddress, baseBeforeMicro: prior.baseBeforeMicro ?? null, quote: prior.quote ?? null, restUsd: prior.restUsd ?? null };
  } else {
    const { pusdMicro } = await readBalances(net, { wallet });
    const cash = fromMicro(pusdMicro);
    let want;
    let restUsd = null;
    if (args.all) {
      if (!(floorCents(cash) > 0)) throw new SkillError("NOTHING_TO_WITHDRAW", "Polymarket holds no cash to withdraw.", { hint: "Sell positions first (sell.mjs).", data: { cashUsd: cash } });
      want = Math.min(floorCents(cash), MAX_WITHDRAW_USD);
      if (floorCents(cash) > MAX_WITHDRAW_USD) restUsd = floorCents(cash - MAX_WITHDRAW_USD);
    } else {
      want = fromMicro(asked);
      if (want > MAX_WITHDRAW_USD) throw badArgs(`at most $${MAX_WITHDRAW_USD} per withdraw; run it again for the rest`);
    }
    if (want < MIN_WITHDRAW_USD) {
      throw new SkillError("AMOUNT_BELOW_MINIMUM", `The smallest Polymarket withdraw is $${MIN_WITHDRAW_USD}.`, {
        hint: `Nothing was sent. Withdraw at least $${MIN_WITHDRAW_USD}.`,
        data: { cashUsd: cash },
      });
    }
    if (want > cash + 1e-9) {
      throw new SkillError("INSUFFICIENT_CASH", `Polymarket holds $${cash} cash; $${want} was asked.`, { hint: "Withdraw at most the cash (--all takes it all).", data: { cashUsd: cash } });
    }
    const amountMicro = toMicro(want);
    const bridgeAddress = await bridgeWithdrawAddress(net, { wallet, owner });
    await patchItem(signerMod, owner, { bridge: { ...(value.bridge ?? {}), withdrawAddress: bridgeAddress } });
    const quote = await bridgeQuote(net, { amountMicro, owner });
    extra = { amountMicro: amountMicro.toString(), bridgeAddress, baseBeforeMicro: null, quote, restUsd };
  }
  const amountMicro = BigInt(extra.amountMicro);
  const amountUsd = fromMicro(amountMicro);
  const base = { amountUsd, to: owner, chain: "base", asset: "USDC", ...(extra.restUsd ? { restUsd: extra.restUsd } : {}) };
  const rest = extra.restUsd
    ? ` Only $${amountUsd} is in this withdraw (the $${MAX_WITHDRAW_USD} cap): the other $${extra.restUsd} stays on Polymarket. After this one, run withdraw.mjs again with a NEW --idempotency-key for the rest.`
    : "";
  const recheck = bridgeRecheck(net, { wallet, owner });
  const beforeSubmit = async (r) => {
    const why = await recheck(r);
    if (why) return why;
    const now = await safeBaseBalance(net, owner);
    return { baseBeforeMicro: now === null ? null : now.toString() };
  };
  let rec;
  try {
    rec = await runBatch({
      signerMod,
      net,
      relayer: value.relayer,
      owner,
      wallet,
      kind: KIND,
      calls: withdrawToBaseCalls(amountMicro, extra.bridgeAddress),
      key: batchKey,
      metadata: "Withdraw to the owner wallet on Base",
      approval: probe.walletScope === "main" ? "card" : "auto",
      extra,
      beforeSubmit,
      purpose: `Withdraw $${amountUsd} from Polymarket to this wallet as USDC on Base${extra.quote ? ` (≈ $${extra.quote.estOutputUsd} arrives)` : ""}`,
    });
  } catch (err) {
    if (isPendingOwnerAction(err) && err.resumable) {
      return okEnvelope("pending_owner_signature", {
        ...base,
        approvalId: err.approvalId ?? null,
        resume: err.resumeCommand ?? currentCommand(),
        next: `Tell the owner to approve the card, then run this same command again. Nothing has left Polymarket yet.${rest}`,
      });
    }
    throw err;
  }
  if (rec.state === "dead" && rec.why === BRIDGE_CHANGED) {
    throw new SkillError("BRIDGE_ADDRESS_CHANGED", "Polymarket's bridge gave a different address before sending; nothing was sent.", {
      hint: "Tell the owner nothing moved. A new attempt needs a NEW --idempotency-key.",
      data: publicBatch(rec),
    });
  }
  const status = batchStatus(rec);
  if (status === "pending_owner_signature") {
    return okEnvelope(status, { ...base, approvalId: rec.approvalId ?? null, next: `Tell the owner to approve the card, then run this same command again. Nothing has left Polymarket yet.${rest}` });
  }
  if (status !== "done") {
    return okEnvelope("in_progress", {
      ...base,
      arrived: false,
      batch: publicBatch(rec),
      next: `Polymarket's relayer has the withdraw but has not confirmed it. Nothing has arrived. Run this same command again in a minute; it never signs twice.${rest}`,
    });
  }
  if (!rec.confirmedAt) {
    rec = { ...rec, confirmedAt: Date.now() };
    writeCache("batches", batchKey, rec);
  }
  let seen = rec.arrival ?? null;
  if (!seen) {
    const got = await watchBridge(net, rec);
    if (got.status === "COMPLETED") {
      seen = { status: "COMPLETED", txHash: got.txHash ?? null, receivedUsd: received(rec, got.baseNowMicro) };
      rec = { ...rec, arrival: seen };
      writeCache("batches", batchKey, rec);
    } else if (got.status === "FAILED") {
      seen = { status: "FAILED", txHash: null, receivedUsd: null };
      rec = { ...rec, arrival: seen };
      writeCache("batches", batchKey, rec);
    } else {
      seen = { status: IN_FLIGHT.has(got.status) ? got.status : "not_seen" };
    }
  }
  if (seen.status === "COMPLETED") {
    return okEnvelope("arrived", {
      ...base,
      arrived: true,
      ...(seen.receivedUsd !== null && seen.receivedUsd !== undefined ? { receivedUsd: seen.receivedUsd } : {}),
      baseTxHash: seen.txHash ?? null,
      polygonTxHash: rec.hash ?? null,
      next: `It arrived: the USDC is in this wallet on Base.${rest}`,
    });
  }
  if (seen.status === "FAILED") {
    throw new SkillError("BRIDGE_FAILED", "Polymarket's bridge reports this withdraw as FAILED.", {
      hint: "Tell the owner the cash left Polymarket but the bridge failed it; give them the support link. Never withdraw again for this.",
      data: { ...base, bridge: { address: rec.bridgeAddress, status: "FAILED" }, polygonTxHash: rec.hash ?? null, support: BRIDGE_SUPPORT },
    });
  }
  const delayed = Date.now() - Number(rec.confirmedAt) > DELAYED_MS;
  return okEnvelope("on_the_way", {
    ...base,
    arrived: false,
    bridge: { address: rec.bridgeAddress, status: seen.status },
    polygonTxHash: rec.hash ?? null,
    ...(extra.quote ? { quote: extra.quote } : {}),
    ...(delayed ? { note: "BRIDGE_DELAYED", support: BRIDGE_SUPPORT } : {}),
    next: `${
      delayed
        ? "It left Polymarket and is on its way. It has NOT arrived. It is taking longer than usual: give the owner the support link, and run the same command again later."
        : "It left Polymarket and is on its way. It has NOT arrived. Run the same command again later."
    }${rest}`,
  });
}, { syncPlatforms: true });
