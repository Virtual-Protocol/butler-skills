import { SkillError, budgetLeftMs, fromMicro, readCache, readCacheAll, round2, sleep as pause, writeCache } from "./common.mjs";
import {
  MAX_WITHDRAW_USD,
  MIN_WITHDRAW_USD,
  assertRegion,
  bridgeInTransitUsd,
  bridgeTxFor,
  bridgeWithdrawAddress,
  depositWalletOf,
  isV2PositionId,
  positionsOf,
  readBalances,
  redeemCalls,
  rpcBatch,
  withdrawToBaseCalls,
} from "./pm.mjs";
import { placeMarketOrder } from "./order.mjs";
import { bridgeRecheck, dutySignBatch, runBatch } from "./batch.mjs";
import { clobReady, patchItem, readItem, relayerReady, sessionKey } from "./vault.mjs";

export const VENUE = "polymarket";
const ROWS_MAX = 200;
const SETTLE_POLL_MS = 2_000;
const SETTLE_WAIT_MS = 30_000;
const SOLANA_RE = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;
const EVM_RE = /^0x[0-9a-fA-F]{40}$/;
const clip = (s, n = 200) => String(s ?? "").slice(0, n);

export const emptyPrecheck = () => ({ venue: VENUE, readable: true, reason: null, freeUsd: 0, inTransitUsd: 0, positions: [], orders: [] });
export const unreadable = (reason) => ({ venue: VENUE, readable: false, reason: clip(reason), freeUsd: 0, inTransitUsd: 0, positions: [], orders: [] });
export const emptyWithdraw = (mode) => ({ venue: VENUE, mode, moved: [], pending: [], kept: [] });

function title(p) {
  return clip(`${p.title || p.slug || p.tokenId}${p.outcome ? ` · ${p.outcome}` : ""}`);
}

export function splitPositions(positions) {
  const open = [];
  const won = [];
  const lost = [];
  for (const p of positions) {
    if (!p.redeemable) open.push(p);
    else if ((p.valueUsd ?? 0) > 0) won.push(p);
    else lost.push(p);
  }
  return { open, won, lost };
}

async function bridgeAddressesFor(signerMod, address) {
  if (!signerMod) return [];
  try {
    const { value } = await readItem(signerMod, address);
    return [value?.bridge?.depositAddress, value?.bridge?.withdrawAddress].filter((evm) => typeof evm === "string" && EVM_RE.test(evm));
  } catch {
    return [];
  }
}

async function unseenWithdraws(net, address) {
  let usd = 0;
  const addresses = [];
  for (const rec of readCacheAll("batches")) {
    if (rec?.kind !== "withdrawToBase" || rec.state !== "confirmed" || rec.arrival || !rec.submittedAt || !EVM_RE.test(String(rec.bridgeAddress ?? ""))) continue;
    if (String(rec.owner ?? "").toLowerCase() !== address.toLowerCase()) continue;
    addresses.push(rec.bridgeAddress);
    const row = await bridgeTxFor(net, rec.bridgeAddress, BigInt(rec.amountMicro), rec.submittedAt);
    if (!row.seen) usd += fromMicro(rec.amountMicro);
  }
  return { usd, addresses };
}

export async function precheck({ address, net, signerMod = null }) {
  if (SOLANA_RE.test(address) && !address.startsWith("0x")) return emptyPrecheck();
  if (!EVM_RE.test(address)) return unreadable("--address is not a wallet address");
  try {
    const wallet = depositWalletOf(address);
    const [code] = await rpcBatch(net, [{ method: "eth_getCode", params: [wallet, "latest"] }]);
    const deployed = typeof code === "string" && code.length > 2;
    const [{ pusdMicro }, positions, evm] = await Promise.all([
      readBalances(net, { wallet }),
      deployed ? positionsOf(net, wallet) : Promise.resolve([]),
      bridgeAddressesFor(signerMod, address),
    ]);
    const unseen = await unseenWithdraws(net, address);
    const watched = [...evm, ...unseen.addresses];
    const inTransitUsd = (watched.length > 0 ? await bridgeInTransitUsd(net, watched) : 0) + unseen.usd;
    const { open, won, lost } = splitPositions(positions);
    if (open.length + won.length > ROWS_MAX || lost.length > ROWS_MAX) return unreadable("too_many_rows");
    const dust = open.length + won.length === 0 && pusdMicro > 0n && pusdMicro < BigInt(MIN_WITHDRAW_USD) * 1_000_000n;
    const out = {
      venue: VENUE,
      readable: true,
      reason: null,
      freeUsd: dust ? 0 : round2(Math.floor(fromMicro(pusdMicro) * 100) / 100),
      inTransitUsd: round2(inTransitUsd),
      positions: [...open, ...won].map((p) => ({ key: p.tokenId, title: title(p), valueUsd: p.valueUsd === null ? null : round2(p.valueUsd), closable: true })),
      orders: [],
    };
    const held = lost.map((p) => ({ key: p.tokenId, title: clip(`${title(p)} (lost, worth $0)`), valueUsd: 0 }));
    if (dust) held.push({ key: "cash", title: clip(belowMinimumTitle(pusdMicro)), valueUsd: round2(fromMicro(pusdMicro)), minWithdrawUsd: MIN_WITHDRAW_USD });
    if (held.length > 0) out.held = held;
    return out;
  } catch (err) {
    return unreadable(`Polymarket could not be read for this wallet (${err?.code ?? "error"}): ${clip(err?.message ?? err, 150)}`);
  }
}

const OPEN_BATCH = new Set(["built", "card", "signed", "submit_unknown"]);

function openTeardownKey(owner, kind) {
  const now = Math.floor(Date.now() / 1000);
  const recs = readCacheAll("batches").sort((a, b) => String(a?.savedAt ?? "").localeCompare(String(b?.savedAt ?? "")));
  for (const rec of recs) {
    if (!String(rec?.key ?? "").startsWith("pm-teardown-") || rec.kind !== kind || !OPEN_BATCH.has(rec.state)) continue;
    if (String(rec.owner ?? "").toLowerCase() !== String(owner).toLowerCase()) continue;
    if (Number(rec.typedData?.message?.deadline ?? 0) <= now + 30) continue;
    return rec.key;
  }
  return null;
}

async function teardownBatch(args, freshKey) {
  const reused = openTeardownKey(args.owner, args.kind);
  const key = reused ?? freshKey;
  try {
    return await runBatch({ ...args, key });
  } catch (err) {
    if (reused) {
      const rec = readCache("batches", key);
      if (rec && OPEN_BATCH.has(rec.state) && !rec.signature) writeCache("batches", key, { ...rec, state: "dead", why: String(err?.message ?? err).slice(0, 160) });
    }
    throw err;
  }
}

async function salesSettled({ net, wallet, sold, sleep }) {
  for (let n = 0; ; n++) {
    let shares;
    try {
      ({ shares } = await readBalances(net, { wallet, tokenIds: sold.map((s) => s.tokenId) }));
    } catch {
      return false;
    }
    if (sold.every((s) => shares[s.tokenId] <= s.leftMicro)) return true;
    if (n * SETTLE_POLL_MS >= SETTLE_WAIT_MS || budgetLeftMs() < 45_000) return false;
    await sleep(SETTLE_POLL_MS);
  }
}

export async function withdraw({ address, everything, net, signerMod, now = Date.now(), sign = dutySignBatch, sleep = pause }) {
  const mode = everything ? "all" : "cash";
  const out = emptyWithdraw(mode);
  const owner = address;
  const wallet = depositWalletOf(owner);
  const stamp = Math.floor(now / 1000);
  const [{ pusdMicro: cash0 }, positions] = await Promise.all([readBalances(net, { wallet }), positionsOf(net, wallet)]);
  const { open, won } = splitPositions(positions);
  const agent = await sessionKey(signerMod, { create: false });
  const { value } = await readItem(signerMod, owner);
  const canTrade = Boolean(agent) && clobReady(value, agent);
  const relayer = relayerReady(value, owner) ? value.relayer : null;
  const sold = [];
  const empty = new Set();
  const keep = (p, reason, why) => out.kept.push({ key: p.tokenId, title: clip(why ? `${title(p)}: ${why}` : title(p)), valueUsd: p.valueUsd ?? 0, reason });

  if (!everything) {
    for (const p of [...open, ...won]) keep(p, "position_kept");
  } else {
    let regionRefusal = null;
    if (open.length > 0 && canTrade) {
      try {
        await assertRegion(net, { allowBlocked: true });
      } catch (err) {
        regionRefusal = err;
      }
    }
    for (const [i, p] of open.entries()) {
      if (!canTrade) {
        keep(p, "close_failed", "no Polymarket trading key on this Butler for this wallet");
        continue;
      }
      if (regionRefusal) {
        keep(p, "close_failed", regionRefusal.message);
        continue;
      }
      if (budgetLeftMs() < 25_000) {
        out.pending.push({ key: p.tokenId, title: title(p), valueUsd: p.valueUsd ?? 0, approvalId: null });
        continue;
      }
      try {
        const { shares } = await readBalances(net, { wallet, tokenIds: [p.tokenId] });
        const held = Math.floor(fromMicro(shares[p.tokenId]) * 100) / 100;
        if (!(held > 0)) {
          empty.add(p.tokenId);
          continue;
        }
        const fill = await placeMarketOrder({
          net,
          agent,
          creds: value.clob,
          wallet,
          request: { side: "SELL", tokenId: p.tokenId, all: true, teardown: stamp },
          amount: held,
          key: `pm-teardown-${stamp}-${i}`,
        });
        if (fill.filledShares > 0) sold.push({ tokenId: p.tokenId, leftMicro: shares[p.tokenId] - BigInt(Math.floor(fill.filledShares * 1e6)) + 10_000n });
        if (fill.filledShares + 0.01 >= held) out.moved.push({ key: p.tokenId, title: clip(`sold ${title(p)}`), valueUsd: fill.proceedsUsd ?? p.valueUsd ?? 0, txHash: fill.transactionHashes?.[0] ?? null });
        else keep(p, "close_failed", `only ${fill.filledShares} of ${held} shares sold`);
      } catch (err) {
        keep(p, err?.code === "NOT_FILLED" || err?.code === "GEOBLOCKED" ? "not_closable" : "close_failed", clip(err?.message ?? err, 120));
      }
    }
    for (const [i, p] of won.entries()) {
      if (!relayer) {
        keep(p, "close_failed", "no Polymarket sign-in kept for this wallet");
        continue;
      }
      if (isV2PositionId(p.tokenId)) {
        keep(p, "position_kept", "Polymarket's auto-claim pays this one");
        continue;
      }
      if (budgetLeftMs() < 30_000) {
        out.pending.push({ key: p.tokenId, title: title(p), valueUsd: p.valueUsd ?? 0, approvalId: null });
        continue;
      }
      try {
        const rec = await runBatch({
          signerMod,
          net,
          relayer,
          owner,
          wallet,
          kind: "redeem",
          calls: redeemCalls(p.conditionId, p.negRisk),
          key: `pm-teardown-${stamp}-redeem-${i}`,
          metadata: "Redeem",
          sign,
        });
        if (rec.state === "confirmed") out.moved.push({ key: p.tokenId, title: clip(`claimed ${title(p)}`), valueUsd: p.valueUsd ?? 0, txHash: rec.hash ?? null });
        else if (rec.state === "card" || rec.state === "submitted") out.pending.push({ key: p.tokenId, title: title(p), valueUsd: p.valueUsd ?? 0, approvalId: rec.approvalId ?? null });
        else keep(p, "close_failed", rec.why ?? rec.state);
      } catch (err) {
        keep(p, "close_failed", clip(err?.message ?? err, 120));
      }
    }
  }

  if (sold.length > 0 && !(await salesSettled({ net, wallet, sold, sleep }))) {
    const soldUsd = out.moved.filter((m) => m.title.startsWith("sold ")).reduce((t, m) => t + (m.valueUsd ?? 0), 0);
    out.pending.push({ key: "cash", title: "Polymarket cash, waiting for the sale to settle before it is sent to Base", valueUsd: round2(fromMicro(cash0) + soldUsd), approvalId: null });
    return out;
  }
  const { pusdMicro } = out.moved.length > 0 ? await readBalances(net, { wallet }) : { pusdMicro: cash0 };
  if (!(pusdMicro > 0n)) return out;
  if (pusdMicro >= BigInt(MIN_WITHDRAW_USD) * 1_000_000n) {
    await withdrawToBase({ out, net, signerMod, owner, wallet, relayer, value, pusdMicro, stamp, sign });
    return out;
  }
  const unsold = new Set(open.map((p) => p.tokenId));
  for (const k of [...empty, ...out.moved.map((m) => m.key)]) unsold.delete(k);
  if (everything && unsold.size > 0) {
    out.kept.push({ key: "cash", title: "Polymarket cash under $3, kept until every position is sold", valueUsd: round2(fromMicro(pusdMicro)), reason: "refused" });
    return out;
  }
  out.kept.push({ key: "cash", title: belowMinimumTitle(pusdMicro), valueUsd: round2(fromMicro(pusdMicro)), reason: "below_minimum" });
  return out;
}

function belowMinimumTitle(pusdMicro) {
  return `$${round2(fromMicro(pusdMicro))} Polymarket cash, under the $${MIN_WITHDRAW_USD} bridge minimum: stays in this wallet's Polymarket account`;
}

async function withdrawToBase({ out, net, signerMod, owner, wallet, relayer, value, pusdMicro, stamp, sign }) {
  const capMicro = BigInt(MAX_WITHDRAW_USD) * 1_000_000n;
  const amountMicro = pusdMicro > capMicro ? capMicro : pusdMicro;
  const cash = { key: "cash", title: "USDC to this wallet on Base via Polymarket's bridge", valueUsd: round2(fromMicro(amountMicro)) };
  if (pusdMicro > amountMicro) {
    out.kept.push({ key: "cash-rest", title: `Polymarket cash above the $${MAX_WITHDRAW_USD} per-withdraw cap`, valueUsd: round2(fromMicro(pusdMicro - amountMicro)), reason: "refused" });
  }
  if (!relayer) {
    out.kept.push({ ...cash, title: `${cash.title}: no Polymarket sign-in kept for this wallet`, reason: "refused" });
    return;
  }
  if (budgetLeftMs() < 35_000) {
    out.pending.push({ ...cash, approvalId: null });
    return;
  }
  try {
    const bridgeAddress = await bridgeWithdrawAddress(net, { wallet, owner });
    await patchItem(signerMod, owner, { bridge: { ...(value?.bridge ?? {}), withdrawAddress: bridgeAddress } }).catch(() => null);
    const rec = await teardownBatch(
      {
        signerMod,
        net,
        relayer,
        owner,
        wallet,
        kind: "withdrawToBase",
        calls: withdrawToBaseCalls(amountMicro, bridgeAddress),
        metadata: "Withdraw to the duty wallet on Base",
        sign,
        beforeSubmit: bridgeRecheck(net, { wallet, owner }),
        extra: { amountMicro: amountMicro.toString(), bridgeAddress },
      },
      `pm-teardown-${stamp}-withdraw-base`,
    );
    if (rec.state === "confirmed") out.moved.push({ ...cash, title: "sent to this wallet on Base via Polymarket's bridge", txHash: rec.hash ?? null });
    else if (rec.state === "card" || rec.state === "submitted") out.pending.push({ ...cash, approvalId: rec.approvalId ?? null });
    else out.kept.push({ ...cash, title: clip(`${cash.title}: ${rec.why ?? rec.state}`), reason: "refused" });
  } catch (err) {
    const why = err?.code === "BRIDGE_UNAVAILABLE" ? "bridge_unavailable, Polymarket's bridge did not answer and nothing was sent" : (err?.message ?? err);
    out.kept.push({ ...cash, title: clip(`${cash.title}: ${why}`), reason: "refused" });
  }
}

export function parseVenueArgs(argv) {
  const [cmd, ...rest] = argv;
  if (cmd !== "precheck" && cmd !== "withdraw") throw new SkillError("BAD_ARGS", "the command is precheck or withdraw");
  let address = null;
  let mode = null;
  for (let i = 0; i < rest.length; i++) {
    const a = rest[i];
    if (a === "--address" && rest[i + 1]) address = rest[++i];
    else if (a === "--walletid" && rest[i + 1]) i++;
    else if ((a === "--all" || a === "--cash") && cmd === "withdraw" && mode === null) mode = a;
    else if (a !== "--json") throw new SkillError("BAD_ARGS", `unknown argument ${a}`);
  }
  if (!address) throw new SkillError("BAD_ARGS", "--address is required");
  if (cmd === "withdraw") {
    if (!mode) throw new SkillError("BAD_ARGS", "withdraw takes --all or --cash");
    const pinned = process.env.BEVO_SIGNER_ADDRESS;
    if (!pinned || pinned.toLowerCase() !== address.toLowerCase()) {
      throw new SkillError("BAD_ARGS", "withdraw runs only for the wallet the Butler pinned (BEVO_SIGNER_ADDRESS)");
    }
  }
  return { cmd, address, everything: mode === "--all" };
}
