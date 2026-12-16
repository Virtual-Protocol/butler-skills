import { SkillError, fromMicro, round6 } from "./common.mjs";
import { depositWalletOf, positionsOf, readBalances, rpcBatch } from "./pm.mjs";

export const MAX_POSITIONS = 50;
export const POLYMARKET_IMAGE_ORIGIN = "https://polymarket-upload.s3.us-east-2.amazonaws.com/";
const ADDRESS_RE = /^0x[0-9a-fA-F]{40}$/;
const clip = (s, n) => {
  const t = String(s ?? "").trim();
  return t.length > n ? `${t.slice(0, n - 1)}…` : t;
};

export function assertAddress(address) {
  if (!ADDRESS_RE.test(String(address ?? ""))) throw new SkillError("BAD_ARGS", "--address must be a 0x address");
  return address;
}

export function imageUrlOf(icon) {
  return typeof icon === "string" && icon.startsWith(POLYMARKET_IMAGE_ORIGIN) && icon.length <= 1000 ? icon : null;
}

export function endsOnOf(endDate) {
  const day = typeof endDate === "string" ? endDate.slice(0, 10) : "";
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day) || (endDate.length > 10 && endDate[10] !== "T")) return null;
  const at = new Date(`${day}T00:00:00Z`);
  return !Number.isNaN(at.getTime()) && at.toISOString().startsWith(day) ? day : null;
}

export function toPosition(p) {
  const size = round6(p.shares);
  const entryPrice = p.avgPrice !== null && p.avgPrice > 0 ? p.avgPrice : null;
  const markPrice = p.price !== null && p.price >= 0 ? p.price : null;
  const valueUsd = p.valueUsd !== null ? round6(p.valueUsd) : markPrice !== null ? round6(size * markPrice) : null;
  const details = [];
  if (p.slug) details.push({ label: "Market", value: clip(p.slug, 120) });
  if (p.redeemable) details.push({ label: "Status", value: "Resolved, winnings to claim" });
  return {
    id: clip(p.tokenId, 120),
    market: clip(p.title || p.slug || p.tokenId, 120),
    outcome: p.outcome ? clip(p.outcome, 80) : null,
    side: clip(p.outcome || "held", 20),
    size,
    unit: "shares",
    entryPrice,
    markPrice,
    valueUsd,
    pnlUsd:
      p.unrealizedPnl != null
        ? round6(p.unrealizedPnl)
        : entryPrice !== null && markPrice !== null
          ? round6((markPrice - entryPrice) * size)
          : null,
    details,
    imageUrl: imageUrlOf(p.icon),
    endsOn: endsOnOf(p.endDate),
  };
}

export function toPortfolio({ wallet, positions, cashUsd, asOf }) {
  const held = (positions ?? []).filter((p) => !p.redeemable || (p.valueUsd ?? 0) > 0).map(toPosition);
  held.sort((a, b) => (b.valueUsd ?? 0) - (a.valueUsd ?? 0));
  const positionsUsd = held.reduce((s, p) => s + Math.max(0, p.valueUsd ?? 0), 0);
  return {
    wallet,
    asOf,
    currency: "USD",
    valueUsd: round6(Math.max(0, positionsUsd + cashUsd)),
    availableUsd: round6(cashUsd),
    positions: held.slice(0, MAX_POSITIONS),
    orders: null,
  };
}

export function mapReadError(err) {
  if (err instanceof SkillError && ["BAD_ARGS", "RATE_LIMITED", "VENUE_DOWN"].includes(err.code)) return err;
  if (err instanceof SkillError && err.code === "VENUE_REFUSED") return new SkillError("VENUE_DOWN", clip(err.message, 200));
  return new SkillError("UNEXPECTED", clip(err?.message ?? err, 200));
}

export async function readPortfolio(address, net) {
  assertAddress(address);
  const wallet = depositWalletOf(address);
  const [code] = await rpcBatch(net, [{ method: "eth_getCode", params: [wallet, "latest"] }]);
  const deployed = typeof code === "string" && code.length > 2;
  const [{ pusdMicro }, positions] = await Promise.all([readBalances(net, { wallet }), deployed ? positionsOf(net, wallet) : Promise.resolve([])]);
  const cashUsd = fromMicro(pusdMicro);
  if (!deployed && positions.length === 0 && cashUsd === 0) return { status: "not_used", data: null };
  return { status: "done", data: toPortfolio({ wallet: address, positions, cashUsd, asOf: new Date().toISOString() }) };
}
