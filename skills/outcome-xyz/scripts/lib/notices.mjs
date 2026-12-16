import { settledNames, placedFromOf, num } from "./common.mjs";

export const MAX_NOTICES = 10;
export const MAX_SETTLED_LOOKUPS = 20;
export const SETTLED_WINDOW_MS = 14 * 86_400_000;
export const PREVIEW_WINDOW_MS = 30 * 86_400_000;
export const AWAKE_SLACK_MS = 6 * 3_600_000;
export const AWAKE_CAP_MS = 30 * 86_400_000;

const EPS = 1e-6;

function toMs(value) {
  if (value === null || value === undefined || value === "") return null;
  const n = typeof value === "number" ? value : Number.isFinite(Number(value)) ? Number(value) : Date.parse(value);
  return Number.isFinite(n) && n > 0 ? n : null;
}

const iso = (ms) => new Date(ms).toISOString();
const money = (n) => `$${n.toFixed(2)}`;

const PUSH = {
  settled: { en: "An Outcome bet of yours settled.", ko: "Outcome 베팅이 정산됐어요.", zh: "你的 Outcome 投注已结算。" },
};

function settledText(kind, v) {
  const pay = money(v.pay);
  switch (kind) {
    case "won":
      return {
        en: `Your bet on "${v.market}" (${v.side}) won and paid about ${pay}.`,
        ko: `"${v.market}" (${v.side}) 베팅이 적중해서 약 ${pay}를 받았어요.`,
        zh: `你在「${v.market}」(${v.side}) 上的投注赢了,约获得 ${pay}。`,
      };
    case "lost":
      return {
        en: `Your bet on "${v.market}" (${v.side}) lost, so it paid nothing.`,
        ko: `"${v.market}" (${v.side}) 베팅이 빗나가서 받은 금액이 없어요.`,
        zh: `你在「${v.market}」(${v.side}) 上的投注输了,没有赔付。`,
      };
    case "split":
      return {
        en: `"${v.market}" settled with a split payout. Your bet (${v.side}) paid about ${pay}.`,
        ko: `"${v.market}"이(가) 부분 지급으로 정산됐어요. 베팅 (${v.side})으로 약 ${pay}를 받았어요.`,
        zh: `「${v.market}」按比例结算,你的投注 (${v.side}) 约获得 ${pay}。`,
      };
    default:
      return {
        en: `"${v.market}" settled. Your bets on both sides paid about ${pay} in total.`,
        ko: `"${v.market}"이(가) 정산됐어요. 양쪽 베팅으로 모두 합쳐 약 ${pay}를 받았어요.`,
        zh: `「${v.market}」已结算,你两边的投注合计约获得 ${pay}。`,
      };
  }
}

function notice(key, subject, kind, text, expiresMs) {
  return {
    key: key.slice(0, 80),
    subject: subject ? String(subject).slice(0, 120) : null,
    text,
    push: PUSH[kind],
    expiresAt: expiresMs ? iso(expiresMs) : null,
  };
}

function readableSide(spec, index) {
  const name = spec?.sideSpecs?.[index]?.name;
  if (name && !/^template:/.test(name)) return name;
  return index === 0 ? "Yes" : "No";
}

export function settleCandidates({ fills, liveIds, heldIds, parse, isOutcomeCoin, now, windowMs }) {
  const byMarket = new Map();
  for (const f of fills ?? []) {
    if (!isOutcomeCoin(f.coin)) continue;
    const p = parse(f.coin);
    if (!p) continue;
    const id = String(p.outcomeId);
    const row = byMarket.get(id) ?? { outcomeId: id, sides: new Map(), lastTime: 0 };
    const sz = num(f.sz) ?? 0;
    const px = num(f.px) ?? 0;
    const sign = f.side === "B" ? 1 : -1;
    const side = row.sides.get(p.sideIndex) ?? { net: 0, cost: 0 };
    side.net += sign * sz;
    side.cost += sign * sz * px;
    row.sides.set(p.sideIndex, side);
    row.lastTime = Math.max(row.lastTime, Number(f.time) || 0);
    byMarket.set(id, row);
  }
  return [...byMarket.values()]
    .filter((r) => !liveIds.has(r.outcomeId) && !heldIds.has(r.outcomeId))
    .filter((r) => r.lastTime >= now - windowMs && [...r.sides.values()].some((s) => s.net > EPS))
    .sort((a, b) => b.lastTime - a.lastTime);
}

export function noticesOf({ positions, markets, fills, settled, now, preview, isOutcomeCoin, parse }) {
  const prefix = preview ? "preview:" : "";
  const settledWindow = preview ? PREVIEW_WINDOW_MS : SETTLED_WINDOW_MS;
  const liveIds = new Set((markets ?? []).map((m) => String(m.outcomeId)));
  const out = [];
  if (Array.isArray(markets) && Array.isArray(fills)) {
    const heldIds = new Set((positions ?? []).map((p) => String(p.marketId ?? parse(p.outcome)?.outcomeId)));
    for (const cand of settleCandidates({ fills, liveIds, heldIds, parse, isOutcomeCoin, now, windowMs: settledWindow })) {
      const info = settled?.get(cand.outcomeId);
      if (!info) continue;
      const frac = num(info.settleFraction);
      if (frac === null) continue;
      const held = [...cand.sides.entries()].filter(([, s]) => s.net > EPS);
      const pay = held.reduce((sum, [i, s]) => sum + s.net * (i === 0 ? frac : 1 - frac), 0);
      let kind = "both";
      let side = null;
      if (held.length === 1) {
        const f = held[0][0] === 0 ? frac : 1 - frac;
        kind = f >= 1 - EPS ? "won" : f <= EPS ? "lost" : "split";
        side = readableSide(info.spec, held[0][0]);
      }
      const market = info.name ?? info.question ?? "an Outcome market";
      out.push({
        at: cand.lastTime,
        n: notice(`${prefix}settled:${cand.outcomeId}`, `#${cand.outcomeId}${held[0][0]}`, "settled", settledText(kind, { market, side, pay }), cand.lastTime + settledWindow),
      });
    }
  }
  return out
    .sort((a, b) => b.at - a.at)
    .map((e) => e.n)
    .slice(0, MAX_NOTICES);
}

export function awakeUntilOf({ positions, markets, now, parse }) {
  const expiry = new Map();
  for (const m of markets ?? []) {
    const ms = toMs(m.expiry);
    if (ms !== null) expiry.set(String(m.outcomeId), ms);
  }
  const ids = (positions ?? []).map((p) => String(p.marketId ?? parse(p.outcome)?.outcomeId));
  const until = ids.map((id) => expiry.get(id)).filter((ms) => ms !== undefined).map((ms) => ms + AWAKE_SLACK_MS).filter((ms) => ms > now);
  if (until.length === 0) return null;
  return iso(Math.min(Math.max(...until), now + AWAKE_CAP_MS));
}

export async function readNoticeInputs(wallet, hip4, { parse, isOutcomeCoin, deps, now, preview, positionsRaw }) {
  const [markets, fills] = await Promise.all([
    hip4.events.fetchMarkets().catch(() => null),
    hip4.client.fetchUserFillsByTime(wallet, 0, now).catch(() => null),
  ]);
  const liveIds = new Set((markets ?? []).map((m) => String(m.outcomeId)));
  const heldIds = new Set((positionsRaw ?? []).map((p) => String(p.marketId ?? parse(p.outcome)?.outcomeId)));
  const wanted = markets && fills ? settleCandidates({ fills, liveIds, heldIds, parse, isOutcomeCoin, now, windowMs: preview ? PREVIEW_WINDOW_MS : SETTLED_WINDOW_MS }) : [];
  const settled = new Map();
  let templates = null;
  for (const { outcomeId: id } of wanted.slice(0, MAX_SETTLED_LOOKUPS)) {
    const s = await hip4.client.fetchSettledOutcome(Number(id)).catch(() => null);
    if (!s) continue;
    templates ??= (await hip4.client.fetchOutcomeTemplates?.().catch(() => [])) ?? [];
    const names = settledNames(s, templates, deps.classifyOutcome);
    settled.set(id, { settleFraction: s.settleFraction, spec: s.spec, name: names.name, question: names.question });
  }
  return { markets, fills, settled };
}

export async function buildNotices(wallet, hip4, ctx) {
  try {
    const inputs = await readNoticeInputs(wallet, hip4, ctx);
    const shared = { ...inputs, positions: ctx.positionsRaw, now: ctx.now, preview: ctx.preview, isOutcomeCoin: ctx.isOutcomeCoin, parse: ctx.parse };
    const notices = noticesOf(shared).map((n) => {
      const placedFrom = n.subject ? placedFromOf(wallet, n.subject) : null;
      return placedFrom ? { ...n, placedFrom } : n;
    });
    return { notices, awakeUntil: awakeUntilOf(shared) };
  } catch {
    return { notices: [], awakeUntil: null };
  }
}
