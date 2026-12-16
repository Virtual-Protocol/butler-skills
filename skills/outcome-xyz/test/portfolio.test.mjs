import { test } from "node:test";
import assert from "node:assert/strict";
import { parseSideCoin } from "@outcome.xyz/hip4";
import { SkillError, placedFrom, rememberPlacedFrom, placedFromOf } from "../scripts/lib/common.mjs";
import { readFileSync, mkdtempSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { precheck as precheckVenue, withdraw as withdrawVenue, runVenue, sellCloid, runKeyFor, withdrawCloid, titleBook } from "../scripts/venue.mjs";
import { closeQuote, toCloseOut } from "../scripts/lib/closeout.mjs";
import { getPositions, getOpenOrders, getBalances, toPortfolio, readPortfolio, mapVenueError, readAddress } from "../scripts/lib/portfolio.mjs";

const WALLET = "0x1111111111111111111111111111111111111111";
const ASOF = "2026-11-25T10:00:00.000Z";

const MARKETS = [
  {
    outcomeId: 29102,
    name: "Bulgaria v Iceland",
    parsedName: "Bulgaria v Iceland",
    parsedQuestionName: "Who wins?",
    sides: [
      { coin: "#291020", name: "Yes", parsedName: "Yes" },
      { coin: "#291021", name: "No", parsedName: "No" },
    ],
  },
];

const RAW_POSITIONS = [
  {
    marketId: "29102",
    eventTitle: "Match",
    marketQuestion: "Bulgaria v Iceland",
    parsedMarketQuestion: "Bulgaria v Iceland",
    outcome: "#291020",
    outcomeName: "Yes",
    parsedOutcomeName: "Yes",
    shares: "25.000000",
    avgCost: "0.450000",
    currentPrice: "0.5",
    unrealizedPnl: "1.250000",
    potentialPayout: "25.000000",
  },
  {
    marketId: "29102",
    eventTitle: "Match",
    marketQuestion: "Bulgaria v Iceland",
    parsedMarketQuestion: "Bulgaria v Iceland",
    outcome: "#291021",
    outcomeName: "No",
    parsedOutcomeName: "No",
    shares: "10.000000",
    avgCost: "0",
    currentPrice: "0.25",
    unrealizedPnl: "2.5",
    potentialPayout: "10.000000",
  },
];

function fakeHip4({ positions = [], orders = [], fills = [], markets = MARKETS, fail = null, settledMap = {} } = {}) {
  const guard = (v) => async () => {
    if (fail) throw fail;
    return v;
  };
  return {
    account: { fetchPositions: guard(positions), fetchOpenOrders: guard(orders) },
    events: { fetchMarkets: guard(markets) },
    client: { fetchUserFillsByTime: guard(fills), fetchSettledOutcome: async (id) => settledMap[id] ?? null, fetchOutcomeTemplates: async () => [] },
    destroy() {},
  };
}

const deps = (hip4, extra = {}) => ({ hip4, parseSideCoin, readHistoricalOrders: async () => [], readCloseOut: async () => null, preview: false, ...extra });

function positionLines(paid, payout, expires) {
  return [
    { key: "paid", label: "Paid", kind: "usd", value: paid, show: "card" },
    { key: "payout", label: "Pays if it wins", kind: "usd", value: payout, show: "card", l10n: { ko: "적중 시 지급액", zh: "若赢可得" } },
    { key: "expires", label: "Expires", kind: "time", value: expires, show: "card" },
  ];
}

function assertCaps(p) {
  assert.equal(p.currency, "USD");
  assert.ok(p.valueUsd >= 0);
  assert.ok(Number.isFinite(Date.parse(p.asOf)));
  assert.ok(p.positions.length <= 50);
  assert.ok(p.orders === null || p.orders.length <= 50);
  for (const pos of p.positions) assert.ok((pos.details ?? []).length <= 8);
}

test("fixture bets map to the exact portfolio/v1 output", async () => {
  const positions = await getPositions(WALLET, deps(fakeHip4({ positions: RAW_POSITIONS })));
  const out = toPortfolio({ wallet: WALLET, positions, asOf: ASOF });
  assert.deepEqual(out, {
    wallet: WALLET,
    asOf: ASOF,
    currency: "USD",
    valueUsd: 15,
    availableUsd: null,
    positions: [
      {
        id: "#291020",
        market: "Bulgaria v Iceland",
        outcome: "YES",
        side: "Yes",
        size: 25,
        unit: "shares",
        entryPrice: 0.45,
        markPrice: 0.5,
        valueUsd: 12.5,
        pnlUsd: 1.25,
        lines: positionLines(11.25, 25, null),
        details: [
          { label: "Coin", value: "#291020" },
          { label: "Pays if it wins (USD)", value: "25" },
        ],
      },
      {
        id: "#291021",
        market: "Bulgaria v Iceland",
        outcome: "NO",
        side: "No",
        size: 10,
        unit: "shares",
        entryPrice: null,
        markPrice: 0.25,
        valueUsd: 2.5,
        pnlUsd: null,
        lines: positionLines(null, 10, null),
        details: [
          { label: "Coin", value: "#291021" },
          { label: "Pays if it wins (USD)", value: "10" },
        ],
      },
    ],
    orders: null,
  });
  assertCaps(out);
});

test("valueUsd sums bets at mark and skips unpriced ones", () => {
  const out = toPortfolio({
    wallet: WALLET,
    asOf: ASOF,
    positions: [
      { id: "a", valueUsd: 3.3 },
      { id: "b", valueUsd: 1.1 },
      { id: "c", valueUsd: null },
    ],
  });
  assert.equal(out.valueUsd, 4.4);
});

test("positions are capped at 50 but the value still counts all bets", () => {
  const positions = Array.from({ length: 60 }, (_, i) => ({ id: `#${i}`, valueUsd: 1, details: [] }));
  const out = toPortfolio({ wallet: WALLET, asOf: ASOF, positions });
  assert.equal(out.positions.length, 50);
  assert.equal(out.valueUsd, 60);
});

test("an empty account that traded before is done with valueUsd 0", async () => {
  const hip4 = fakeHip4({ fills: [{ coin: "#291020" }] });
  const r = await readPortfolio(WALLET, deps(hip4));
  assert.equal(r.status, "done");
  assert.equal(r.data.valueUsd, 0);
  assert.deepEqual(r.data.positions, []);
  assertCaps(r.data);
});

test("a wallet that never touched outcomes is not_used", async () => {
  const hip4 = fakeHip4({ fills: [{ coin: "BTC" }, { coin: "@107" }], orders: [{ coin: "ETH" }] });
  const r = await readPortfolio(WALLET, deps(hip4));
  assert.deepEqual(r, { status: "not_used", data: null });
});

test("held bets are done even with no fills", async () => {
  const r = await readPortfolio(WALLET, deps(fakeHip4({ positions: [RAW_POSITIONS[0]] })));
  assert.equal(r.status, "done");
  assert.equal(r.data.valueUsd, 12.5);
});

test("open outcome orders are mapped and non-outcome orders dropped", async () => {
  const orders = [
    { coin: "#291020", side: "B", limitPx: "0.4", sz: "10", oid: 77, timestamp: 1764064800000 },
    { coin: "#291021", side: "A", limitPx: "0.6", sz: "5", oid: 78, timestamp: 1764064800000 },
    { coin: "BTC", side: "B", limitPx: "1", sz: "1", oid: 79, timestamp: 1764064800000 },
  ];
  const out = await getOpenOrders(WALLET, deps(fakeHip4({ orders })));
  assert.equal(out.length, 2);
  assert.deepEqual(out[0], {
    id: "77",
    market: "Bulgaria v Iceland",
    outcome: "YES",
    side: "buy",
    type: "limit",
    price: 0.4,
    size: 10,
    unit: "shares",
    filled: null,
    reservedUsd: 4,
    placedAt: "2025-11-25T10:00:00.000Z",
  });
  assert.equal(out[1].reservedUsd, null);
  assert.equal(out[1].outcome, "NO");
});

test("balances come from the injected Hyperliquid read", async () => {
  const out = await getBalances(WALLET, {
    readBalances: async () => ({ spotUsdcTotal: 14.74, spotUsdcFree: 14.74, spotUsdcHold: 0, perpsWithdrawable: 0, spotBalances: [{ secret: "x" }] }),
  });
  assert.deepEqual(out, { spotUsdcTotal: 14.74, spotUsdcFree: 14.74, spotUsdcHold: 0, perpsWithdrawable: 0 });
});

test("HTTP 429 maps to RATE_LIMITED", async () => {
  const fail = new SkillError("HL_INFO_FAILED", "HL info spotClearinghouseState responded 429");
  await assert.rejects(readPortfolio(WALLET, deps(fakeHip4({ fail }))).catch((e) => Promise.reject(mapVenueError(e))), (e) => e.code === "RATE_LIMITED");
});

test("5xx and network failures map to VENUE_DOWN", () => {
  assert.equal(mapVenueError(new Error("HL info allMids responded 503")).code, "VENUE_DOWN");
  assert.equal(mapVenueError(new SkillError("HL_UNREACHABLE", "Hyperliquid info API failed: fetch failed")).code, "VENUE_DOWN");
  assert.equal(mapVenueError(Object.assign(new Error("boom"), { status: 502 })).code, "VENUE_DOWN");
});

test("anything else is UNEXPECTED and a bad wallet is BAD_ARGS", async () => {
  assert.equal(mapVenueError(new Error("kaboom")).code, "UNEXPECTED");
  await assert.rejects(getPositions("nope", deps(fakeHip4())), (e) => e.code === "BAD_ARGS");
});

test("reads --address, ignoring a --walletid beside it, and still reads a lone --wallet address", () => {
  assert.equal(readAddress({ walletid: "11111111-2222-4333-8444-555555555555", address: WALLET }), WALLET);
  assert.equal(readAddress({ wallet: WALLET }), WALLET);
  assert.throws(() => readAddress({}), (err) => err instanceof SkillError && err.code === "BAD_ARGS");
});

const VENUE_WALLET_ID = "11111111-2222-4333-8444-555555555555";
const AGENT = "0x2222222222222222222222222222222222222222";
const BET_PRICE = { "#291020": "0.5", "#291021": "0.5", "#300010": "0.1" };

function fakeVenueInfo({ balances = [], orders = [], mids = BET_PRICE, books = {}, fail = null } = {}) {
  const state = { balances: balances.map((b) => ({ ...b })), orders: orders.map((o) => ({ ...o })) };
  const calls = [];
  const info = async (body) => {
    calls.push(body.type);
    if (fail) throw fail;
    switch (body.type) {
      case "spotClearinghouseState":
        return { balances: state.balances };
      case "openOrders":
        return state.orders;
      case "allMids":
        return mids;
      case "outcomeMeta":
        return { outcomes: [{ outcome: 29102, name: "Bulgaria v Iceland", sideSpecs: [{ name: "Yes" }, { name: "No" }] }] };
      case "l2Book":
      {
        const b = books[body.coin];
        if (!b) return { levels: [[], []] };
        const book = typeof b === "string" ? { bid: b, ask: String(Number(b) + 0.02) } : b;
        const side = (px) => (px ? [{ px, sz: "1000", n: 1 }] : []);
        return { levels: [side(book.bid), side(book.ask)] };
      }
      case "orderStatus":
        return { status: "unknownOid" };
      case "extraAgents":
        return [{ address: AGENT, name: "Butler", validUntil: Date.now() + 100 * 86_400_000 }];
      case "userRole":
        return { role: "agent", data: { user: WALLET } };
      default:
        throw new Error(`unexpected info ${body.type}`);
    }
  };
  return { info, state, calls };
}

function fakeVenueSigner({ pinned = { walletId: VENUE_WALLET_ID, address: WALLET.toUpperCase().replace("0X", "0x") } } = {}) {
  const calls = { mainSigner: 0, agentKey: [] };
  const mod = {
    SESSION_WALLET_DEFAULT: true,
    AGENT_KEY_STORE: "vault",
    mainSigner: async () => {
      calls.mainSigner++;
      throw new Error("mainSigner must not be called");
    },
    agentKey: async (opts) => {
      calls.agentKey.push(opts);
      return { address: AGENT, toViemAccount: () => ({ address: AGENT, signTypedData: async () => "0x" }) };
    },
  };
  if (pinned !== undefined) mod.pinnedWallet = () => pinned;
  return { mod, calls };
}

function fakeExchange(venue, { fill = () => "all" } = {}) {
  const calls = [];
  const orders = [];
  const statuses = new Map();
  const target = {
    cancel: async ({ cancels }) => {
      venue.state.orders = venue.state.orders.filter((o) => !cancels.some((c) => c.o === o.oid));
      for (const b of venue.state.balances) b.hold = "0";
      return { response: { data: { statuses: cancels.map(() => "success") } } };
    },
    order: async ({ orders: wires }) => {
      orders.push(...wires);
      const w = wires[0];
      const how = fill(w);
      statuses.set(w.c, how === "all" ? "filled" : how === "none" ? "rejected" : "canceled");
      if (how === "none") {
        const err = new Error("Order could not immediately match against any resting orders.");
        err.name = "ApiRequestError";
        throw err;
      }
      const coin = `+${String(w.a - 1e8)}`;
      const bal = venue.state.balances.find((b) => b.coin === coin);
      const sz = how === "all" ? Number(w.s) : Math.floor(Number(w.s) / 2);
      bal.total = String(Number(bal.total) - sz);
      return { response: { data: { statuses: [{ filled: { oid: 1, totalSz: String(sz), avgPx: w.p } }] } } };
    },
  };
  const exchange = new Proxy(target, {
    get(t, prop) {
      if (typeof prop === "string") calls.push(prop);
      return t[prop];
    },
  });
  return { exchange, calls, orders, statuses };
}

const venueSdk = {
  assetIdOf: (coin) => 1e8 + Number(coin.slice(1)),
  formatPrice: (p) => String(Number(p)),
};

function venueDeps(venue, signer, exchange) {
  return { info: venue.info, signerMod: signer.mod, exchange: exchange?.exchange, sdk: venueSdk, now: () => 1_800_000_000_000 };
}

test("venue precheck reports only # bets and their orders, with freeUsd 0", async () => {
  const venue = fakeVenueInfo({
    balances: [
      { coin: "USDC", total: "500", hold: "0" },
      { coin: "HYPE", total: "3", hold: "0" },
      { coin: "+291020", total: "25", hold: "0" },
      { coin: "+300010", total: "10", hold: "0" },
      { coin: "+999990", total: "40", hold: "0" },
    ],
    orders: [
      { coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" },
      { coin: "BTC", oid: 78, side: "B", limitPx: "90000", sz: "1" },
      { coin: "@107", oid: 79, side: "A", limitPx: "30", sz: "1" },
    ],
    books: { "#291020": "0.49" },
  });
  const out = await precheckVenue({ address: WALLET }, { info: venue.info });
  assert.equal(out.venue, "outcomexyz");
  assert.equal(out.readable, true);
  assert.equal(out.freeUsd, 0);
  assert.equal(out.inTransitUsd, 0);
  assert.deepEqual(out.positions, [
    { key: "spot:#291020", title: "Bulgaria v Iceland (Yes)", valueUsd: 12.5, closable: true },
    { key: "spot:#300010", title: "Outcome market 30001 (Yes)", valueUsd: 1, closable: false },
    { key: "spot:#999990", title: "Outcome market 99999 (Yes)", valueUsd: null, closable: false },
  ]);
  assert.deepEqual(out.orders, [{ key: "oid:77", title: "Buy 10 Bulgaria v Iceland (No)", reservedUsd: 4 }]);
  assert.deepEqual(out.held, []);
});

test("venue precheck holds a dust bet, and keeps a bet with no book as an open position", async () => {
  const venue = fakeVenueInfo({
    balances: [
      { coin: "+291020", total: "10", hold: "0" },
      { coin: "+291021", total: "30", hold: "0" },
      { coin: "+300010", total: "40", hold: "0" },
    ],
    mids: { "#291020": "0.21", "#291021": "0.5", "#300010": "0.5" },
    books: { "#291020": "0.20", "#300010": "0.48" },
  });
  const out = await precheckVenue({ address: WALLET }, { info: venue.info });
  assert.deepEqual(out.positions, [
    { key: "spot:#291021", title: "Bulgaria v Iceland (No)", valueUsd: 15, closable: false },
    { key: "spot:#300010", title: "Outcome market 30001 (Yes)", valueUsd: 20, closable: true },
  ]);
  assert.deepEqual(out.held, [{ key: "spot:#291020", title: "Bulgaria v Iceland (Yes)", valueUsd: 2.1 }]);
  assert.equal(venue.calls.filter((t) => t === "l2Book").length, 3);

  const signer = fakeVenueSigner();
  const ex = fakeExchange(venue);
  const w = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, venueDeps(venue, signer, ex));
  assert.deepEqual(w.moved.map((m) => m.key), ["spot:#300010"]);
  assert.deepEqual(w.kept.map((k) => [k.key, k.reason]), [["spot:#291020", "below_minimum"], ["spot:#291021", "no_counterparty"]]);
});

test("venue precheck: a Solana address is readable and empty, an HL error is unreadable", async () => {
  const venue = fakeVenueInfo({ balances: [{ coin: "+291020", total: "25", hold: "0" }] });
  const sol = await precheckVenue({ address: "7EcDhSYGxXyscszYEp35KHN8vvw3svAuLKTzXwCFLtV" }, { info: venue.info });
  assert.deepEqual(sol, { venue: "outcomexyz", readable: true, reason: null, freeUsd: 0, inTransitUsd: 0, positions: [], orders: [], held: [] });
  assert.equal(venue.calls.length, 0);
  const down = await precheckVenue({ address: WALLET }, fakeVenueInfo({ fail: new SkillError("HL_UNREACHABLE", "fetch failed") }));
  assert.equal(down.readable, false);
  assert.match(down.reason, /fetch failed/);
});

test("venue precheck over the real info client: a 429 is unreadable", async () => {
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response("rate limited", { status: 429 });
  try {
    const out = await runVenue(["precheck", "--walletid", VENUE_WALLET_ID, "--address", WALLET, "--json"]);
    assert.equal(out.code, 0);
    assert.equal(out.out.readable, false);
  } finally {
    globalThis.fetch = realFetch;
  }
});

test("venue precheck imports no installed package", () => {
  const imports = (file) => [...readFileSync(new URL(file, import.meta.url), "utf8").matchAll(/^import [^;]*? from "([^"]+)";/gms)].map((m) => m[1]);
  for (const spec of [...imports("../scripts/venue.mjs"), ...imports("../scripts/lib/common.mjs")]) {
    assert.ok(spec.startsWith("node:") || spec.startsWith("./"), spec);
  }
});

test("venue withdraw refuses an unpinned or mismatched signer and sends nothing", async () => {
  for (const pinned of [undefined, null, { walletId: "other", address: WALLET }, { walletId: VENUE_WALLET_ID, address: AGENT }]) {
    const venue = fakeVenueInfo({ balances: [{ coin: "+291020", total: "25", hold: "0" }], orders: [{ coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" }] });
    const signer = fakeVenueSigner({ pinned });
    if (pinned === undefined) delete signer.mod.pinnedWallet;
    const ex = fakeExchange(venue);
    const out = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, venueDeps(venue, signer, ex));
    assert.deepEqual(out.moved, []);
    assert.deepEqual(out.pending, []);
    assert.deepEqual(out.kept.map((k) => [k.key, k.reason]), [["oid:77", "refused"], ["spot:#291020", "refused"]]);
    assert.deepEqual(ex.calls, []);
    assert.equal(signer.calls.agentKey.length, 0);
    assert.equal(signer.calls.mainSigner, 0);
  }
});

test("venue withdraw --all cancels, sells with a bounded Ioc limit, and never calls mainSigner or a transfer", async () => {
  const venue = fakeVenueInfo({
    balances: [
      { coin: "USDC", total: "500", hold: "4" },
      { coin: "+291020", total: "25", hold: "5" },
      { coin: "+291021", total: "30", hold: "0" },
    ],
    orders: [{ coin: "#291020", oid: 77, side: "A", limitPx: "0.6", sz: "5" }],
    books: { "#291020": "0.47", "#291021": "0.5" },
  });
  const signer = fakeVenueSigner();
  const ex = fakeExchange(venue, { fill: (w) => (w.a === 1e8 + 291021 ? "none" : "all") });
  const out = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, venueDeps(venue, signer, ex));
  assert.equal(signer.calls.mainSigner, 0);
  assert.deepEqual(signer.calls.agentKey.map((o) => [o.label, o.create]), [["outcomexyz", false]]);
  assert.deepEqual([...new Set(ex.calls)].sort(), ["cancel", "order"]);
  assert.equal(ex.orders.length, 2);
  for (const w of ex.orders) {
    assert.deepEqual(w.t, { limit: { tif: "Ioc" } });
    assert.equal(w.b, false);
    assert.equal(w.r, false);
    assert.match(w.c, /^0x[0-9a-f]{32}$/);
  }
  assert.deepEqual(ex.orders.map((w) => [w.a, w.p, w.s]), [[1e8 + 291020, "0.432", "25"], [1e8 + 291021, "0.459", "30"]]);
  assert.deepEqual(out.moved, [
    { key: "oid:77", title: "Sell 5 Bulgaria v Iceland (Yes)", valueUsd: 0, txHash: null },
    { key: "spot:#291020", title: "Bulgaria v Iceland (Yes)", valueUsd: 11.75, txHash: null },
  ]);
  assert.deepEqual(out.kept, [{ key: "spot:#291021", title: "Bulgaria v Iceland (No)", valueUsd: 15, reason: "close_failed" }]);
});

test("venue withdraw: an under-$2 sell is below_minimum, and a re-run with nothing left is empty", async () => {
  const venue = fakeVenueInfo({ balances: [{ coin: "+291020", total: "3", hold: "0" }, { coin: "+291021", total: "10", hold: "0" }], books: { "#291020": "0.5", "#291021": "0.5" } });
  const signer = fakeVenueSigner();
  const ex = fakeExchange(venue);
  const first = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, venueDeps(venue, signer, ex));
  assert.deepEqual(first.kept, [{ key: "spot:#291020", title: "Bulgaria v Iceland (Yes)", valueUsd: 1.5, reason: "below_minimum" }]);
  assert.deepEqual(first.moved.map((m) => m.key), ["spot:#291021"]);

  const empty = fakeVenueInfo({ balances: [{ coin: "USDC", total: "20", hold: "0" }] });
  const again = fakeVenueSigner();
  const ex2 = fakeExchange(empty);
  for (const mode of ["all", "cash"]) {
    const out = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode }, venueDeps(empty, again, ex2));
    assert.deepEqual(out, { venue: "outcomexyz", mode, moved: [], pending: [], kept: [], empty: true, withdrawalSent: 0, holdUntil: null });
  }
  assert.deepEqual(ex2.calls, []);
  assert.equal(again.calls.mainSigner, 0);
});

test("venue withdraw --cash cancels orders and keeps the bets", async () => {
  const venue = fakeVenueInfo({ balances: [{ coin: "+291020", total: "25", hold: "0" }], orders: [{ coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" }] });
  const signer = fakeVenueSigner();
  const ex = fakeExchange(venue);
  const out = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "cash" }, venueDeps(venue, signer, ex));
  assert.deepEqual([...new Set(ex.calls)], ["cancel"]);
  assert.deepEqual(out.moved.map((m) => m.key), ["oid:77"]);
  assert.deepEqual(out.kept, [{ key: "spot:#291020", title: "Bulgaria v Iceland (Yes)", valueUsd: 12.5, reason: "position_kept" }]);
});

function capture(name, out) {
  const dir = process.env.VENUE_CAPTURE_DIR;
  if (dir) writeFileSync(join(dir, `${name}.json`), JSON.stringify(out));
}

function rememberingInfo(venue, ex) {
  return async (body) => {
    if (body.type === "orderStatus" && ex.statuses.has(body.oid)) return { status: "order", order: { status: ex.statuses.get(body.oid) } };
    return venue.info(body);
  };
}

test("venue withdraw output: empty, withdrawalSent and holdUntil on every path", async () => {
  const none = fakeVenueInfo({ balances: [{ coin: "USDC", total: "20", hold: "0" }] });
  const noPosition = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, venueDeps(none, fakeVenueSigner(), fakeExchange(none)));
  assert.equal(noPosition.empty, true);
  assert.equal(noPosition.withdrawalSent, 0);
  assert.equal(noPosition.holdUntil, null);
  capture("no-position", noPosition);

  const venue = expiringInfo({ orders: [{ coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" }] });
  const ex = fakeExchange(venue);
  const now = Date.parse("2026-11-01T00:00:00Z");
  const kept = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "cash" }, { ...venueDeps(venue, fakeVenueSigner(), ex), now: () => now });
  assert.deepEqual(kept.kept.map((k) => k.reason), ["position_kept", "position_kept", "position_kept"]);
  assert.equal(kept.empty, false);
  assert.equal(kept.withdrawalSent, 0);
  assert.equal(kept.holdUntil, Date.parse("2027-01-01T00:00:00Z") / 1000);
  capture("kept-bet", kept);

  const expired = expiringInfo({ books: { "#291020": "0.49", "#291021": "0.49", "#300010": "0.49" } });
  const afterAll = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, { ...venueDeps(expired, fakeVenueSigner(), fakeExchange(expired)), now: () => AFTER_EXPIRY });
  assert.deepEqual(afterAll.kept.map((k) => k.reason), ["position_kept"]);
  assert.equal(afterAll.empty, false);
  assert.equal(afterAll.holdUntil, null);

  const sold = fakeVenueInfo({ balances: [{ coin: "+291021", total: "10", hold: "0" }], books: { "#291021": "0.5" } });
  const allSold = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, venueDeps(sold, fakeVenueSigner(), fakeExchange(sold)));
  assert.deepEqual(allSold.moved.map((m) => m.key), ["spot:#291021"]);
  assert.equal(allSold.empty, true);
  assert.equal(allSold.withdrawalSent, 0);

  const refused = fakeVenueInfo({ balances: [{ coin: "+291020", total: "25", hold: "0" }] });
  const unpinned = await withdrawVenue({ walletId: "other", address: WALLET, mode: "all" }, venueDeps(refused, fakeVenueSigner(), fakeExchange(refused)));
  assert.equal(unpinned.empty, false);
  assert.equal(unpinned.withdrawalSent, 0);
  capture("refused", unpinned);
});

test("venue withdraw --idempotency-key: accepted, invalid refused, and the cloid comes from the key", async () => {
  const venue = fakeVenueInfo({ balances: [{ coin: "+291020", total: "25", hold: "0" }], books: { "#291020": "0.5" } });
  const ex = fakeExchange(venue);
  const res = await runVenue(["withdraw", "--walletid", VENUE_WALLET_ID, "--address", WALLET, "--all", "--json", "--idempotency-key", "copyexit:stop_1"], venueDeps(venue, fakeVenueSigner(), ex));
  assert.equal(res.code, 0);
  assert.deepEqual(ex.orders.map((w) => w.c), [sellCloid(VENUE_WALLET_ID, "#291020", "copyexit:stop_1|25|0")]);
  assert.equal(withdrawCloid(VENUE_WALLET_ID, "#291020", { idempotencyKey: "copyexit:stop_1", size: 25, attempt: 0 }), sellCloid(VENUE_WALLET_ID, "#291020", "copyexit:stop_1|25|0"));
  assert.notEqual(withdrawCloid(VENUE_WALLET_ID, "#291020", { idempotencyKey: "copyexit:stop_1", size: 25, attempt: 1 }), ex.orders[0].c);
  assert.equal(withdrawCloid(VENUE_WALLET_ID, "#291020", { size: 25, now: 1_800_000_000_000 }), sellCloid(VENUE_WALLET_ID, "#291020", runKeyFor(25, 1_800_000_000_000)));
  assert.equal(res.out.empty, true);

  for (const bad of ["", "has space", "a.b", "x".repeat(97), "é"]) {
    const v = fakeVenueInfo({ balances: [{ coin: "+291020", total: "25", hold: "0" }], books: { "#291020": "0.5" } });
    const e = fakeExchange(v);
    const out = await runVenue(["withdraw", "--walletid", VENUE_WALLET_ID, "--address", WALLET, "--all", `--idempotency-key=${bad}`], venueDeps(v, fakeVenueSigner(), e));
    assert.equal(out.code, 2, bad);
    assert.deepEqual(out.out.kept.map((k) => k.reason), ["refused"]);
    assert.equal(out.out.empty, false);
    assert.equal(out.out.withdrawalSent, 0);
    assert.deepEqual(e.calls, []);
  }
  const ok = await runVenue(["withdraw", "--walletid", VENUE_WALLET_ID, "--address", WALLET, "--cash", "--idempotency-key", "A".repeat(96)], venueDeps(fakeVenueInfo(), fakeVenueSigner(), fakeExchange(fakeVenueInfo())));
  assert.equal(ok.code, 0);
});

function keyedRun(balances, books) {
  const venue = fakeVenueInfo({ balances, books });
  let how = "all";
  const ex = fakeExchange(venue, { fill: () => how });
  const deps = { ...venueDeps(venue, fakeVenueSigner(), ex), info: rememberingInfo(venue, ex) };
  const run = (key = "copyexit:s1") => withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all", idempotencyKey: key }, deps);
  return { venue, ex, run, fill: (h) => (how = h) };
}

test("venue withdraw under a key: a partial fill, then a re-run sells the rest", async () => {
  const k = keyedRun([{ coin: "+291020", total: "25", hold: "0" }], { "#291020": "0.5" });
  k.fill("half");
  const first = await k.run();
  assert.deepEqual(first.moved.map((m) => m.key), ["spot:#291020"]);
  assert.equal(first.empty, false);
  k.fill("all");
  const again = await k.run();
  assert.deepEqual(k.ex.orders.map((w) => w.s), ["25", "13"]);
  assert.equal(k.ex.orders[1].c, withdrawCloid(VENUE_WALLET_ID, "#291020", { idempotencyKey: "copyexit:s1", size: 13, attempt: 0 }));
  assert.deepEqual(again.moved.map((m) => m.key), ["spot:#291020"]);
  assert.equal(again.empty, true);
  assert.equal(k.venue.state.balances[0].total, "0");
});

test("venue withdraw under a key: no fill, then a re-run retries with a new order id", async () => {
  const k = keyedRun([{ coin: "+291020", total: "10", hold: "0" }], { "#291020": "0.5" });
  k.fill("none");
  const first = await k.run();
  assert.deepEqual(first.kept.map((x) => x.reason), ["close_failed"]);
  k.fill("all");
  const again = await k.run();
  assert.deepEqual(k.ex.orders.map((w) => w.s), ["10", "10"]);
  assert.deepEqual(k.ex.orders.map((w) => w.c), [0, 1].map((attempt) => withdrawCloid(VENUE_WALLET_ID, "#291020", { idempotencyKey: "copyexit:s1", size: 10, attempt })));
  assert.equal(again.empty, true);
});

test("venue withdraw under a key: a full fill, then a re-run sends nothing", async () => {
  const k = keyedRun([{ coin: "+291020", total: "10", hold: "0" }], { "#291020": "0.5" });
  const first = await k.run();
  assert.equal(first.empty, true);
  const again = await k.run();
  assert.equal(k.ex.orders.length, 1);
  assert.equal(again.empty, true);
  k.venue.state.balances[0].total = "10";
  const stale = await k.run();
  assert.equal(k.ex.orders.length, 1);
  assert.deepEqual(stale.kept.map((x) => [x.key, x.reason]), [["spot:#291020", "close_failed"]]);
  const other = await k.run("copyexit:s2");
  assert.equal(k.ex.orders.length, 2);
  assert.equal(other.empty, true);
});

test("venue withdraw holdUntil covers every kept unexpired bet, never with empty", async () => {
  const now = Date.parse("2026-11-01T00:00:00Z");
  const venue = expiringInfo({ books: { "#291020": "0.49" } });
  const out = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, { ...venueDeps(venue, fakeVenueSigner(), fakeExchange(venue)), now: () => now });
  assert.deepEqual(out.kept.map((k) => [k.key, k.reason]), [["spot:#291021", "no_counterparty"], ["spot:#300010", "no_counterparty"]]);
  assert.equal(out.holdUntil, Date.parse("2027-01-01T00:00:00Z") / 1000);
  assert.equal(out.empty, false);
  capture("kept-no-counterparty", out);
});

test("venue cloids are deterministic per wallet, coin and run", () => {
  const a = sellCloid(VENUE_WALLET_ID, "#291020", runKeyFor(25, 1_800_000_000_000));
  assert.equal(a, sellCloid(VENUE_WALLET_ID, "#291020", runKeyFor(25, 1_800_000_100_000)));
  assert.notEqual(a, sellCloid(VENUE_WALLET_ID, "#291021", runKeyFor(25, 1_800_000_000_000)));
  assert.notEqual(a, sellCloid("other", "#291020", runKeyFor(25, 1_800_000_000_000)));
});

test("venue titles render template market names from outcomeTemplates", () => {
  const meta = {
    outcomes: [
      { outcome: 44963, name: "template:priceTouch", description: "perp:BTC|seconds:3|target:55000|time:20261201-0000", sideSpecs: [{ name: "template:Yes" }, { name: "template:No" }] },
      { outcome: 45943, name: "template:sportsContestWinner", description: "competition:NFL|stage:Regular Season|participantA:Tampa Bay Buccaneers|participantB:Carolina Panthers|shortNameA:TB|shortNameB:CAR", sideSpecs: [{ name: "template:{shortNameA}" }, { name: "template:{shortNameB}" }] },
      { outcome: 1490, name: "Plain market", description: "", sideSpecs: [{ name: "Yes" }, { name: "No" }] },
    ],
  };
  const templates = [
    { id: "priceTouch", name: "{perp} touches {target} by {time}", keywords: [["perp", "hlPerp"], ["target", "uDecimal"], ["time", "dateTime"]] },
    { id: "sportsContestWinner", name: "{competition} {stage}: {participantA} v {participantB}", keywords: [["participantA", "string"]] },
  ];
  const title = titleBook(meta, templates);
  assert.equal(title("#449630"), "BTC touches 55000 by Dec 1, 00:00 UTC (Yes)");
  assert.equal(title("#459431"), "NFL Regular Season: Tampa Bay Buccaneers v Carolina Panthers (CAR)");
  assert.equal(title("#14900"), "Plain market (Yes)");
  assert.equal(titleBook(meta)("#449630"), "Outcome market 44963 (Yes)");
});

const NOW = Date.parse("2026-12-09T12:00:00.000Z");
const HOUR = 3_600_000;
const SETTLED_SPEC = { outcome: 777, name: "Sunrise", sideSpecs: [{ name: "Yes" }, { name: "No" }] };
const classifyOutcome = (spec) => ({ parsedName: spec.name, parsedQuestionName: null });
const fill = (over) => ({ coin: "#7770", side: "B", px: "0.4", sz: "10", time: NOW - 5 * HOUR, oid: 1, ...over });
const noticeDeps = (hip4, extra = {}) => deps(hip4, { now: NOW, classifyOutcome, ...extra });

test("a settled winning bet gives one notice with a stable key and what it paid", async () => {
  const hip4 = fakeHip4({ fills: [fill({})], settledMap: { 777: { spec: SETTLED_SPEC, settleFraction: "1" } } });
  const a = await readPortfolio(WALLET, noticeDeps(hip4));
  const b = await readPortfolio(WALLET, noticeDeps(hip4));
  assert.equal(a.notices.length, 1);
  assert.equal(a.notices[0].key, "settled:777");
  assert.equal(a.notices[0].key, b.notices[0].key);
  assert.equal(a.notices[0].text.en, 'Your bet on "Sunrise" (Yes) won and paid about $10.00.');
  assert.ok(a.notices[0].text.ko && a.notices[0].text.zh);
  assert.ok(!/[0-9$%]/.test(a.notices[0].push.en));
});

test("a settled losing bet and a split payout read as lost and split", async () => {
  const lost = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [fill({})], settledMap: { 777: { spec: SETTLED_SPEC, settleFraction: "0" } } })));
  assert.equal(lost.notices[0].text.en, 'Your bet on "Sunrise" (Yes) lost, so it paid nothing.');
  const split = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [fill({})], settledMap: { 777: { spec: SETTLED_SPEC, settleFraction: "0.5" } } })));
  assert.match(split.notices[0].text.en, /split payout.*about \$5\.00/);
});

test("a bet sold before settlement or still held gives no settled notice", async () => {
  const settledMap = { 777: { spec: SETTLED_SPEC, settleFraction: "1" } };
  const sold = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [fill({}), fill({ side: "A", oid: 2 })], settledMap })));
  assert.deepEqual(sold.notices, []);
  const old = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [fill({ time: NOW - 40 * 24 * HOUR })], settledMap })));
  assert.deepEqual(old.notices, []);
});

test("order fills, partial fills, cancels and expiries never give a notice", async () => {
  const fills = [{ coin: "#291020", side: "B", px: "0.4", sz: "4", time: NOW - 3 * HOUR, oid: 55 }];
  const open = await readPortfolio(
    WALLET,
    noticeDeps(fakeHip4({ fills, orders: [{ coin: "#291020", side: "B", limitPx: "0.4", sz: "6", origSz: "10", oid: 55, timestamp: NOW - 5 * HOUR }] })),
  );
  assert.deepEqual(open.notices, []);
  const gone = await readPortfolio(WALLET, noticeDeps(fakeHip4({ markets: [], fills: [{ ...fills[0], time: NOW - 100 * 24 * HOUR }] })));
  assert.deepEqual(gone.notices, []);
});

const DUTY = "123e4567-e89b-12d3-a456-426614174000";

async function withEnv(env, fn) {
  const saved = {};
  for (const k of Object.keys(env)) saved[k] = process.env[k];
  for (const k of ["BEVO_SKILL_DATA_DIR", "BEVO_SESSION_ID", "BEVO_TURN_SESSION_KEY"]) delete process.env[k];
  Object.assign(process.env, env);
  try {
    return await fn();
  } finally {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  }
}

test("placedFrom reads a duty key first, then the chat key, never anything else", () => {
  assert.deepEqual(placedFrom({ BEVO_SESSION_ID: `agent:main:bevo:duty:${DUTY}`, BEVO_TURN_SESSION_KEY: "agent:main:bevo:thread-1" }), { dutyId: DUTY });
  assert.deepEqual(placedFrom({ BEVO_SESSION_ID: "agent:main:bevo:main", BEVO_TURN_SESSION_KEY: "agent:main:bevo:thread-1" }), { sessionKey: "agent:main:bevo:thread-1" });
  assert.equal(placedFrom({ BEVO_SESSION_ID: "agent:main:bevo:main" }), null);
  assert.equal(placedFrom({}), null);
});

test("remembering a source is a no-op without the data dir, and is read back until it lapses", () => {
  const env = { BEVO_SESSION_ID: `agent:main:bevo:duty:${DUTY}` };
  assert.equal(rememberPlacedFrom(WALLET, "#7770", null, { env, now: NOW }), false);
  const dir = mkdtempSync(join(tmpdir(), "placed-"));
  const full = { ...env, BEVO_SKILL_DATA_DIR: dir };
  assert.equal(rememberPlacedFrom(WALLET, "#7770", NOW + HOUR, { env: full, now: NOW }), true);
  const files = readdirSync(join(dir, "outcome-xyz", "placed-from"));
  assert.equal(files.length, 1);
  assert.match(files[0], /^[0-9a-f]{32}\.json$/);
  assert.deepEqual(placedFromOf(WALLET.toUpperCase().replace("0X", "0x"), "#7770", { env: full, now: NOW + 2 * HOUR }), { dutyId: DUTY });
  assert.equal(placedFromOf(WALLET, "#7771", { env: full, now: NOW }), null);
  assert.equal(placedFromOf(WALLET, "#7770", { env: full, now: NOW + 31 * 24 * HOUR + HOUR }), null);
  rememberPlacedFrom(WALLET, "#7771", null, { env: full, now: NOW + 40 * 24 * HOUR });
  assert.equal(readdirSync(join(dir, "outcome-xyz", "placed-from")).length, 1);
});

test("a settled notice carries placedFrom only when the bet's source was remembered", async () => {
  const dir = mkdtempSync(join(tmpdir(), "placed-"));
  const settledMap = { 777: { spec: SETTLED_SPEC, settleFraction: "1" } };
  const read = () => readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [fill({})], settledMap })));
  await withEnv({ BEVO_SKILL_DATA_DIR: dir, BEVO_SESSION_ID: `agent:main:bevo:duty:${DUTY}` }, async () => {
    const before = await read();
    assert.equal("placedFrom" in before.notices[0], false);
    rememberPlacedFrom(WALLET, "#7770", null, { now: NOW });
    const after = await read();
    assert.deepEqual(after.notices[0].placedFrom, { dutyId: DUTY });
  });
});

test("preview prefixes keys, widens the window, and invents nothing", async () => {
  const settledMap = { 777: { spec: SETTLED_SPEC, settleFraction: "1" } };
  const aged = fill({ time: NOW - 20 * 24 * HOUR });
  const normal = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [aged], settledMap })));
  assert.deepEqual(normal.notices, []);
  const preview = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [aged], settledMap }), { preview: true }));
  assert.deepEqual(preview.notices.map((n) => n.key), ["preview:settled:777"]);
  const none = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [{ coin: "#291020" }] }), { preview: true }));
  assert.deepEqual(none.notices, []);
});

test("awakeUntil follows the market expiry of a held bet and is null with nothing held", async () => {
  const expiry = NOW + 2 * HOUR;
  const markets = [{ ...MARKETS[0], expiry }];
  const held = await readPortfolio(WALLET, noticeDeps(fakeHip4({ positions: RAW_POSITIONS, markets })));
  assert.equal(held.awakeUntil, new Date(expiry + 6 * HOUR).toISOString());
  const empty = await readPortfolio(WALLET, noticeDeps(fakeHip4({ fills: [{ coin: "#291020" }] })));
  assert.equal(empty.awakeUntil, null);
});

const book = (bid, ask, sz = 1000) => ({ bids: bid === null ? [] : [{ px: bid, sz }], asks: ask === null ? [] : [{ px: ask, sz }] });

test("close rule boundaries: 10% of fair, or $1 for the whole position, and empty sides", () => {
  const within = closeQuote(100, book(0.45, 0.55));
  assert.equal(within.fairPrice, 0.5);
  assert.equal(within.fairSource, "mid");
  assert.equal(within.closePrice, 0.45);
  assert.equal(within.closable, true);
  assert.equal(within.limitPrice, 0.45);
  const far = closeQuote(100, book(0.4, 0.6));
  assert.equal(far.closable, false);
  assert.equal(far.reason, "price_too_far");
  const cheap = closeQuote(20, book(0.15, 0.25));
  assert.equal(cheap.fairPrice, 0.2);
  assert.equal(cheap.closable, true);
  assert.equal(cheap.limitPrice, 0.15);
  const tooCostly = closeQuote(20, book(0.14, 0.26));
  assert.equal(tooCostly.closable, false);
  assert.equal(tooCostly.reason, "price_too_far");
  for (const empty of [book(null, 0.5), book(0.5, null), book(null, null)]) {
    const q = closeQuote(10, empty);
    assert.equal(q.closable, false);
    assert.equal(q.reason, "no_counterparty");
    assert.equal(q.fairPrice, null);
    assert.equal(q.fairSource, null);
  }
  const thin = closeQuote(100, book(0.5, 0.52, 40));
  assert.equal(thin.closable, false);
  assert.equal(thin.reason, "no_counterparty");
});

test("closeOut carries the contract shape and precheck prints the same numbers", async () => {
  const venue = fakeVenueInfo({
    balances: [{ coin: "+291020", total: "25", hold: "0" }, { coin: "+291021", total: "30", hold: "0" }],
    orders: [{ coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" }],
    books: { "#291020": "0.49" },
  });
  const co = await toCloseOut(await (await import("../scripts/lib/closeout.mjs")).readOutcomeState(WALLET, { info: venue.info }), {
    info: venue.info,
    entries: new Map([["#291020", 0.45]]),
  });
  assert.deepEqual(Object.keys(co), ["freeUsd", "inTransitUsd", "positions", "orders", "held", "holdUntil", "moves", "steps"]);
  assert.equal(co.freeUsd, 0);
  assert.equal(co.inTransitUsd, 0);
  assert.equal(co.holdUntil, null);
  assert.deepEqual(co.positions[0], {
    key: "spot:#291020", title: "Bulgaria v Iceland (Yes)", valueUsd: 12.5, size: 25, fairPrice: 0.5, fairSource: "mid",
    closePrice: 0.49, entryPrice: 0.45, expiresAt: null, closable: true,
  });
  assert.equal(co.positions[1].fairPrice, null);
  assert.equal(co.positions[1].closable, false);
  assert.equal(co.positions[1].entryPrice, null);
  const pre = await precheckVenue({ address: WALLET }, { info: venue.info });
  assert.equal(pre.freeUsd, co.freeUsd);
  assert.equal(pre.inTransitUsd, co.inTransitUsd);
  assert.deepEqual(pre.positions, co.positions.map((p) => ({ key: p.key, title: p.title, valueUsd: p.valueUsd, closable: p.closable })));
  assert.deepEqual(pre.orders, co.orders);
  assert.deepEqual(pre.held, co.held);
  assert.deepEqual(pre.steps, co.steps);
  assert.deepEqual(pre.moves, []);
});

const EXPIRING_META = {
  outcomes: [
    { outcome: 29102, name: "Bulgaria v Iceland", description: "perp:BTC|expiry:20270101-0000", sideSpecs: [{ name: "Yes" }, { name: "No" }] },
    { outcome: 30001, name: "BTC up", description: "perp:BTC|expiry:20261201-0600", sideSpecs: [{ name: "Yes" }, { name: "No" }] },
  ],
};

function expiringInfo({ books = {}, orders = [] } = {}) {
  const venue = fakeVenueInfo({
    balances: [{ coin: "+291020", total: "25", hold: "0" }, { coin: "+291021", total: "30", hold: "0" }, { coin: "+300010", total: "40", hold: "0" }],
    mids: { "#291020": "0.5", "#291021": "0.5", "#300010": "0.5" },
    orders,
    books,
  });
  const info = async (body) => (body.type === "outcomeMeta" ? EXPIRING_META : body.type === "outcomeTemplates" ? [] : venue.info(body));
  return { ...venue, info };
}

const AFTER_EXPIRY = Date.parse("2026-12-15T00:00:00Z");

test("closeOut steps: skipped with nothing to do, moves empty and summing to inTransitUsd", async () => {
  const empty = await toCloseOut({ balances: [], orders: [] }, { info: async () => ({ levels: [[], []] }) });
  assert.deepEqual(empty.steps, [
    { key: "cancel_orders", label: "Cancel open orders", state: "skipped", count: 0 },
    { key: "close_positions", label: "Close positions", state: "skipped", count: 0 },
  ]);
  assert.deepEqual(empty.moves, []);
  assert.equal(empty.inTransitUsd, empty.moves.reduce((sum, m) => sum + (m.deliveredAt ? 0 : m.usd), 0));
  assert.equal(empty.holdUntil, null);
  assert.ok(!empty.steps.some((s) => s.key === "withdraw"));
});

test("closeOut steps: orders first, then positions pending; closable positions carry no reason", async () => {
  const venue = expiringInfo({ books: { "#291020": "0.49", "#291021": "0.49" }, orders: [{ coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" }] });
  const { readCloseOut } = await import("../scripts/lib/closeout.mjs");
  const co = await readCloseOut(WALLET, { info: venue.info, now: Date.parse("2026-11-01T00:00:00Z") });
  assert.deepEqual(co.steps.map((s) => [s.key, s.state, s.count]), [["cancel_orders", "current", 1], ["close_positions", "pending", 3]]);
  assert.equal(co.positions.find((p) => p.key === "spot:#300010").closable, false);
  assert.equal(co.steps[1].reason, "no_counterparty");
  assert.equal(co.holdUntil, "2026-12-01T06:00:00+00:00");
  assert.equal(co.steps[1].holdUntil, co.holdUntil);
  const sellable = expiringInfo({ books: { "#291020": "0.49", "#291021": "0.49", "#300010": "0.49" } });
  const all = await readCloseOut(WALLET, { info: sellable.info, now: Date.parse("2026-11-01T00:00:00Z") });
  assert.deepEqual(all.steps[1], { key: "close_positions", label: "Close positions", state: "current", count: 3 });
  assert.equal(all.holdUntil, null);
});

test("an expired bet awaiting its payout is not closable, steps say position_kept, holdUntil skips it", async () => {
  const venue = expiringInfo({ books: { "#291020": "0.49", "#300010": "0.49" } });
  const { readCloseOut } = await import("../scripts/lib/closeout.mjs");
  const co = await readCloseOut(WALLET, { info: venue.info, now: AFTER_EXPIRY });
  const byKey = Object.fromEntries(co.positions.map((p) => [p.key, p]));
  assert.equal(byKey["spot:#300010"].expiresAt, "2026-12-01T06:00:00+00:00");
  assert.equal(byKey["spot:#300010"].closable, false);
  assert.equal(byKey["spot:#291020"].closable, true);
  assert.equal(byKey["spot:#291021"].closable, false);
  assert.equal(co.holdUntil, "2027-01-01T00:00:00+00:00");
  assert.equal(co.steps[1].reason, "position_kept");
  assert.equal(co.steps[1].holdUntil, "2027-01-01T00:00:00+00:00");
  const onlyExpired = await toCloseOut(
    { balances: [{ coin: "#300010", total: 40, free: 40, mid: 0.5, title: "BTC up (Yes)", expiresAt: "2026-12-01T06:00:00+00:00" }], orders: [] },
    { info: venue.info, now: () => AFTER_EXPIRY },
  );
  assert.equal(onlyExpired.holdUntil, null);
  assert.deepEqual(onlyExpired.steps[1], { key: "close_positions", label: "Close positions", state: "current", count: 1, reason: "position_kept", holdUntil: null });
});

test("venue withdraw --all keeps an expired bet as position_kept and never sells it", async () => {
  const venue = expiringInfo({ books: { "#291020": "0.49", "#291021": "0.49", "#300010": "0.49" } });
  const signer = fakeVenueSigner();
  const ex = fakeExchange(venue);
  const out = await withdrawVenue({ walletId: VENUE_WALLET_ID, address: WALLET, mode: "all" }, { ...venueDeps(venue, signer, ex), now: () => AFTER_EXPIRY });
  assert.deepEqual(out.kept, [{ key: "spot:#300010", title: "BTC up (Yes)", valueUsd: 20, reason: "position_kept" }]);
  assert.deepEqual(ex.orders.map((w) => w.a).sort(), [1e8 + 291020, 1e8 + 291021]);
});

test("position lines: paid is cost × shares, payout and expires, and they add up to valueUsd", async () => {
  const expiry = Date.parse("2026-12-20T12:00:00Z");
  const positions = await getPositions(WALLET, deps(fakeHip4({ positions: RAW_POSITIONS, markets: [{ ...MARKETS[0], expiry }] })));
  assert.deepEqual(positions[0].lines, positionLines(11.25, 25, "2026-12-20T12:00:00.000Z"));
  assert.deepEqual(positions[1].lines, positionLines(null, 10, "2026-12-20T12:00:00.000Z"));
  const out = toPortfolio({ wallet: WALLET, positions, asOf: ASOF });
  const cash = 0;
  const sum = out.positions.reduce((s, p) => s + p.valueUsd, cash);
  assert.ok(Math.abs(out.valueUsd - sum) <= Math.max(0.05, out.valueUsd * 0.001));
  for (const p of out.positions) {
    assert.ok(p.lines.length <= 8);
    assert.equal(new Set(p.lines.map((l) => l.key)).size, p.lines.length);
    for (const l of p.lines) assert.match(l.key, /^[a-z][a-z0-9_]*$/);
  }
});

test("position lines still come when the markets read fails but names are present", async () => {
  const hip4 = fakeHip4({ positions: RAW_POSITIONS });
  hip4.events.fetchMarkets = async () => {
    throw new Error("down");
  };
  const positions = await getPositions(WALLET, deps(hip4));
  assert.equal(positions[0].lines[2].value, null);
  assert.equal(positions[0].lines[0].value, 11.25);
});

test("closeOut expiresAt comes from the market description, with an offset", async () => {
  const info = async (body) => {
    if (body.type === "spotClearinghouseState") return { balances: [{ coin: "+449630", total: "10", hold: "0" }] };
    if (body.type === "openOrders") return [];
    if (body.type === "allMids") return { "#449630": "0.5" };
    if (body.type === "outcomeMeta") return { outcomes: [{ outcome: 44963, name: "BTC up", description: "perp:BTC|expiry:20261201-0600", sideSpecs: [{ name: "Yes" }, { name: "No" }] }] };
    if (body.type === "outcomeTemplates") return [];
    return { levels: [[{ px: "0.49", sz: "1000" }], [{ px: "0.51", sz: "1000" }]] };
  };
  const { readCloseOut } = await import("../scripts/lib/closeout.mjs");
  const co = await readCloseOut(WALLET, { info });
  assert.equal(co.positions[0].expiresAt, "2026-12-01T06:00:00+00:00");
});

test("readPortfolio puts closeOut beside data on done, from the hip4 cost basis", async () => {
  const hip4 = fakeHip4({ positions: [RAW_POSITIONS[0]] });
  let seen = null;
  const out = await readPortfolio(WALLET, deps(hip4, { readCloseOut: async (state, o) => ((seen = o), { freeUsd: 0, inTransitUsd: 0, positions: [], orders: [], held: [], holdUntil: null }) }));
  assert.equal(out.status, "done");
  assert.equal(out.closeOut.freeUsd, 0);
  assert.equal(seen.entries.get("#291020"), 0.45);
});

test("knownAccount: true when the vault holds the wallet's trading key, false otherwise", async () => {
  const { knownAccountFor } = await import("../scripts/lib/portfolio.mjs");
  const mod = (status) => ({ venueCredentialName: (l, w) => `${l}.${w}`, getSecret: async () => ({ status }) });
  assert.equal(await knownAccountFor(WALLET, { signerMod: mod("ok") }), true);
  assert.equal(await knownAccountFor(WALLET, { signerMod: mod("not_found") }), false);
  assert.equal(await knownAccountFor(WALLET, { signerMod: { getSecret: async () => ({ status: "ok" }) } }), false);
  assert.equal(await knownAccountFor(WALLET, { signerMod: { venueCredentialName: () => null, getSecret: async () => ({ status: "ok" }) } }), false);
});

function countingHip4(inner) {
  const calls = [];
  const wrap = (group, name) => async (...a) => {
    calls.push(`${group}.${name}`);
    return inner[group][name](...a);
  };
  return {
    calls,
    hip4: {
      account: { fetchPositions: wrap("account", "fetchPositions"), fetchOpenOrders: wrap("account", "fetchOpenOrders") },
      events: { fetchMarkets: wrap("events", "fetchMarkets") },
      client: {
        fetchUserFillsByTime: wrap("client", "fetchUserFillsByTime"),
        fetchSettledOutcome: wrap("client", "fetchSettledOutcome"),
        fetchOutcomeTemplates: wrap("client", "fetchOutcomeTemplates"),
      },
      destroy() {},
    },
  };
}

test("portfolio makes one set of Hyperliquid reads per wallet and only l2Book per position", async () => {
  for (const positions of [[], RAW_POSITIONS]) {
    const counted = countingHip4(fakeHip4({ positions, fills: [{ coin: "#291020", side: "B", px: "0.4", sz: "4", time: NOW - 3 * HOUR, oid: 55 }], orders: [{ coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" }] }));
    const infoCalls = [];
    const info = async (body) => {
      infoCalls.push(body.type);
      return { levels: [[{ px: "0.49", sz: "1000" }], [{ px: "0.51", sz: "1000" }]] };
    };
    const out = await readPortfolio(WALLET, deps(counted.hip4, { info, readCloseOut: undefined }));
    assert.equal(out.status, "done");
    assert.deepEqual(infoCalls, positions.map(() => "l2Book"));
    for (const name of ["account.fetchPositions", "account.fetchOpenOrders", "events.fetchMarkets"]) {
      assert.equal(counted.calls.filter((c) => c === name).length, 1, name);
    }
    assert.equal(out.closeOut.positions.length, positions.length);
    assert.equal(out.closeOut.orders.length, 1);
    if (positions.length) {
      assert.equal(out.closeOut.positions[0].title, "Bulgaria v Iceland (Yes)");
      assert.equal(out.closeOut.positions[0].entryPrice, 0.45);
      assert.equal(out.closeOut.positions[0].fairPrice, 0.5);
    }
  }
});

test("precheck makes one set of Hyperliquid reads, plus l2Book per position", async () => {
  for (const balances of [[], [{ coin: "+291020", total: "25", hold: "0" }, { coin: "+291021", total: "30", hold: "0" }]]) {
    const venue = fakeVenueInfo({ balances, books: { "#291020": "0.49", "#291021": "0.49" } });
    await precheckVenue({ address: WALLET }, { info: venue.info });
    assert.deepEqual(venue.calls.filter((c) => c !== "l2Book").sort(), ["allMids", "openOrders", "outcomeMeta", "outcomeTemplates", "spotClearinghouseState"]);
    assert.equal(venue.calls.filter((c) => c === "l2Book").length, balances.length);
  }
});

test("every error envelope portfolio.mjs prints has a string hint", async () => {
  const { execFileSync } = await import("node:child_process");
  const script = new URL("../scripts/portfolio.mjs", import.meta.url).pathname;
  for (const args of [[], ["--address", "nope"], ["bogus", "--address", WALLET], ["--address", WALLET, "--nope", "x"]]) {
    const out = JSON.parse(execFileSync("node", [script, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }));
    assert.equal(out.ok, false, args.join(" "));
    assert.equal(typeof out.error.hint, "string", args.join(" "));
    assert.ok(out.error.hint.length > 0);
  }
  for (const err of [new Error("boom"), new SkillError("X", "y"), { status: 429 }, { status: 503 }]) {
    const e = mapVenueError(err);
    assert.equal(typeof e.hint, "string", String(err?.message ?? err?.status));
  }
});

test("portfolioEnvelope: closeOut sits next to data, and knownAccount only rides an error envelope", async () => {
  const { portfolioEnvelope } = await import("../scripts/lib/portfolio.mjs");
  const info = async () => ({ levels: [[{ px: "0.49", sz: "1000" }], [{ px: "0.51", sz: "1000" }]] });
  const done = await portfolioEnvelope(["--address", WALLET], deps(fakeHip4({ positions: [RAW_POSITIONS[0]] }), { info, readCloseOut: undefined }));
  assert.equal(done.status, "done");
  assert.ok(done.closeOut && !("closeOut" in done.data));
  assert.equal(done.closeOut.positions[0].key, "spot:#291020");
  assert.ok(!("knownAccount" in done));
  const signerMod = { venueCredentialName: (l, w) => `${l}.${w}`, getSecret: async () => ({ status: "ok", value: "SECRET" }) };
  const rate = Object.assign(new Error("429 rate limit"), { status: 429 });
  const err = await portfolioEnvelope(["--address", WALLET], deps(fakeHip4({ fail: rate }), { signerMod }));
  assert.equal(err.ok, false);
  assert.equal(err.knownAccount, true);
  assert.ok(!JSON.stringify(err).includes("SECRET"));
  const unknown = await portfolioEnvelope(["--address", WALLET], deps(fakeHip4({ fail: rate }), { signerMod: { ...signerMod, getSecret: async () => ({ status: "not_found" }) } }));
  assert.ok(!("knownAccount" in unknown));
  const sub = await portfolioEnvelope(["balances", "--address", WALLET], deps(fakeHip4({}), { signerMod, readBalances: async () => { throw rate; } }));
  assert.equal(sub.ok, false);
  assert.ok(!("knownAccount" in sub));
});

test("portfolio closeOut and venue precheck agree for the same account", async () => {
  const { portfolioEnvelope } = await import("../scripts/lib/portfolio.mjs");
  const { closeOutToPrecheck } = await import("../scripts/lib/closeout.mjs");
  const orders = [{ coin: "#291021", oid: 77, side: "B", limitPx: "0.4", sz: "10" }];
  const books = { "#291020": "0.49" };
  const venue = fakeVenueInfo({
    balances: [{ coin: "+291020", total: "25", hold: "0" }, { coin: "+291021", total: "10", hold: "0" }],
    orders,
    mids: { "#291020": "0.5", "#291021": "0.25" },
    books,
  });
  const pre = await precheckVenue({ address: WALLET }, { info: venue.info });
  const bookInfo = fakeVenueInfo({ books }).info;
  const out = await portfolioEnvelope(["--address", WALLET], deps(fakeHip4({ positions: RAW_POSITIONS, orders }), { info: bookInfo, readCloseOut: undefined }));
  assert.equal(out.status, "done");
  assert.deepEqual(closeOutToPrecheck(out.closeOut), pre);
  assert.equal(pre.positions.length, 2);
  assert.deepEqual(pre.positions.map((p) => p.closable), [true, false]);
});

test("a link install reaches every script from SKILL.md through named files", async () => {
  const { readdirSync, existsSync, statSync } = await import("node:fs");
  const root = new URL("..", import.meta.url).pathname;
  const named = /(references\/[\w./-]+\.md|scripts\/[\w./-]+\.(?:md|mjs))/g;
  const seen = new Set();
  const queue = ["SKILL.md"];
  while (queue.length) {
    const path = queue.pop();
    if (seen.has(path) || !existsSync(join(root, path))) continue;
    seen.add(path);
    if (path.endsWith(".md")) queue.push(...readFileSync(join(root, path), "utf8").match(named) ?? []);
  }
  const all = [];
  for (const dir of ["scripts", "scripts/lib"]) {
    for (const name of readdirSync(join(root, dir))) {
      if (name.endsWith(".mjs") && statSync(join(root, dir, name)).isFile()) all.push(`${dir}/${name}`);
    }
  }
  const unreachable = all.filter((p) => !seen.has(p));
  assert.deepEqual(unreachable, []);
  assert.ok(seen.has("scripts/lib/closeout.mjs") && seen.has("scripts/lib/notices.mjs") && seen.has("scripts/lib/portfolio.mjs"));
});
