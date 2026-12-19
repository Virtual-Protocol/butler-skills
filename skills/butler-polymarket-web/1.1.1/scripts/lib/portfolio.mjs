import { SkillError, fromMicro, round6 } from "./common.mjs";
import { activityOf, depositWalletOf, positionsOf, readBalances, rpcBatch } from "./pm.mjs";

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

export async function readPortfolio(address, net, { now = Date.now(), preview = process.env.BEVO_NOTICE_PREVIEW === "1" } = {}) {
  assertAddress(address);
  const wallet = depositWalletOf(address);
  const [code] = await rpcBatch(net, [{ method: "eth_getCode", params: [wallet, "latest"] }]);
  const deployed = typeof code === "string" && code.length > 2;
  const [{ pusdMicro }, positions, redeems] = await Promise.all([
    readBalances(net, { wallet }),
    deployed ? positionsOf(net, wallet) : Promise.resolve([]),
    deployed ? redeemsOf(net, wallet) : Promise.resolve([]),
  ]);
  const cashUsd = fromMicro(pusdMicro);
  if (!deployed && positions.length === 0 && cashUsd === 0) return { status: "not_used", data: null };
  return {
    status: "done",
    data: toPortfolio({ wallet: address, positions, cashUsd, asOf: new Date(now).toISOString() }),
    notices: noticesOf({ positions, redeems, now, preview }),
    awakeUntil: awakeUntilOf({ positions, now }),
  };
}

export const MAX_NOTICES = 10;
export const REDEEM_ROWS = 100;
export const SETTLED_WINDOW_MS = 14 * 86_400_000;
export const PREVIEW_WINDOW_MS = 30 * 86_400_000;
export const AWAKE_SLACK_MS = 86_400_000;
export const AWAKE_CAP_MS = 30 * 86_400_000;
const DAY_MS = 86_400_000;
const CONDITION_RE = /^0x[0-9a-f]{64}$/;
const EPS = 1e-6;

export function readRedeems(rows) {
  return (Array.isArray(rows) ? rows : [])
    .filter((r) => r && r.type === "REDEEM")
    .map((r) => ({
      conditionId: String(r.condition_id ?? r.conditionId ?? "").toLowerCase(),
      title: String(r.title ?? ""),
      slug: String(r.slug ?? ""),
      outcome: String(r.outcome ?? ""),
      shares: Number(r.size),
      payUsd: Number(r.usdc_size ?? r.usdcSize),
      at: Number(r.timestamp) * 1000,
    }))
    .filter(
      (r) =>
        CONDITION_RE.test(r.conditionId) &&
        Number.isFinite(r.shares) &&
        r.shares > 0 &&
        Number.isFinite(r.payUsd) &&
        r.payUsd >= 0 &&
        Number.isFinite(r.at) &&
        r.at > 0,
    );
}

async function redeemsOf(net, wallet) {
  try {
    return readRedeems(await activityOf(net, wallet, "REDEEM", REDEEM_ROWS));
  } catch {
    return [];
  }
}

function endDayMs(endDate) {
  const day = endsOnOf(endDate);
  return day ? Date.parse(`${day}T00:00:00Z`) : null;
}

const money = (n) => `$${n.toFixed(2)}`;

const SETTLED_PUSH = {
  en: "A Polymarket bet of yours settled.",
  ko: "Polymarket 베팅이 정산됐어요.",
  zh: "你的 Polymarket 投注已结算。",
};

export function settledText(kind, { market, side, pay, claimed }) {
  const p = money(pay);
  switch (kind) {
    case "won":
      return claimed
        ? {
            en: `Your Polymarket bet on "${market}" (${side}) won and paid about ${p}.`,
            ko: `"${market}" (${side}) Polymarket 베팅이 적중해서 약 ${p}를 받았어요.`,
            zh: `你在 Polymarket「${market}」(${side}) 上的投注赢了,约获得 ${p}。`,
          }
        : {
            en: `Your Polymarket bet on "${market}" (${side}) won about ${p}. It moves to your Polymarket cash once it is claimed.`,
            ko: `"${market}" (${side}) Polymarket 베팅이 적중해서 약 ${p}를 받게 돼요. 청구되면 Polymarket 현금으로 들어가요.`,
            zh: `你在 Polymarket「${market}」(${side}) 上的投注赢了,约 ${p}。领取后会进入你的 Polymarket 现金。`,
          };
    case "lost":
      return {
        en: `Your Polymarket bet on "${market}" (${side}) lost, so it paid nothing.`,
        ko: `"${market}" (${side}) Polymarket 베팅이 빗나가서 받은 금액이 없어요.`,
        zh: `你在 Polymarket「${market}」(${side}) 上的投注输了,没有赔付。`,
      };
    case "split":
      return {
        en: `Polymarket market "${market}" settled with a split payout. Your bet (${side}) ${claimed ? "paid" : "is worth"} about ${p}.`,
        ko: `Polymarket "${market}" 마켓이 부분 지급으로 정산됐어요. 베팅 (${side})으로 약 ${p}를 ${claimed ? "받았어요" : "받게 돼요"}.`,
        zh: `Polymarket「${market}」按比例结算,你的投注 (${side}) 约${claimed ? "获得" : "价值"} ${p}。`,
      };
    default:
      return {
        en: `Polymarket market "${market}" settled. Your bets on more than one side ${claimed ? "paid" : "are worth"} about ${p} in total.`,
        ko: `Polymarket "${market}" 마켓이 정산됐어요. 여러 쪽 베팅으로 모두 합쳐 약 ${p}를 ${claimed ? "받았어요" : "받게 돼요"}.`,
        zh: `Polymarket「${market}」已结算,你多边的投注合计约${claimed ? "获得" : "价值"} ${p}。`,
      };
  }
}

export function settledMarkets({ positions, redeems, now, windowMs }) {
  const byMarket = new Map();
  const add = (cid, { title, slug, outcome, shares, pay, claimed, at }) => {
    const m = byMarket.get(cid) ?? { conditionId: cid, title: "", slug: "", at: 0, sides: new Map() };
    if (!m.title && title) m.title = title;
    if (!m.slug && slug) m.slug = slug;
    m.at = Math.max(m.at, at);
    const key = outcome || "held";
    const side = m.sides.get(key) ?? { shares: 0, pay: 0, claimed: true };
    side.shares += shares;
    side.pay += pay;
    side.claimed &&= claimed;
    m.sides.set(key, side);
    byMarket.set(cid, m);
  };
  for (const r of redeems ?? []) {
    if (r.at < now - windowMs) continue;
    add(r.conditionId, { title: r.title, slug: r.slug, outcome: r.outcome, shares: r.shares, pay: r.payUsd, claimed: true, at: Math.min(r.at, now) });
  }
  for (const p of positions ?? []) {
    if (!p.redeemable || !CONDITION_RE.test(p.conditionId ?? "")) continue;
    const end = endDayMs(p.endDate);
    if (end === null || end > now || end < now - windowMs) continue;
    const value = p.valueUsd ?? (p.price !== null ? p.shares * p.price : null);
    if (value === null || !(p.shares > 0)) continue;
    add(p.conditionId, { title: p.title, slug: p.slug, outcome: p.outcome, shares: p.shares, pay: Math.max(0, value), claimed: false, at: end });
  }
  return [...byMarket.values()].sort((a, b) => b.at - a.at);
}

export function noticesOf({ positions, redeems, now = Date.now(), preview = false }) {
  const windowMs = preview ? PREVIEW_WINDOW_MS : SETTLED_WINDOW_MS;
  const prefix = preview ? "preview:" : "";
  const out = [];
  for (const m of settledMarkets({ positions, redeems, now, windowMs })) {
    const sides = [...m.sides.entries()].filter(([, s]) => s.shares > EPS);
    if (sides.length === 0) continue;
    const pay = sides.reduce((sum, [, s]) => sum + s.pay, 0);
    const claimed = sides.every(([, s]) => s.claimed);
    let kind = "both";
    let side = null;
    if (sides.length === 1) {
      const [name, s] = sides[0];
      const ratio = s.pay / s.shares;
      kind = ratio >= 0.99 ? "won" : ratio <= 0.01 ? "lost" : "split";
      side = clip(name, 40);
    }
    const market = clip(m.title || m.slug || "a Polymarket market", 120);
    out.push({
      key: `${prefix}settled:${m.conditionId.slice(2)}`,
      subject: null,
      text: settledText(kind, { market, side, pay, claimed }),
      push: SETTLED_PUSH,
      expiresAt: new Date(m.at + windowMs).toISOString(),
    });
    if (out.length >= MAX_NOTICES) break;
  }
  return out;
}

export function awakeUntilOf({ positions, now = Date.now() }) {
  const until = (positions ?? [])
    .filter((p) => !p.redeemable)
    .map((p) => endDayMs(p.endDate))
    .filter((ms) => ms !== null)
    .map((ms) => ms + DAY_MS + AWAKE_SLACK_MS)
    .filter((ms) => ms > now && ms <= now + AWAKE_CAP_MS);
  return until.length === 0 ? null : new Date(Math.max(...until)).toISOString();
}
