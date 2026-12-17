import { MIN_ORDER_NOTIONAL, num, hlInfo, round6 } from "./common.mjs";

export const VENUE_ID = "outcomexyz";
export const MAX_ROWS = 200;
export const MAX_HELD = MAX_ROWS;
export const CLOSE_TOLERANCE = 0.1;
export const CLOSE_ALLOWANCE_USD = 1;

const BET_COIN_RE = /^#\d{2,}$/;
const BALANCE_COIN_RE = /^\+\d{2,}$/;
const STAMP_RE = /^(\d{4})(\d{2})(\d{2})(?:-(\d{2})(\d{2}))?$/;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function cleanName(name) {
  const s = String(name ?? "").trim();
  if (!s || s.startsWith("template:") || s.includes("{")) return null;
  return s;
}

function stampText(hint, raw) {
  const value = String(raw).trim();
  const m = (hint === "dateTime" || hint === "date") && STAMP_RE.exec(value);
  if (!m) return value;
  const month = MONTHS[Number(m[2]) - 1];
  if (!month) return value;
  const day = Number(m[3]);
  if (hint === "date") return `${month} ${day}, ${m[1]}`;
  return `${month} ${day}, ${m[4] ?? "00"}:${m[5] ?? "00"} UTC`;
}

function descriptionValues(description) {
  const values = {};
  for (const raw of String(description ?? "").split("|")) {
    const cut = raw.indexOf("metadata=");
    const part = cut < 0 ? raw : raw.slice(0, cut).trimEnd();
    const at = part.indexOf(":");
    if (at > 0) values[part.slice(0, at)] = part.slice(at + 1);
  }
  return values;
}

function fillTemplate(text, values, hints) {
  let missing = false;
  const out = String(text).replace(/\{(\w+)\}/g, (_, key) => {
    if (values[key] === undefined) {
      missing = true;
      return "";
    }
    return stampText(hints.get(key), values[key]);
  });
  return missing ? null : cleanName(out);
}

function readableNames(outcome, templatesById) {
  const name = String(outcome?.name ?? "");
  const template = name.startsWith("template:") ? templatesById.get(name.slice("template:".length)) : null;
  const values = descriptionValues(outcome?.description);
  const hints = new Map(Array.isArray(template?.keywords) ? template.keywords : []);
  const side = (spec) => {
    const raw = String(spec?.name ?? "");
    if (!raw.startsWith("template:")) return cleanName(raw);
    return fillTemplate(raw.slice("template:".length), values, hints);
  };
  return {
    name: cleanName(name) ?? (template ? fillTemplate(template.name, values, hints) : null),
    sides: (outcome?.sideSpecs ?? []).map(side),
    expiresAt: expiryIso(values.expiry),
  };
}

export function expiryIso(raw) {
  const m = /^(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})$/.exec(String(raw ?? "").trim());
  if (!m) return null;
  const iso = `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:00+00:00`;
  return Number.isNaN(Date.parse(iso)) ? null : iso;
}

export function titleBook(meta, templates = null) {
  const templatesById = new Map((Array.isArray(templates) ? templates : []).map((t) => [t?.id, t]));
  const byOutcome = new Map();
  for (const o of Array.isArray(meta?.outcomes) ? meta.outcomes : []) {
    byOutcome.set(Number(o.outcome), readableNames(o, templatesById));
  }
  const entryOf = (coin) => byOutcome.get(Number(coin.slice(1, -1)));
  const title = (coin) => {
    const sideIndex = Number(coin.slice(-1));
    const entry = entryOf(coin);
    const market = entry?.name ?? `Outcome market ${Number(coin.slice(1, -1))}`;
    const side = entry?.sides?.[sideIndex] ?? (sideIndex === 0 ? "Yes" : "No");
    return `${market} (${side})`.slice(0, 120);
  };
  title.expiresAt = (coin) => entryOf(coin)?.expiresAt ?? null;
  return title;
}

export function betCoin(balanceCoin) {
  return `#${balanceCoin.slice(1)}`;
}

export function markUsd(b) {
  return b.mid !== null && b.mid > 0 ? round6(b.total * b.mid) : null;
}

export async function readOutcomeState(address, { info = hlInfo } = {}) {
  const [spot, orders, mids] = await Promise.all([
    info({ type: "spotClearinghouseState", user: address }),
    info({ type: "openOrders", user: address }),
    info({ type: "allMids" }),
  ]);
  const [meta, templates] = await Promise.all([
    info({ type: "outcomeMeta" }).catch(() => null),
    info({ type: "outcomeTemplates" }).catch(() => null),
  ]);
  const title = titleBook(meta, templates);
  const balances = (spot?.balances ?? [])
    .filter((b) => BALANCE_COIN_RE.test(String(b?.coin ?? "")))
    .map((b) => {
      const coin = betCoin(b.coin);
      const total = num(b.total) ?? 0;
      const hold = num(b.hold) ?? 0;
      return { coin, total, free: Math.max(0, total - hold), mid: num(mids?.[coin]), title: title(coin), expiresAt: title.expiresAt(coin) };
    })
    .filter((b) => b.total > 0);
  const open = (Array.isArray(orders) ? orders : [])
    .filter((o) => BET_COIN_RE.test(String(o?.coin ?? "")))
    .map((o) => {
      const price = num(o.limitPx);
      const size = num(o.sz) ?? 0;
      const buy = o.side === "B";
      return {
        oid: Number(o.oid),
        coin: o.coin,
        title: `${buy ? "Buy" : "Sell"} ${size} ${title(o.coin)}`.slice(0, 120),
        reservedUsd: buy && price !== null ? round6(price * size) : null,
      };
    });
  return { balances, orders: open };
}

async function readBook(coin, info) {
  try {
    const book = await info({ type: "l2Book", coin });
    const levels = (side) => (Array.isArray(side) ? side : []).map((l) => ({ px: num(l?.px), sz: num(l?.sz) ?? 0 })).filter((l) => l.px !== null);
    return { bids: levels(book?.levels?.[0]), asks: levels(book?.levels?.[1]) };
  } catch {
    return { bids: [], asks: [] };
  }
}

export function closeQuote(size, book) {
  const bid = book.bids.length ? Math.max(...book.bids.map((l) => l.px)) : null;
  const ask = book.asks.length ? Math.min(...book.asks.map((l) => l.px)) : null;
  const fairPrice = bid !== null && ask !== null ? round6((bid + ask) / 2) : null;
  const base = { size, fairPrice, fairSource: fairPrice === null ? null : "mid", closePrice: bid, limitPrice: null, notional: 0 };
  if (size <= 0) return { ...base, closable: false, reason: "below_minimum" };
  if (fairPrice === null) return { ...base, closable: false, reason: "no_counterparty" };
  const floorRaw = Math.min(fairPrice * (1 - CLOSE_TOLERANCE), fairPrice - CLOSE_ALLOWANCE_USD / size);
  const limitPrice = Math.max(0.00001, Math.ceil(floorRaw * 1e5 - 1e-7) / 1e5);
  if (bid < limitPrice - 1e-9) return { ...base, limitPrice, closable: false, reason: "price_too_far" };
  const depth = book.bids.filter((l) => l.px >= limitPrice - 1e-9).reduce((sum, l) => sum + l.sz, 0);
  if (depth < size) return { ...base, limitPrice, closable: false, reason: "no_counterparty" };
  const notional = round6(size * limitPrice);
  if (notional < MIN_ORDER_NOTIONAL) return { ...base, limitPrice, notional, closable: false, reason: "below_minimum" };
  return { ...base, limitPrice, notional, closable: true, reason: null };
}

export async function quoteBalance(b, info, { useFree = false } = {}) {
  const size = Math.floor(useFree ? b.free : b.total);
  return closeQuote(size, size > 0 ? await readBook(b.coin, info) : { bids: [], asks: [] });
}

export const STEP_LABELS = { cancel_orders: "Cancel open orders", close_positions: "Close positions" };
const HELD_REASONS = ["position_kept", "price_too_far", "no_counterparty"];

function nowMs(now) {
  if (typeof now === "function") return now();
  return Number.isFinite(now) ? now : Date.now();
}

export function isExpired(expiresAt, at) {
  const ms = Date.parse(expiresAt ?? "");
  return Number.isFinite(ms) && ms <= at;
}

export function closeOutSteps({ positions, orders, holdUntil }, reasons) {
  const rows = [{ key: "cancel_orders", label: STEP_LABELS.cancel_orders, state: orders.length ? "current" : "skipped", count: orders.length }];
  const close = { key: "close_positions", label: STEP_LABELS.close_positions, count: positions.length };
  if (positions.length === 0) {
    rows.push({ ...close, state: "skipped" });
    return rows;
  }
  close.state = orders.length ? "pending" : "current";
  if (positions.some((p) => !p.closable)) {
    close.reason = HELD_REASONS.find((r) => reasons.has(r)) ?? "no_counterparty";
    close.holdUntil = holdUntil;
  }
  rows.push(close);
  return rows;
}

export async function toCloseOut(state, { info = hlInfo, entries = null, now = null } = {}) {
  const at = nowMs(now);
  const positions = [];
  const held = [];
  const reasons = new Set();
  let latest = null;
  for (const b of state.balances) {
    const q = await quoteBalance(b, info);
    const key = `spot:${b.coin}`;
    const valueUsd = markUsd(b);
    if (q.reason === "below_minimum") {
      held.push({ key, title: b.title, valueUsd });
      continue;
    }
    const expired = isExpired(b.expiresAt, at);
    const closable = q.closable && !expired;
    if (!closable) {
      reasons.add(expired ? "position_kept" : q.reason);
      const ms = Date.parse(b.expiresAt ?? "");
      if (!expired && Number.isFinite(ms) && (latest === null || ms > Date.parse(latest))) latest = b.expiresAt;
    }
    const entry = entries?.get?.(b.coin);
    positions.push({
      key,
      title: b.title,
      valueUsd,
      size: b.total,
      fairPrice: q.fairPrice,
      fairSource: q.fairSource,
      closePrice: q.closePrice,
      entryPrice: entry !== undefined && entry > 0 ? entry : null,
      expiresAt: b.expiresAt ?? null,
      closable,
    });
  }
  const out = {
    freeUsd: 0,
    inTransitUsd: 0,
    positions: positions.slice(0, MAX_ROWS),
    orders: state.orders.slice(0, MAX_ROWS).map((o) => ({ key: `oid:${o.oid}`, title: o.title, reservedUsd: o.reservedUsd })),
    held: held.slice(0, MAX_HELD),
    holdUntil: latest,
    moves: [],
  };
  out.steps = closeOutSteps(out, reasons);
  return out;
}

export async function readCloseOut(address, deps = {}) {
  return toCloseOut(await readOutcomeState(address, deps), deps);
}

export function closeOutToPrecheck(closeOut) {
  return {
    venue: VENUE_ID,
    readable: true,
    reason: null,
    freeUsd: closeOut.freeUsd,
    inTransitUsd: closeOut.inTransitUsd,
    positions: closeOut.positions.map((p) => ({ key: p.key, title: p.title, valueUsd: p.valueUsd, closable: p.closable })),
    orders: closeOut.orders,
    held: closeOut.held,
    steps: closeOut.steps,
    moves: closeOut.moves,
  };
}
