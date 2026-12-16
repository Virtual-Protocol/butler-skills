import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { privateKeyToAccount } from "viem/accounts";
import * as pm from "../scripts/lib/pm.mjs";
import { placeMarketOrder, sharesToSell } from "../scripts/lib/order.mjs";
import { SESSION_KEY, TOKEN, fakeNet, jsonResponse } from "./helpers/fake.mjs";

process.env.HOME = mkdtempSync(join(tmpdir(), "pm-order-"));

const WALLET = "0x9E7B5b7BF979467F931cdBDbd0B3b29c5591464C";
const session = privateKeyToAccount(SESSION_KEY);
const CREDS = { apiKey: "00000000-1111-2222-3333-444444444444", secret: Buffer.from("x".repeat(32)).toString("base64"), passphrase: "pp", address: session.address };
const BOOK = {
  market: `0x${"cd".repeat(32)}`,
  asset_id: TOKEN,
  timestamp: "1765000000000",
  bids: [{ price: "0.38", size: "50" }, { price: "0.40", size: "100" }],
  asks: [{ price: "0.55", size: "100" }, { price: "0.50", size: "10" }],
  min_order_size: "5",
  tick_size: "0.01",
  neg_risk: false,
  last_trade_price: "0.5",
  hash: "ab".repeat(20),
};

async function sdkOrder({ side, amount, now, randomByte, withCreds = true }) {
  const { createSecureClient, OrderSide, OrderType, production } = await import("@polymarket/client");
  const { privateKey } = await import("@polymarket/client/viem");
  const seen = [];
  const fetch = async (input, init) => {
    const req = new Request(input, init);
    const url = new URL(req.url);
    const body = req.method === "GET" ? null : await req.text();
    seen.push({ method: req.method, path: url.pathname, headers: Object.fromEntries(req.headers), body });
    if (url.pathname === "/auth/api-keys") return jsonResponse({ apiKeys: [CREDS.apiKey] });
    if (url.pathname === "/auth/api-key") return jsonResponse({ apiKey: CREDS.apiKey, secret: CREDS.secret, passphrase: CREDS.passphrase });
    if (url.pathname === "/deployed") return jsonResponse({ deployed: true });
    if (url.pathname === "/book") return jsonResponse(BOOK);
    if (url.pathname === "/order") return jsonResponse({ errorMsg: "", orderID: "0xabc", status: "matched", success: true, makingAmount: "1", takingAmount: "2", tradeIDs: [], transactionsHashes: [] });
    return jsonResponse({ error: "unhandled" }, 404);
  };
  const realNow = Date.now;
  const realRandom = globalThis.crypto.getRandomValues;
  Date.now = () => now;
  globalThis.crypto.getRandomValues = (a) => a.fill(randomByte);
  try {
    const client = await createSecureClient({
      signer: privateKey(SESSION_KEY),
      wallet: WALLET,
      ...(withCreds ? { credentials: { key: CREDS.apiKey, secret: CREDS.secret, passphrase: CREDS.passphrase } } : {}),
      fetch,
      environment: production,
    });
    if (side) {
      const req = side === "BUY" ? { side: OrderSide.BUY, amount } : { side: OrderSide.SELL, shares: amount };
      await client.placeMarketOrder({ tokenId: TOKEN, orderType: OrderType.FAK, ...req });
    }
  } finally {
    Date.now = realNow;
    globalThis.crypto.getRandomValues = realRandom;
  }
  return seen;
}

for (const [side, amount] of [["BUY", 2], ["BUY", 7.5], ["SELL", 12.34]]) {
  test(`${side} ${amount}: signed order body and L2 headers equal @polymarket/client byte for byte`, async () => {
    const now = 1765000000123;
    const seen = await sdkOrder({ side, amount, now, randomByte: 7 });
    const post = seen.find((s) => s.path === "/order");
    const salt = (BigInt(`0x${"07".repeat(8)}`) & pm.MAX_SALT).toString();
    const { price } = pm.marketPrice({ book: BOOK, side, amount });
    const amt = pm.marketOrderAmounts({ side, amount, price, tick: "0.01" });
    const domain = pm.orderDomain(TOKEN, false);
    const order = pm.buildOrder({ wallet: WALLET, tokenId: TOKEN, side, makerAmount: amt.makerAmount, takerAmount: amt.takerAmount, salt, timestamp: now });
    const sig = await session.signTypedData(pm.orderTypedData(order, domain));
    const body = JSON.stringify(pm.orderBody(order, pm.wrapOrderSignature(sig, order, domain, session.address), CREDS.apiKey, "FAK"));
    assert.equal(body, post.body);
    const h = pm.l2Headers({ creds: CREDS, address: session.address, method: "POST", path: "/order", body, timestamp: Math.floor(now / 1000) });
    for (const [k, v] of Object.entries(h)) assert.equal(post.headers[k.toLowerCase()], v, k);
  });
}

test("trading login (L1 ClobAuth) headers equal the SDK's", async () => {
  const now = 1765000000999;
  const seen = await sdkOrder({ side: null, now, randomByte: 1, withCreds: false });
  const l1 = seen.find((s) => s.path === "/auth/api-key");
  const timestamp = Math.floor(now / 1000);
  const signature = await session.signTypedData(pm.clobAuthTypedData({ address: session.address, timestamp }));
  const h = pm.l1Headers({ address: session.address, signature, timestamp });
  for (const [k, v] of Object.entries(h)) assert.equal(l1.headers[k.toLowerCase()], v, k);
});

test("market price walks the book and caps slippage at 10% past the best price", () => {
  assert.equal(pm.marketPrice({ book: BOOK, side: "BUY", amount: 2 }).price, 0.5);
  assert.equal(pm.marketPrice({ book: BOOK, side: "BUY", amount: 30 }).price, 0.55);
  const thin = { ...BOOK, asks: [{ price: "0.90", size: "100" }, { price: "0.50", size: "1" }] };
  assert.equal(pm.marketPrice({ book: thin, side: "BUY", amount: 30 }).price, 0.55);
  assert.equal(pm.marketPrice({ book: BOOK, side: "SELL", amount: 120 }).price, 0.38);
  assert.throws(() => pm.marketPrice({ book: BOOK, side: "BUY", amount: 2, limit: 0.45 }), /best ask/);
  assert.equal(pm.marketPrice({ book: BOOK, side: "BUY", amount: 30, limit: 0.52 }).price, 0.52);
  assert.throws(() => pm.marketPrice({ book: { ...BOOK, asks: [] }, side: "BUY", amount: 1 }), (e) => e.code === "NOT_FILLED");
});

test("a market's start is gameStartTime or eventStartTime, never endDate", () => {
  const base = { slug: "x", outcomes: '["A","B"]', clobTokenIds: '["1","2"]', outcomePrices: '["0.7","0.3"]' };
  const cs2 = pm.readGammaMarket({ ...base, gameStartTime: "2026-12-15 21:45:00+00", endDate: "2026-12-16T03:45:00Z" });
  assert.equal(cs2.startsAt, "2026-12-15T21:45:00Z");
  assert.equal(cs2.endsAt, "2026-12-16T03:45:00Z");
  assert.equal(pm.readGammaMarket({ ...base, eventStartTime: "2026-12-15T21:45:00Z" }).startsAt, "2026-12-15T21:45:00Z");
  assert.equal(pm.readGammaMarket({ ...base, endDate: "2026-12-15T18:00:00Z" }).startsAt, null);
  const at = Date.parse("2026-12-15T22:31:00Z");
  assert.deepEqual(pm.startFacts("2026-12-15T21:45:00Z", at), { started: true, minutesToStart: -46 });
  assert.deepEqual(pm.startFacts("2026-12-16T02:00:00Z", Date.parse("2026-12-16T01:55:00Z")), { started: false, minutesToStart: 5 });
  assert.deepEqual(pm.startFacts(null, at), { started: null, minutesToStart: null });
});

test("shares to sell: --all, --percent and --shares never exceed what is held", () => {
  assert.equal(sharesToSell({ heldMicro: 12_345_678n, shares: null, percent: null, all: true }), 12.34);
  assert.equal(sharesToSell({ heldMicro: 10_000_000n, shares: null, percent: 50, all: false }), 5);
  assert.equal(sharesToSell({ heldMicro: 3_000_000n, shares: 5, percent: null, all: false }), 3);
});

function orderRoute({ post }) {
  return async (call) => {
    if (call.path === "/book") return jsonResponse(BOOK);
    if (call.path === "/order") return post(call);
    if (call.path.startsWith("/data/order/")) return jsonResponse(null);
    if (call.path === "/data/trades") return jsonResponse({ data: [] });
    return jsonResponse({ error: "no route" }, 404);
  };
}

const agent = { address: session.address, signTypedData: (td) => session.signTypedData(td) };

test("one key places one order: a re-run replays the result and sends nothing", async () => {
  let posts = 0;
  const net = fakeNet(
    orderRoute({ post: () => (posts++, jsonResponse({ errorMsg: "", orderID: "0x1", status: "matched", success: true, makingAmount: "2", takingAmount: "4", tradeIDs: [], transactionsHashes: [] })) }),
  );
  const request = { side: "BUY", tokenId: TOKEN, usd: 2, limit: null };
  const a = await placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-once" });
  const b = await placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-once" });
  assert.equal(posts, 1);
  assert.equal(a.filledShares, 4);
  assert.equal(a.costUsd, 2);
  assert.equal(b.replayed, true);
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request: { ...request, usd: 3 }, amount: 3, key: "t-once" }), (e) => e.code === "KEY_REUSED");
});

test("after a proxy answer that may have landed, the order is only looked up, never re-sent", async () => {
  let posts = 0;
  const net = fakeNet(
    orderRoute({
      post: () => {
        posts++;
        return Object.assign(new Error("lost"), { name: "ProxyError", code: "proxy_upstream_timeout", sent: "unknown" });
      },
    }),
  );
  const request = { side: "BUY", tokenId: TOKEN, usd: 2, limit: null };
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-unknown" }), (e) => e.code === "ORDER_UNKNOWN");
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-unknown" }), (e) => e.code === "ORDER_UNKNOWN");
  assert.equal(posts, 1);
  assert.ok(net.calls.some((c) => c.path === "/data/trades"));
});

test("a looked-up order that ended with nothing filled is NOT_FILLED on every re-run, never done", async () => {
  let posts = 0;
  const base = orderRoute({
    post: () => {
      posts++;
      return jsonResponse({ errorMsg: "", orderID: "0x9", status: "delayed", success: true, makingAmount: "", takingAmount: "" });
    },
  });
  const net = fakeNet(async (call) => {
    if (call.path.startsWith("/data/order/")) return jsonResponse({ id: "0x9", status: "INVALID", size_matched: "0", price: "0.83" });
    return base(call);
  });
  const request = { side: "BUY", tokenId: TOKEN, usd: 2, limit: null };
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-invalid" }), (e) => e.code === "ORDER_UNKNOWN");
  await assert.rejects(
    placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-invalid" }),
    (e) => e.code === "NOT_FILLED" && e.data.orderStatus === "invalid" && e.data.filledShares === 0 && e.data.traded === false,
  );
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-invalid" }), (e) => e.code === "NOT_FILLED");
  assert.equal(posts, 1);
});

test("a looked-up order still live with nothing filled stays ORDER_UNKNOWN", async () => {
  const base = orderRoute({ post: () => jsonResponse({ errorMsg: "", orderID: "0xa", status: "delayed", success: true, makingAmount: "", takingAmount: "" }) });
  const net = fakeNet(async (call) => {
    if (call.path.startsWith("/data/order/")) return jsonResponse({ id: "0xa", status: "LIVE", size_matched: "0", price: "0.5" });
    return base(call);
  });
  const request = { side: "BUY", tokenId: TOKEN, usd: 2, limit: null };
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-live" }), (e) => e.code === "ORDER_UNKNOWN");
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-live" }), (e) => e.code === "ORDER_UNKNOWN");
});

test("a proxy refusal that sent nothing lets the same signed order go once more", async () => {
  let posts = 0;
  const net = fakeNet(
    orderRoute({
      post: () => {
        posts++;
        if (posts === 1) return Object.assign(new Error("off"), { name: "ProxyError", code: "proxy_exit_unavailable", sent: false });
        return jsonResponse({ errorMsg: "", orderID: "0x2", status: "matched", success: true, makingAmount: "2", takingAmount: "4", tradeIDs: [], transactionsHashes: [] });
      },
    }),
  );
  const request = { side: "BUY", tokenId: TOKEN, usd: 2, limit: null };
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-notsent" }), (e) => e.code === "VENUE_DOWN");
  const bodies = net.calls.filter((c) => c.path === "/order").map((c) => c.body);
  const ok = await placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 2, key: "t-notsent" });
  const after = net.calls.filter((c) => c.path === "/order").map((c) => c.body);
  assert.equal(ok.filledShares, 4);
  assert.equal(after[1], bodies[0]);
});

test("a FAK that matches nothing is NOT_FILLED", async () => {
  const net = fakeNet(orderRoute({ post: () => jsonResponse({ errorMsg: "no orders found to match with FAK order", orderID: "", status: "unmatched", success: false, makingAmount: "", takingAmount: "" }) }));
  await assert.rejects(
    placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request: { side: "BUY", tokenId: TOKEN, usd: 2, limit: null }, amount: 2, key: "t-fak" }),
    (e) => e.code === "NOT_FILLED",
  );
});

test("a FAK no-match sent back as HTTP 400 is NOT_FILLED, not a refusal", async () => {
  const net = fakeNet(orderRoute({ post: () => jsonResponse({ error: "no orders found to match with FAK order. FAK orders are partially filled or killed if no match is found." }, 400) }));
  await assert.rejects(
    placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request: { side: "BUY", tokenId: TOKEN, usd: 2, limit: null }, amount: 2, key: "t-fak400" }),
    (e) => e.code === "NOT_FILLED" && e.data?.traded === false,
  );
});

test("every CLOB write leaves through the proxy; reads of the book go direct", async () => {
  const net = fakeNet(orderRoute({ post: () => jsonResponse({ errorMsg: "", orderID: "0x3", status: "matched", success: true, makingAmount: "2", takingAmount: "4" }) }));
  await placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request: { side: "BUY", tokenId: TOKEN, usd: 2, limit: null }, amount: 2, key: "t-route" });
  for (const c of net.calls) {
    if (c.path === "/order" || c.path.startsWith("/data/")) assert.equal(c.kind, "proxy", c.path);
    if (c.path === "/book") assert.equal(c.kind, "direct");
  }
});

test("a CLOB region rejection is GEOBLOCKED and the same key never sends again", async () => {
  let posts = 0;
  const net = fakeNet(orderRoute({ post: () => (posts++, jsonResponse({ error: "Trading restricted in your region, please refer to available regions" }, 403)) }));
  const request = { side: "SELL", tokenId: TOKEN, shares: null, percent: null, all: true, limit: null };
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 10, key: "t-region" }), (e) => e.code === "GEOBLOCKED" && e.data.sent === true);
  await assert.rejects(placeMarketOrder({ net, agent, creds: CREDS, wallet: WALLET, request, amount: 10, key: "t-region" }), (e) => e.code === "GEOBLOCKED");
  assert.equal(posts, 1);
  assert.equal(pm.isRegionRejection(403, "Trading restricted in your region"), true);
  assert.equal(pm.isRegionRejection(200, "not enough balance / allowance"), false);
  assert.equal(pm.isRegionRejection(503, "region"), false);
});

test("netFrom uses the signer's venueFetch and passes needProxy, with no skill name", async () => {
  const { netFrom, venue } = await import("../scripts/lib/pm.mjs");
  const seen = [];
  const signerMod = {
    proxyFetch: async () => assert.fail("venueFetch must be used when the signer has it"),
    venueFetch: async (url, init) => (seen.push({ url, needProxy: init.needProxy, skill: init.skill }), jsonResponse({ ok: true })),
  };
  const net = netFrom(signerMod);
  await venue(net, "https://clob.polymarket.com/order", { needProxy: true, method: "POST", body: "{}" });
  await venue(net, "https://gamma-api.polymarket.com/markets");
  assert.deepEqual(seen, [
    { url: "https://clob.polymarket.com/order", needProxy: true, skill: undefined },
    { url: "https://gamma-api.polymarket.com/markets", needProxy: undefined, skill: undefined },
  ]);
});

test("test overrides route needProxy calls to proxyFetch and the rest to fetch", async () => {
  const { netFrom, venue } = await import("../scripts/lib/pm.mjs");
  const kinds = [];
  const net = netFrom({
    proxyFetch: async (_url, init) => (kinds.push(["proxy", init.needProxy]), jsonResponse({})),
  }, { fetch: async () => (kinds.push(["direct"]), jsonResponse({})) });
  await venue(net, "https://clob.polymarket.com/order", { needProxy: true, method: "POST", body: "{}" });
  await venue(net, "https://clob.polymarket.com/book");
  assert.deepEqual(kinds, [["proxy", undefined], ["direct"]]);
});

test("needProxy with no proxy on the Butler is PROXY_OFF and sends nothing", async () => {
  const { netFrom, venue } = await import("../scripts/lib/pm.mjs");
  let sent = 0;
  const net = netFrom(null, { fetch: async () => (sent++, jsonResponse({})) });
  await assert.rejects(venue(net, "https://clob.polymarket.com/order", { needProxy: true }), (e) => e.code === "PROXY_OFF");
  assert.equal(sent, 0);
});

test("a signer without venueFetch is SIGNER_OUTDATED, never a proxy call without needProxy support", async () => {
  const { loadSigner } = await import("../scripts/lib/common.mjs");
  const { mkdtempSync, writeFileSync } = await import("node:fs");
  const dir = mkdtempSync(join(tmpdir(), "pm-old-signer-"));
  const path = join(dir, "old-signer.mjs");
  writeFileSync(
    path,
    [
      "export const AGENT_KEY_STORE = 'vault';",
      "export const SESSION_WALLET_DEFAULT = true;",
      "export async function mainSigner() {}",
      "export async function agentKey() {}",
      "export async function proxyFetch() {}",
    ].join("\n"),
  );
  const saved = process.env.BEVO_SIGNER;
  process.env.BEVO_SIGNER = path;
  try {
    await assert.rejects(loadSigner(), (e) => e.code === "SIGNER_OUTDATED" && /venueFetch/.test(e.message));
  } finally {
    if (saved === undefined) delete process.env.BEVO_SIGNER;
    else process.env.BEVO_SIGNER = saved;
  }
});
