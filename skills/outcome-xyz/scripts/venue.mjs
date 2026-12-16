#!/usr/bin/env node
// Duty-wallet teardown for the Butler (SKILL_STANDARD venue block). Prints ONE venue JSON object.
//
//   node venue.mjs precheck --walletid <id> --address <0x...> [--json]
//       read-only, by --address; no signer, no installed package
//   node venue.mjs withdraw --walletid <id> --address <0x...> (--all|--cash) [--json] [--idempotency-key <key>]
//       AGENT-SIGNED, only as the wallet the Butler pinned; --cash cancels open Outcome orders,
//       --all also sells each Outcome bet that is within the close rule, with one bounded FAK order.
//       Never transfers: the cash stays in the Hyperliquid account.

import { realpathSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { VENUE_ID, closeOutToPrecheck, isExpired, markUsd, quoteBalance, readCloseOut, readOutcomeState } from "./lib/closeout.mjs";
import {
  isLiveOrderStatus,
  num,
  SkillError,
  classifyAgentHealth,
  classifyCancelStatuses,
  agentExchange,
  hlInfo,
  loadSigner,
  orderCloid,
  outcomeOrderWire,
  parseArgs,
  pendingTrap,
  placeOutcomeOrder,
  readStoredAgent,
  round6,
  toJson,
  venueOrderStatus,
} from "./lib/common.mjs";

export { VENUE_ID, MAX_HELD, titleBook, readOutcomeState, markUsd } from "./lib/closeout.mjs";
export const RUN_WINDOW_MS = 600_000;
export const MAX_KEYED_ATTEMPTS = 20;
const HOLD_REASONS = new Set(["position_kept", "no_counterparty", "price_too_far", "below_minimum"]);

const EVM_RE = /^0x[0-9a-fA-F]{40}$/;
const SOLANA_RE = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
export const IDEMPOTENCY_KEY_RE = /^[A-Za-z0-9:_-]{1,96}$/;
const ARG_SPEC = {
  walletid: { type: "string" },
  address: { type: "string" },
  json: { type: "boolean" },
  all: { type: "boolean" },
  cash: { type: "boolean" },
  "idempotency-key": { type: "string" },
};


export function emptyPrecheck() {
  return { venue: VENUE_ID, readable: true, reason: null, freeUsd: 0, inTransitUsd: 0, positions: [], orders: [], held: [] };
}

export function unreadablePrecheck(reason) {
  return { ...emptyPrecheck(), readable: false, reason: String(reason ?? "unreadable").slice(0, 200) };
}

export function withdrawResult(mode, { moved = [], kept = [], holdUntil = null } = {}) {
  const pending = [];
  const empty = kept.length === 0 && pending.length === 0;
  return { venue: VENUE_ID, mode, moved, pending, kept, empty, withdrawalSent: 0, holdUntil: empty ? null : holdUntil };
}

export function holdUntilFor(balances, kept, at) {
  const keptKeys = new Set(kept.filter((k) => HOLD_REASONS.has(k.reason)).map((k) => k.key));
  let latest = null;
  for (const b of balances) {
    if (!keptKeys.has(`spot:${b.coin}`)) continue;
    const ms = Date.parse(b.expiresAt ?? "");
    if (Number.isFinite(ms) && ms > at && (latest === null || ms > latest)) latest = ms;
  }
  return latest === null ? null : Math.ceil(latest / 1000);
}

export function addressKind(address) {
  const a = String(address ?? "");
  if (EVM_RE.test(a)) return "evm";
  if (SOLANA_RE.test(a)) return "solana";
  return null;
}

export function sellCloid(walletId, coin, runKey) {
  return orderCloid("venue", `${walletId}|${coin}|${runKey}`);
}

export function runKeyFor(size, now = Date.now()) {
  return `${size}|${Math.floor(now / RUN_WINDOW_MS)}`;
}

export function withdrawCloid(walletId, coin, { idempotencyKey = null, size, attempt = 0, now = Date.now() } = {}) {
  return idempotencyKey ? sellCloid(walletId, coin, `${idempotencyKey}|${size}|${attempt}`) : sellCloid(walletId, coin, runKeyFor(size, now));
}

export async function keyedCloid({ walletId, coin, idempotencyKey, size, address, info }) {
  for (let attempt = 0; attempt < MAX_KEYED_ATTEMPTS; attempt++) {
    const cloid = withdrawCloid(walletId, coin, { idempotencyKey, size, attempt });
    const status = await venueOrderStatus(address, cloid, info);
    if (!status) return { cloid };
    if (status === "filled" || isLiveOrderStatus(status)) return { cloid: null, status };
  }
  return { cloid: null, status: "attempts_exhausted" };
}

export async function precheck({ address }, deps = {}) {
  const kind = addressKind(address);
  if (kind === "solana") return emptyPrecheck();
  if (kind !== "evm") return unreadablePrecheck("--address must be a 0x or Solana address");
  try {
    return closeOutToPrecheck(await readCloseOut(address, deps));
  } catch (err) {
    return unreadablePrecheck(`Hyperliquid read failed: ${err?.message ?? err}`);
  }
}

function keptEverything(state, reason) {
  return [
    ...state.orders.map((o) => ({ key: `oid:${o.oid}`, title: o.title, valueUsd: o.reservedUsd ?? 0, reason })),
    ...state.balances.map((b) => ({ key: `spot:${b.coin}`, title: b.title, valueUsd: markUsd(b) ?? 0, reason })),
  ];
}

export async function pinMatches(signerMod, { walletId, address }) {
  if (typeof signerMod?.pinnedWallet !== "function") return false;
  const pinned = await signerMod.pinnedWallet();
  if (!pinned || typeof pinned !== "object") return false;
  const pinnedId = String(pinned.walletId ?? pinned.id ?? "");
  const pinnedAddress = String(pinned.address ?? "").toLowerCase();
  return pinnedId !== "" && pinnedId === String(walletId) && pinnedAddress !== "" && pinnedAddress === String(address).toLowerCase();
}

async function usableAgent(signerMod, address, info) {
  const { agent } = await readStoredAgent(signerMod);
  if (!agent) return null;
  const [agents, role] = await Promise.all([
    info({ type: "extraAgents", user: address }),
    info({ type: "userRole", user: agent.address }),
  ]);
  const health = classifyAgentHealth({ agents: Array.isArray(agents) ? agents : [], role, main: address, agentAddress: agent.address });
  return health.valid ? agent : null;
}

async function cancelOrders(exchange, orders, assetIdOf) {
  if (orders.length === 0) return { moved: [], kept: [] };
  const targets = orders.map((o) => ({ oid: o.oid, coin: o.coin, marketId: null }));
  let statuses;
  try {
    const res = await exchange.cancel({ cancels: orders.map((o) => ({ a: assetIdOf(o.coin), o: o.oid })) });
    statuses = res?.response?.data?.statuses ?? [];
  } catch (err) {
    statuses = err?.response?.response?.data?.statuses ?? [];
  }
  const { results } = classifyCancelStatuses(targets, statuses);
  const moved = [];
  const kept = [];
  results.forEach((r, i) => {
    const o = orders[i];
    if (r.ok || r.alreadyDone) moved.push({ key: `oid:${o.oid}`, title: o.title, valueUsd: 0, txHash: null });
    else kept.push({ key: `oid:${o.oid}`, title: o.title, valueUsd: o.reservedUsd ?? 0, reason: "close_failed" });
  });
  return { moved, kept };
}

async function sellAll({ balances, agent, trap, exchange, address, walletId, idempotencyKey, info, assetIdOf, formatPrice, now }) {
  const moved = [];
  const kept = [];
  for (const b of balances) {
    const key = `spot:${b.coin}`;
    const markValue = markUsd(b) ?? 0;
    if (isExpired(b.expiresAt, now())) {
      kept.push({ key, title: b.title, valueUsd: markValue, reason: "position_kept" });
      continue;
    }
    const q = await quoteBalance(b, info, { useFree: true });
    const { size } = q;
    const price = q.limitPrice;
    if (!q.closable) {
      kept.push({ key, title: b.title, valueUsd: markValue || round6(size * (q.closePrice ?? 0)), reason: q.reason });
      continue;
    }
    let cloid = withdrawCloid(walletId, b.coin, { size, now: now() });
    if (idempotencyKey) {
      let picked;
      try {
        picked = await keyedCloid({ walletId, coin: b.coin, idempotencyKey, size, address, info });
      } catch (err) {
        picked = { cloid: null, status: `${err?.code ?? ""} ${err?.message ?? err}`.trim() };
      }
      if (!picked.cloid) {
        console.error(`[outcome-xyz] venue sell ${b.coin} skipped: ${picked.status}`);
        kept.push({ key, title: b.title, valueUsd: markValue || round6(size * (q.closePrice ?? 0)), reason: "close_failed" });
        continue;
      }
      cloid = picked.cloid;
    }
    const wire = outcomeOrderWire({
      assetId: assetIdOf(b.coin),
      side: "sell",
      price: formatPrice(price.toFixed(5)),
      size,
      tif: "FAK",
      cloid,
    });
    let filled = 0;
    try {
      const res = await placeOutcomeOrder({ agent, trap, main: address, wire, info, exchange });
      if (res.orderStatus === "filled") filled = Math.min(size, num(res.filledShares) ?? size);
    } catch (err) {
      console.error(`[outcome-xyz] venue sell ${b.coin} failed: ${err?.code ?? ""} ${err?.message ?? err}`);
    }
    if (filled > 0) moved.push({ key, title: b.title, valueUsd: round6(filled * q.closePrice), txHash: null });
    if (filled < size) kept.push({ key, title: b.title, valueUsd: round6((size - filled) * (b.mid ?? q.closePrice)), reason: "close_failed" });
  }
  return { moved, kept };
}

async function sdkHelpers() {
  const { sideAssetId, parseSideCoin, formatOutcomePrice } = await import("@outcome.xyz/hip4");
  return {
    assetIdOf: (coin) => {
      const p = parseSideCoin(coin);
      if (!p) throw new SkillError("MARKET_NOT_TRADABLE", `${coin} is not an outcome side.`);
      return sideAssetId(p.outcomeId, p.sideIndex);
    },
    formatPrice: formatOutcomePrice,
  };
}

export async function withdraw({ walletId, address, mode, idempotencyKey = null }, deps = {}) {
  const info = deps.info ?? hlInfo;
  const now = deps.now ?? Date.now;
  const kind = addressKind(address);
  if (kind === "solana") return withdrawResult(mode);
  let signerMod = null;
  try {
    signerMod = deps.signerMod ?? (await (deps.loadSigner ?? loadSigner)());
  } catch (err) {
    console.error(`[outcome-xyz] venue signer unavailable: ${err?.code ?? ""} ${err?.message ?? err}`);
  }
  const pinned = kind === "evm" && signerMod ? await pinMatches(signerMod, { walletId, address }).catch(() => false) : false;
  let state;
  try {
    state = kind === "evm" ? await readOutcomeState(address, { info }) : null;
  } catch (err) {
    console.error(`[outcome-xyz] venue state unreadable: ${err?.code ?? ""} ${err?.message ?? err}`);
    state = null;
  }
  if (!pinned) {
    console.error(`[outcome-xyz] venue withdraw refused: ${signerMod ? "signer not pinned, or its pinned wallet does not match --walletid/--address" : "signer unavailable"}`);
    const kept = state ? keptEverything(state, "refused") : [];
    if (kept.length === 0) kept.push({ key: "signer", title: "Outcome teardown", valueUsd: 0, reason: "refused" });
    return withdrawResult(mode, { kept });
  }
  if (!state) return withdrawResult(mode, { kept: [{ key: "venue", title: "Outcome", valueUsd: 0, reason: "unreadable" }] });
  if (state.orders.length === 0 && (mode === "cash" || state.balances.length === 0)) {
    const kept = mode === "cash" ? keptEverything(state, "position_kept") : [];
    return withdrawResult(mode, { kept, holdUntil: holdUntilFor(state.balances, kept, now()) });
  }

  let agent = null;
  try {
    agent = await usableAgent(signerMod, address, info);
  } catch (err) {
    console.error(`[outcome-xyz] venue trading key unavailable: ${err?.code ?? ""} ${err?.message ?? err}`);
  }
  if (!agent) return withdrawResult(mode, { kept: keptEverything(state, "refused") });

  const { assetIdOf, formatPrice } = deps.sdk ?? (await sdkHelpers());
  const trap = pendingTrap();
  const exchange = deps.exchange ?? (await agentExchange(agent, trap));
  const cancelled = await cancelOrders(exchange, state.orders, assetIdOf);
  if (mode === "cash") {
    const positions = state.balances.map((b) => ({ key: `spot:${b.coin}`, title: b.title, valueUsd: markUsd(b) ?? 0, reason: "position_kept" }));
    const kept = [...cancelled.kept, ...positions];
    return withdrawResult(mode, { moved: cancelled.moved, kept, holdUntil: holdUntilFor(state.balances, kept, now()) });
  }
  let balances = state.balances;
  if (state.orders.length > 0) {
    try {
      balances = (await readOutcomeState(address, { info })).balances;
    } catch {
      balances = state.balances;
    }
  }
  const sold = await sellAll({ balances, agent, trap, exchange, address, walletId, idempotencyKey, info, assetIdOf, formatPrice, now });
  const kept = [...cancelled.kept, ...sold.kept];
  return withdrawResult(mode, { moved: [...cancelled.moved, ...sold.moved], kept, holdUntil: holdUntilFor(balances, kept, now()) });
}

export async function runVenue(argv, deps = {}) {
  const sub = argv[0];
  if (sub !== "precheck" && sub !== "withdraw") {
    return { code: 2, out: unreadablePrecheck(`unknown subcommand ${sub ?? ""}`.trim()) };
  }
  let args;
  try {
    args = parseArgs(argv.slice(1), ARG_SPEC);
    if (!args.address) throw new SkillError("BAD_ARGS", "--address is required");
    if (sub === "precheck" && (args.all || args.cash)) throw new SkillError("BAD_ARGS", "precheck takes no --all or --cash");
    if (sub === "withdraw" && args.all === args.cash) throw new SkillError("BAD_ARGS", "withdraw needs exactly one of --all or --cash");
    if (sub === "withdraw" && !args.walletid) throw new SkillError("BAD_ARGS", "--walletid is required");
    if (args["idempotency-key"] !== undefined && !IDEMPOTENCY_KEY_RE.test(args["idempotency-key"])) {
      throw new SkillError("BAD_ARGS", "--idempotency-key must match ^[A-Za-z0-9:_-]{1,96}$");
    }
  } catch (err) {
    const reason = String(err?.message ?? err);
    if (sub === "precheck") return { code: 2, out: unreadablePrecheck(reason) };
    return { code: 2, out: withdrawResult(argv.includes("--cash") ? "cash" : "all", { kept: [{ key: "args", title: "Outcome teardown", valueUsd: 0, reason: "refused" }] }) };
  }
  if (sub === "precheck") return { code: 0, out: await precheck({ address: args.address }, deps) };
  const mode = args.all ? "all" : "cash";
  return { code: 0, out: await withdraw({ walletId: args.walletid, address: args.address, mode, idempotencyKey: args["idempotency-key"] ?? null }, deps) };
}

function invokedDirectly() {
  try {
    return realpathSync(process.argv[1] ?? "") === realpathSync(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (invokedDirectly()) {
  const stdoutWrite = process.stdout.write.bind(process.stdout);
  console.log = (...a) => console.error(...a);
  console.info = (...a) => console.error(...a);
  let result;
  try {
    result = await runVenue(process.argv.slice(2));
  } catch (err) {
    console.error(`[outcome-xyz] venue ${process.argv[2] ?? ""} failed: ${err?.code ?? ""} ${err?.message ?? err}`);
    if (process.env.SKILL_DEBUG) console.error(err);
    const failed = process.argv[2] === "withdraw"
      ? withdrawResult(process.argv.includes("--cash") ? "cash" : "all", { kept: [{ key: "venue", title: "Outcome", valueUsd: 0, reason: "unreadable" }] })
      : unreadablePrecheck(`unexpected: ${err?.message ?? err}`);
    result = { code: 1, out: failed };
  }
  stdoutWrite(toJson(result.out) + "\n");
  process.exitCode = result.code;
}
