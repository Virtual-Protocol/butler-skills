import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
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
  TX_DEAD,
  TX_DONE,
  baseUsdcBalance,
  bridgeQuote,
  bridgeTxFor,
  bridgeWithdrawAddress,
  depositWalletOf,
  netFrom,
  readBalances,
  relayerTx,
  withdrawToBaseCalls,
} from "./lib/pm.mjs";
import { BRIDGE_CHANGED, batchStatus, bridgeRecheck, lastJsonObject, publicBatch, runBatch } from "./lib/batch.mjs";
import { patchItem, readItem, relayerReady } from "./lib/vault.mjs";

const KIND = "withdrawToBase";
const POLL_MS = 30_000;
const DELAYED_MS = 30 * 60_000;
const EXPECT_MS = 10 * 60_000;
const START_TIMEOUT_MS = 20_000;
const SELF = fileURLToPath(import.meta.url);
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

const stageUpdate = (index, state, tx = null) => ({ stage: { index, state, ...(tx ? { tx } : {}) } });

function pictureFor(rec, { relayer, bridge, baseNowMicro }) {
  const amount = { amount: String(fromMicro(BigInt(rec.amountMicro))), symbol: "USDC" };
  const out = [];
  if (rec.state === "dead" || rec.state === "failed" || (relayer && TX_DEAD.has(relayer.state))) {
    const why = rec.why ?? relayer?.error ?? "the relayer did not run it";
    out.push({
      ...stageUpdate(0, "failed"),
      failure: { moneyAt: "source", moneyAtLabel: "Polymarket", amount, reasonCode: "withdrawFailed", reason: `Polymarket did not run it: ${why}`.slice(0, 300) },
    });
    return { updates: out, final: true };
  }
  const confirmed = rec.state === "confirmed" || relayer?.state === TX_DONE;
  if (!confirmed) {
    out.push(stageUpdate(0, "active"));
    return { updates: out, final: false };
  }
  const hash = rec.hash ?? relayer?.hash ?? null;
  const polygon = typeof hash === "string" && /^0x[0-9a-fA-F]{64}$/.test(hash) ? { hash, chainId: 137 } : null;
  out.push(stageUpdate(0, "done"));
  const arrival = rec.arrival ?? bridge;
  const before = rec.baseBeforeMicro === null || rec.baseBeforeMicro === undefined ? null : BigInt(rec.baseBeforeMicro);
  const now = baseNowMicro === null || baseNowMicro === undefined ? null : BigInt(baseNowMicro);
  const landed = arrival?.status === "COMPLETED" || (now !== null && landedOnBase(BigInt(rec.amountMicro), before, now, arrival?.seen === true));
  if (arrival?.status === "FAILED") {
    out.push({
      ...stageUpdate(1, "failed"),
      failure: { moneyAt: "inTransit", moneyAtLabel: "Polymarket bridge", amount, reasonCode: "bridgeFailed", reason: `Polymarket's bridge reports this withdraw as FAILED. Support: ${BRIDGE_SUPPORT}` },
    });
    return { updates: out, final: true };
  }
  if (landed) {
    const got = received(rec, now === null ? null : now.toString()) ?? rec.arrival?.receivedUsd ?? null;
    const baseHash = arrival?.txHash;
    const baseTx = typeof baseHash === "string" && /^0x[0-9a-fA-F]{64}$/.test(baseHash) ? { hash: baseHash, chainId: 8453 } : null;
    out.push({ ...stageUpdate(1, "done", baseTx), ...(got ? { received: { amount: String(got), symbol: "USDC" } } : {}) });
    return { updates: out, final: true };
  }
  out.push(stageUpdate(1, "waiting", polygon));
  return { updates: out, final: false };
}

async function checkWithdraw(key) {
  const last = process.env.BEVO_ACTIVITY_LAST === "1";
  const rec = readCache("batches", `${key}:withdraw`);
  if (!rec || rec.kind !== KIND) {
    if (last) return { updates: [], expectBy: null, final: false };
    throw new SkillError("NOT_SUBMITTED", "No withdraw was filed under this key; nothing to read.");
  }
  const expectBy = rec.submittedAt ? new Date(Number(rec.submittedAt) + EXPECT_MS).toISOString() : null;
  const submitted = Boolean(rec.txId) || rec.state === "confirmed" || rec.state === "failed" || rec.state === "dead";
  if (!submitted) {
    if (last) return { updates: [], expectBy, final: false };
    throw new SkillError("NOT_SUBMITTED", "This withdraw has not reached the relayer yet; nothing to read.");
  }
  const net = netFrom(await loadSigner());
  const seen = { relayer: null, bridge: null, baseNowMicro: null };
  try {
    if (rec.txId && rec.state !== "dead" && rec.state !== "failed") {
      seen.relayer = await relayerTx(net, rec.txId);
      if (!seen.relayer) throw new SkillError("UNEXPECTED", "Polymarket's relayer does not know this transaction yet.");
    }
    const confirmed = rec.state === "confirmed" || seen.relayer?.state === TX_DONE;
    if (confirmed && !rec.arrival) {
      seen.bridge = await bridgeTxFor(net, rec.bridgeAddress, BigInt(rec.amountMicro), rec.submittedAt);
      seen.baseNowMicro = await safeBaseBalance(net, rec.owner);
    }
  } catch (err) {
    if (!last) throw err;
  }
  const picture = pictureFor(rec, seen);
  return { updates: picture.updates, expectBy, final: picture.final };
}

function startLiveActivity(envelope, { key, rec, amountUsd, watching }) {
  if (!rec.txId && rec.state !== "confirmed") return envelope;
  try {
    const spec = {
      title: { key: "withdraw", venue: "Polymarket" },
      stages: [{ key: "withdraw", venue: "Polymarket" }, { key: "bridge", chain: "Base" }],
      expectMinutes: 10,
      amount: { amount: String(amountUsd), symbol: "USDC" },
      sourceLabel: "Polymarket",
      route: { from: "Polymarket", to: "Your wallet on Base" },
    };
    const approval = /^\d+$/.test(String(rec.approvalId ?? "")) ? ["--approval-id", String(rec.approvalId)] : [];
    const argv = [
      "start",
      "--ref",
      `pm:${key}:withdraw`,
      "--spec",
      JSON.stringify(spec),
      ...approval,
      "--watch",
      "--every",
      "20",
      "--deadline-min",
      "45",
      "--",
      "node",
      SELF,
      "--check",
      "--idempotency-key",
      key,
    ];
    const res = spawnSync("bevo-activity", argv, { encoding: "utf8", timeout: START_TIMEOUT_MS, stdio: ["ignore", "pipe", "ignore"] });
    if (res.error || res.status !== 0) return envelope;
    const got = lastJsonObject(res.stdout);
    if (got?.ok !== true || got.enabled !== true || !got.activityId || typeof got.watch?.next !== "string") return envelope;
    return {
      ...envelope,
      data: { ...envelope.data, next: `${watching} ${got.watch.next}`, liveActivity: { activityId: got.activityId } },
    };
  } catch {
    return envelope;
  }
}

const CHECKING = process.argv.slice(2).includes("--check");

if (CHECKING) {
  await runScript(
    async () => {
      const args = parseArgs(process.argv.slice(2), { ...KEY_FLAGS, amount: { type: "string" }, all: { type: "boolean" }, check: { type: "boolean" } });
      return { ok: true, ...(await checkWithdraw(idempotencyKeyFrom(args, "withdraw"))) };
    },
    { bare: true },
  );
}

if (!CHECKING) await runScript(async () => {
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
    const envelope = okEnvelope("in_progress", {
      ...base,
      arrived: false,
      batch: publicBatch(rec),
      next: `Polymarket's relayer has the withdraw but has not confirmed it. Nothing has arrived. Run this same command again in a minute; it never signs twice.${rest}`,
    });
    const watching = `Polymarket's relayer has the withdraw but has not confirmed it. Nothing has arrived.${rest}`;
    return probe.walletScope === "main" ? startLiveActivity(envelope, { key, rec, amountUsd, watching }) : envelope;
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
  const onTheWay = okEnvelope("on_the_way", {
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
  const watching = `${
    delayed
      ? "It left Polymarket and is on its way. It has NOT arrived. It is taking longer than usual: give the owner the support link."
      : "It left Polymarket and is on its way. It has NOT arrived."
  }${rest}`;
  return probe.walletScope === "main" ? startLiveActivity(onTheWay, { key, rec, amountUsd, watching }) : onTheWay;
}, { syncPlatforms: true });
