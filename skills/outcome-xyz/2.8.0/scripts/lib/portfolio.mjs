import { buildNotices } from "./notices.mjs";
import { toCloseOut } from "./closeout.mjs";
import { AGENT_KEY_LABEL, loadSigner, okEnvelope, errorEnvelope, parseArgs, SkillError, createHip4, readHlBalances, outcomeCatalog, round6, num } from "./common.mjs";

export const MAX_POSITIONS = 50;
export const MAX_ORDERS = 50;
export const FILLS_LOOKBACK_START_MS = 0;

const ADDRESS_RE = /^0x[0-9a-fA-F]{40}$/;

export function readAddress(args) {
  if (args.address !== undefined) return args.address;
  if (args.wallet !== undefined) return args.wallet;
  throw new SkillError("BAD_ARGS", "--address is required");
}

export function assertWallet(wallet) {
  if (!ADDRESS_RE.test(String(wallet ?? ""))) throw new SkillError("BAD_ARGS", "--address must be a 0x address");
  return wallet;
}

export function mapVenueError(err) {
  if (err instanceof SkillError && err.code === "BAD_ARGS") return err;
  const text = `${err?.code ?? ""} ${err?.message ?? err}`;
  const status = Number(err?.status ?? err?.statusCode ?? err?.response?.status);
  if (status === 429 || /\b429\b|rate.?limit/i.test(text)) {
    return new SkillError("RATE_LIMITED", "Hyperliquid rate-limited the read.", { hint: "Retry in a few minutes." });
  }
  if ((status >= 500 && status < 600) || /\b5\d\d\b|HL_UNREACHABLE|fetch failed|ECONN|ENOTFOUND|ETIMEDOUT|timed? ?out|network|socket/i.test(text)) {
    return new SkillError("VENUE_DOWN", "Hyperliquid could not be reached.", { hint: "Retry in a few minutes." });
  }
  return new SkillError("UNEXPECTED", String(err?.message ?? err).slice(0, 200), { hint: "Unexpected failure. Retry in a few minutes; if it repeats, tell the owner." });
}

async function withHip4(deps, fn) {
  if (deps?.hip4) return fn(deps.hip4);
  const hip4 = await createHip4();
  try {
    return await fn(hip4);
  } finally {
    hip4.destroy();
  }
}

async function loadParseSideCoin(deps) {
  if (deps?.parseSideCoin) return deps.parseSideCoin;
  return (await import("@outcome.xyz/hip4")).parseSideCoin;
}

async function catalogFor(hip4, deps) {
  const parseSideCoin = await loadParseSideCoin(deps);
  const markets = await hip4.events.fetchMarkets();
  return outcomeCatalog(markets, parseSideCoin);
}

const PAYOUT_L10N = { ko: "적중 시 지급액", zh: "若赢可得" };

function line(key, label, kind, value) {
  return { key, label, kind, value, show: "card" };
}

function cents(value) {
  return Math.round(Math.max(value, 0) * 100) / 100;
}

export function toPosition(p, describe) {
  const size = num(p.shares) ?? 0;
  const avg = num(p.avgCost);
  const mark = num(p.currentPrice);
  const entryPrice = avg !== null && avg > 0 ? avg : null;
  const markPrice = mark !== null && mark > 0 ? mark : null;
  const meta = describe ? describe(p.outcome) : { market: null, outcome: null };
  const coin = `#${String(p.outcome).slice(1)}`;
  const details = [{ label: "Coin", value: coin }];
  const payout = num(p.potentialPayout);
  if (payout !== null) details.push({ label: "Pays if it wins (USD)", value: String(payout) });
  const lines = [
    line("paid", "Paid", "usd", entryPrice !== null ? cents(entryPrice * size) : null),
    { ...line("payout", "Pays if it wins", "usd", payout !== null ? cents(payout) : null), l10n: PAYOUT_L10N },
    line("expires", "Expires", "time", meta.expiresAt ?? null),
  ];
  return {
    id: coin,
    market: String(p.parsedMarketQuestion || p.marketQuestion || meta.market || p.parsedEventTitle || p.eventTitle || coin),
    outcome: meta.outcome ?? null,
    side: String(p.parsedOutcomeName || p.outcomeName || meta.side || meta.outcome || ""),
    size,
    unit: "shares",
    entryPrice,
    markPrice,
    valueUsd: markPrice !== null ? round6(size * markPrice) : null,
    pnlUsd: entryPrice !== null && markPrice !== null ? round6((markPrice - entryPrice) * size) : null,
    lines,
    details,
  };
}

export async function getPositions(wallet, deps = {}) {
  assertWallet(wallet);
  return withHip4(deps, async (hip4) => {
    const raw = await hip4.account.fetchPositions(wallet);
    const held = raw.filter((p) => (num(p.shares) ?? 0) > 0);
    const needsNames = held.some((p) => !(p.parsedMarketQuestion || p.marketQuestion));
    let catalog = null;
    if (held.length > 0) {
      try {
        catalog = await catalogFor(hip4, deps);
      } catch (err) {
        if (needsNames) throw err;
      }
    }
    const { describe } = catalog ?? outcomeCatalog([], await loadParseSideCoin(deps));
    return held.map((p) => toPosition(p, describe));
  });
}

export async function getOpenOrders(wallet, deps = {}) {
  assertWallet(wallet);
  return withHip4(deps, async (hip4) => {
    const raw = await hip4.account.fetchOpenOrders(wallet);
    const { isOutcomeCoin, describe } = await catalogFor(hip4, deps);
    return raw
      .filter((o) => isOutcomeCoin(o.coin))
      .map((o) => {
        const meta = describe(o.coin);
        const price = num(o.limitPx);
        const size = num(o.sz) ?? 0;
        const buy = o.side === "B";
        return {
          id: String(o.oid),
          market: String(meta.market ?? o.coin),
          outcome: meta.outcome ?? null,
          side: buy ? "buy" : "sell",
          type: "limit",
          price,
          size,
          unit: "shares",
          filled: null,
          reservedUsd: buy && price !== null ? round6(price * size) : null,
          placedAt: Number.isFinite(Number(o.timestamp)) ? new Date(Number(o.timestamp)).toISOString() : null,
        };
      });
  });
}

export async function getBalances(wallet, deps = {}) {
  assertWallet(wallet);
  const hl = await (deps.readBalances ?? readHlBalances)(wallet);
  return {
    spotUsdcTotal: hl.spotUsdcTotal,
    spotUsdcFree: hl.spotUsdcFree,
    spotUsdcHold: hl.spotUsdcHold,
    perpsWithdrawable: hl.perpsWithdrawable,
  };
}

export async function hasOutcomeHistory(wallet, deps = {}) {
  assertWallet(wallet);
  return withHip4(deps, async (hip4) => {
    const parseSideCoin = await loadParseSideCoin(deps);
    const { isOutcomeCoin } = outcomeCatalog([], parseSideCoin);
    const [orders, fills] = await Promise.all([
      hip4.account.fetchOpenOrders(wallet),
      hip4.client.fetchUserFillsByTime(wallet, FILLS_LOOKBACK_START_MS, Date.now()),
    ]);
    return orders.some((o) => isOutcomeCoin(o.coin)) || fills.some((f) => isOutcomeCoin(f.coin));
  });
}

export function toPortfolio({ wallet, positions, asOf }) {
  const all = Array.isArray(positions) ? positions : [];
  const ranked = [...all].sort((a, b) => (b.valueUsd ?? 0) - (a.valueUsd ?? 0));
  const valueUsd = round6(Math.max(0, all.reduce((sum, p) => sum + (p.valueUsd ?? 0), 0)));
  return {
    wallet,
    asOf,
    currency: "USD",
    valueUsd,
    availableUsd: null,
    positions: ranked.slice(0, MAX_POSITIONS).map((p) => ({ ...p, details: p.details?.slice(0, 8) })),
    orders: null,
  };
}

function memoized(hip4) {
  const cache = new Map();
  const once = (name, fn) => (...args) => {
    const key = `${name}:${JSON.stringify(args)}`;
    if (!cache.has(key)) cache.set(key, fn(...args));
    return cache.get(key);
  };
  return {
    account: {
      fetchPositions: once("positions", (...a) => hip4.account.fetchPositions(...a)),
      fetchOpenOrders: once("orders", (...a) => hip4.account.fetchOpenOrders(...a)),
    },
    events: { fetchMarkets: once("markets", (...a) => hip4.events.fetchMarkets(...a)) },
    client: hip4.client,
    destroy: () => hip4.destroy?.(),
  };
}

export function closeOutState({ positionsRaw, ordersRaw, markets, parse }) {
  const { isOutcomeCoin, describe } = outcomeCatalog(markets, parse);
  const expiry = new Map();
  for (const m of Array.isArray(markets) ? markets : []) {
    const ms = Number(m.expiry);
    if (Number.isFinite(ms) && ms > 0) expiry.set(String(m.outcomeId), new Date(ms).toISOString().replace("Z", "+00:00"));
  }
  const nameOf = (coin, p = {}) => {
    const meta = describe(coin);
    const market = p.parsedMarketQuestion || p.marketQuestion || meta.market || coin;
    const side = p.parsedOutcomeName || p.outcomeName || meta.side || meta.outcome || "";
    return `${market} (${side})`.slice(0, 120);
  };
  const balances = positionsRaw
    .map((p) => {
      const coin = `#${String(p.outcome).slice(1)}`;
      const total = num(p.shares) ?? 0;
      const mark = num(p.currentPrice);
      return { coin, total, free: total, mid: mark !== null && mark > 0 ? mark : null, title: nameOf(coin, p), expiresAt: expiry.get(describe(coin).marketId) ?? null };
    })
    .filter((b) => b.total > 0);
  const orders = ordersRaw
    .filter((o) => isOutcomeCoin(o.coin))
    .map((o) => {
      const price = num(o.limitPx);
      const size = num(o.sz) ?? 0;
      const buy = o.side === "B";
      return { oid: Number(o.oid), coin: o.coin, title: `${buy ? "Buy" : "Sell"} ${size} ${nameOf(o.coin)}`.slice(0, 120), reservedUsd: buy && price !== null ? round6(price * size) : null };
    });
  return { balances, orders };
}

export async function readPortfolio(wallet, deps = {}) {
  assertWallet(wallet);
  return withHip4(deps, async (rawHip4) => {
    const hip4 = memoized(rawHip4);
    const inner = { ...deps, hip4 };
    const positions = await getPositions(wallet, inner);
    if (positions.length === 0 && !(await hasOutcomeHistory(wallet, inner))) return { status: "not_used", data: null };
    const data = toPortfolio({ wallet, positions, asOf: new Date().toISOString() });
    const parse = await loadParseSideCoin(inner);
    const classifyOutcome = deps.classifyOutcome ?? (await import("@outcome.xyz/hip4")).classifyOutcome;
    const { isOutcomeCoin } = outcomeCatalog([], parse);
    const positionsRaw = (await hip4.account.fetchPositions(wallet).catch(() => [])).filter((p) => (num(p.shares) ?? 0) > 0);
    const preview = deps.preview ?? process.env.BEVO_NOTICE_PREVIEW === "1";
    const { notices, awakeUntil } = await buildNotices(wallet, hip4, {
      parse,
      isOutcomeCoin,
      deps: { ...inner, classifyOutcome },
      now: deps.now ?? Date.now(),
      preview,
      positionsRaw,
    });
    const entries = new Map();
    for (const p of positionsRaw) {
      const avg = num(p.avgCost);
      if (avg !== null && avg > 0) entries.set(`#${String(p.outcome).slice(1)}`, avg);
    }
    let view = null;
    try {
      const [ordersRaw, markets] = await Promise.all([hip4.account.fetchOpenOrders(wallet), hip4.events.fetchMarkets()]);
      const state = closeOutState({ positionsRaw, ordersRaw, markets, parse });
      view = await (deps.readCloseOut ?? toCloseOut)(state, { ...(deps.info ? { info: deps.info } : {}), entries });
    } catch (err) {
      console.error(`[outcome-xyz] closeOut unavailable: ${err?.code ?? ""} ${err?.message ?? err}`);
    }
    return { status: "done", data, notices, awakeUntil, closeOut: view };
  });
}

export async function knownAccountFor(wallet, deps = {}) {
  try {
    const signerMod = deps.signerMod ?? (await loadSigner());
    if (typeof signerMod?.getSecret !== "function" || typeof signerMod?.venueCredentialName !== "function") return false;
    const name = signerMod.venueCredentialName(AGENT_KEY_LABEL, wallet);
    if (!name) return false;
    const { status } = await signerMod.getSecret(name);
    return status === "ok";
  } catch {
    return false;
  }
}

const SUBCOMMANDS = new Set(["positions", "orders", "balances"]);
const BAD_ARGS_HINT = "Pass --address <0x wallet address>, optionally after positions, orders or balances.";

export async function portfolioEnvelope(argv, deps = {}) {
  try {
    return await portfolioBody([...argv], deps);
  } catch (err) {
    if (err instanceof SkillError && err.code === "BAD_ARGS" && !err.hint) err.hint = BAD_ARGS_HINT;
    throw err;
  }
}

async function portfolioBody(argv, deps) {
  const sub = argv[0] && !argv[0].startsWith("-") ? argv.shift() : null;
  if (sub && !SUBCOMMANDS.has(sub)) throw new SkillError("BAD_ARGS", `unknown subcommand ${sub}`);
  const args = parseArgs(argv, { walletid: { type: "string" }, wallet: { type: "string" }, address: { type: "string" } });
  const wallet = assertWallet(readAddress(args));
  try {
    if (sub === "positions") return okEnvelope("done", { wallet, asOf: new Date().toISOString(), positions: await getPositions(wallet, deps) });
    if (sub === "orders") {
      return okEnvelope("done", { wallet, asOf: new Date().toISOString(), note: "Outcome open orders only", orders: await getOpenOrders(wallet, deps) });
    }
    if (sub === "balances") {
      return okEnvelope("done", { wallet, asOf: new Date().toISOString(), note: "Hyperliquid spot USDC, not part of the Outcome portfolio value", balances: await getBalances(wallet, deps) });
    }
    const { status, data, notices, awakeUntil, closeOut } = await readPortfolio(wallet, deps);
    const envelope = okEnvelope(status, data);
    if (status === "done") {
      Object.assign(envelope, { notices, awakeUntil });
      if (closeOut) envelope.closeOut = closeOut;
    }
    return envelope;
  } catch (err) {
    const e = mapVenueError(err);
    if (e.code === "BAD_ARGS") throw e;
    const envelope = errorEnvelope(e.code, e.message, { hint: e.hint });
    if (!sub && (await knownAccountFor(wallet, deps))) envelope.knownAccount = true;
    return envelope;
  }
}
