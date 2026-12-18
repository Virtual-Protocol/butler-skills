import { test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parseVenueArgs, precheck, withdraw } from "../scripts/lib/venue.mjs";
import { awakeUntilOf, noticesOf, readPortfolio, readRedeems, toPortfolio } from "../scripts/lib/portfolio.mjs";
import { privateKeyToAccount } from "viem/accounts";
import { OWNER, OWNER_KEY, TOKEN, fakeNet, jsonResponse, rpcResult, word } from "./helpers/fake.mjs";
import * as pm from "../scripts/lib/pm.mjs";

process.env.HOME = mkdtempSync(join(tmpdir(), "pm-venue-"));

const POSITIONS = {
  data: [
    { token_id: TOKEN, condition_id: `0x${"cd".repeat(32)}`, slug: "btc-up", title: "BTC up today?", outcome: "Yes", current_size: "10", avg_price: "0.4", current_price: "0.5", current_value: "5", redeemable: false },
    { token_id: "123", condition_id: `0x${"ef".repeat(32)}`, slug: "old", title: "Old market", outcome: "No", current_size: "3", avg_price: "0.6", current_price: "0", current_value: "0", redeemable: true },
  ],
};

function venueNet({ cash = 7_250_000, code = "0x6001", positions = POSITIONS } = {}) {
  return fakeNet(async (call) => {
    if (call.host.includes("rpc")) return rpcResult(call, (c) => (c.method === "eth_getCode" ? code : word(cash)));
    if (call.path === "/v2/positions") return jsonResponse(positions);
    return jsonResponse({ error: "no route" }, 404);
  });
}

function parsePrecheckShape(out) {
  assert.equal(out.venue, "polymarket");
  assert.equal(out.readable, true);
  assert.equal(typeof out.freeUsd, "number");
  assert.equal(typeof out.inTransitUsd, "number");
  for (const p of out.positions) {
    assert.equal(typeof p.key, "string");
    assert.equal(typeof p.title, "string");
    assert.equal(typeof p.closable, "boolean");
  }
  assert.deepEqual(out.orders, []);
}

test("precheck: cash, open positions; a lost $0 position is information only", async () => {
  const out = await precheck({ address: OWNER, net: venueNet() });
  parsePrecheckShape(out);
  assert.equal(out.freeUsd, 7.25);
  assert.equal(out.positions.length, 1);
  assert.equal(out.positions[0].key, TOKEN);
  assert.equal(out.held.length, 1);
});

test("precheck: an undeployed wallet with no cash is empty; a Solana wallet is empty", async () => {
  const out = await precheck({ address: OWNER, net: venueNet({ cash: 0, code: "0x", positions: { data: [] } }) });
  assert.deepEqual([out.freeUsd, out.positions.length], [0, 0]);
  const sol = await precheck({ address: "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU", net: venueNet() });
  assert.equal(sol.readable, true);
});

test("precheck: a failed read is unreadable, never a guess", async () => {
  const net = fakeNet(async () => jsonResponse({}, 500));
  const out = await precheck({ address: OWNER, net });
  assert.equal(out.readable, false);
});

const noKeySigner = {
  venueCredentialName: (l, w) => `${l}.${w.toLowerCase()}`,
  getSecret: async () => ({ status: "not_found" }),
  agentKey: async () => null,
};

test("withdraw --cash keeps positions and refuses the cash without a sign-in; --all never trades without a key", async () => {
  const cash = await withdraw({ address: OWNER, everything: false, net: venueNet(), signerMod: noKeySigner });
  assert.equal(cash.venue, "polymarket");
  assert.equal(cash.mode, "cash");
  assert.equal(cash.kept.find((k) => k.key === TOKEN).reason, "position_kept");
  assert.equal(cash.kept.find((k) => k.key === "cash").reason, "refused");
  const all = await withdraw({ address: OWNER, everything: true, net: venueNet(), signerMod: noKeySigner });
  assert.equal(all.mode, "all");
  assert.equal(all.kept.find((k) => k.key === TOKEN).reason, "close_failed");
  assert.deepEqual(all.moved, []);
});

test("withdraw runs only for the pinned wallet", () => {
  delete process.env.BEVO_SIGNER_ADDRESS;
  assert.throws(() => parseVenueArgs(["withdraw", "--address", OWNER, "--all"]));
  process.env.BEVO_SIGNER_ADDRESS = OWNER;
  assert.equal(parseVenueArgs(["withdraw", "--walletid", "w1", "--address", OWNER, "--all"]).everything, true);
  assert.throws(() => parseVenueArgs(["withdraw", "--address", OWNER]));
  assert.equal(parseVenueArgs(["precheck", "--address", OWNER, "--json"]).cmd, "precheck");
});

test("portfolio/v1: cash is available, value is positions plus cash, lost rows left out", async () => {
  const p = toPortfolio({
    wallet: OWNER,
    asOf: "2026-12-08T00:00:00.000Z",
    cashUsd: 2,
    positions: [
      { tokenId: TOKEN, slug: "btc-up", title: "BTC up today?", outcome: "Yes", shares: 10, avgPrice: 0.4, price: 0.5, valueUsd: 5, redeemable: false },
      { tokenId: "9", slug: "x", title: "X", outcome: "No", shares: 1, avgPrice: 0.5, price: 0, valueUsd: 0, redeemable: true },
    ],
  });
  assert.deepEqual(Object.keys(p).sort(), ["asOf", "availableUsd", "currency", "orders", "positions", "valueUsd", "wallet"]);
  assert.equal(p.valueUsd, 7);
  assert.equal(p.availableUsd, 2);
  assert.equal(p.positions.length, 1);
  assert.equal(p.positions[0].pnlUsd, 1);
  assert.equal(p.positions[0].unit, "shares");
  const allowed = ["id", "market", "outcome", "side", "size", "unit", "entryPrice", "markPrice", "valueUsd", "pnlUsd", "details", "imageUrl", "endsOn"];
  for (const k of Object.keys(p.positions[0])) assert.ok(allowed.includes(k), k);
});

test("portfolio/v1: a bet keeps its picture, end day and Polymarket's P&L; a foreign picture or bad day is null", async () => {
  const image = "https://polymarket-upload.s3.us-east-2.amazonaws.com/btc.png";
  const row = POSITIONS.data[0];
  const r = await readPortfolio(
    OWNER,
    venueNet({
      positions: {
        data: [
          { ...row, icon: image, end_date: "2026-12-31", unrealized_pnl: "0.75" },
          { ...row, token_id: "77", current_value: "4", icon: "https://evil.example/x.png", end_date: "2026-13-45" },
        ],
      },
    }),
  );
  const [good, bad] = r.data.positions;
  assert.deepEqual([good.imageUrl, good.endsOn, good.pnlUsd], [image, "2026-12-31", 0.75]);
  assert.deepEqual([bad.imageUrl, bad.endsOn, bad.pnlUsd], [null, null, 1]);
});

test("portfolio: a wallet that never used Polymarket is not_used", async () => {
  const r = await readPortfolio(OWNER, venueNet({ cash: 0, code: "0x", positions: { data: [] } }));
  assert.equal(r.status, "not_used");
  const d = await readPortfolio(OWNER, venueNet());
  assert.equal(d.status, "done");
  assert.equal(d.data.wallet, OWNER);
});

test("Data API calls never carry the user agent node", async () => {
  const net = venueNet();
  await readPortfolio(OWNER, net);
  const data = net.calls.find((c) => c.host === "data-api.polymarket.com");
  assert.ok(data);
  assert.notEqual(String(data.headers["user-agent"]).toLowerCase(), "node");
  assert.equal(data.kind, "direct");
});

test("teardown in a blocked country still tries to sell; a region refusal keeps the position not_closable", async () => {
  const { privateKeyToAccount } = await import("viem/accounts");
  const { SESSION_KEY } = await import("./helpers/fake.mjs");
  const session = privateKeyToAccount(SESSION_KEY);
  let posts = 0;
  const net = fakeNet(
    async (call) => {
      if (call.host.includes("rpc")) return rpcResult(call, (c) => (c.method === "eth_getCode" ? "0x6001" : word(10_000_000)));
      if (call.path === "/v2/positions") return jsonResponse({ data: [POSITIONS.data[0]] });
      if (call.path === "/api/geoblock") return jsonResponse({ blocked: true, country: "US", region: "NY" });
      if (call.path === "/book") return jsonResponse({ bids: [{ price: "0.40", size: "100" }], asks: [{ price: "0.5", size: "100" }], tick_size: "0.01", neg_risk: false });
      if (call.path === "/order") return (posts++, jsonResponse({ error: "Trading restricted in your region" }, 403));
      if (call.path === "/v1/account/transactions/params") return jsonResponse({ address: OWNER, nonce: "3" });
      return jsonResponse({ error: "no route" }, 404);
    },
    { country: "US" },
  );
  const vault = {
    relayer: { apiKey: "rk", address: OWNER },
    clob: { apiKey: "ck", secret: Buffer.from("x".repeat(32)).toString("base64"), passphrase: "pp", address: session.address },
  };
  const signerMod = {
    venueCredentialName: (l, w) => `${l}.${w.toLowerCase()}`,
    getSecret: async () => ({ status: "ok", value: JSON.stringify(vault), etag: "e" }),
    agentKey: async () => ({ address: session.address, signerWallet: OWNER, signTypedData: (td) => session.signTypedData(td) }),
  };
  const PATH = process.env.PATH;
  process.env.PATH = "/nonexistent";
  try {
    const out = await withdraw({ address: OWNER, everything: true, net, signerMod });
    assert.equal(posts, 1);
    assert.equal(out.kept.find((k) => k.key === TOKEN).reason, "not_closable");
    assert.ok(out.kept.find((k) => k.key === "cash"));
  } finally {
    process.env.PATH = PATH;
  }
});

const DUTY = privateKeyToAccount(OWNER_KEY);
const BRIDGE = "0x23566f8b2E82aDfCf01846E54899d110e97AC053";
const DEPOSIT_ADDR = "0x1111111111111111111111111111111111111111";

function dutySigner(vault) {
  const writes = [];
  return {
    writes,
    venueCredentialName: (l, w) => `${l}.${w.toLowerCase()}`,
    getSecret: async () => ({ status: "ok", value: JSON.stringify(vault), etag: "e" }),
    updateSecret: async () => {
      writes.push("refused");
      throw Object.assign(new Error("updating a vault item is refused while signing as the duty wallet"), { code: "forbidden" });
    },
    agentKey: async () => null,
  };
}

const dutySign = async (td) => {
  const { EIP712Domain: _d, ...types } = td.types;
  const message = { ...td.message, nonce: BigInt(td.message.nonce), deadline: BigInt(td.message.deadline), calls: td.message.calls.map((c) => ({ ...c, value: BigInt(c.value) })) };
  return { signature: await DUTY.signTypedData({ domain: td.domain, types, primaryType: td.primaryType, message }) };
};

function teardownNet(cash, { bridgeUp = true } = {}) {
  return fakeNet(async (call) => {
    if (call.host.includes("rpc")) return rpcResult(call, (c) => (c.method === "eth_getCode" ? "0x6001" : word(cash)));
    if (call.path === "/v2/positions") return jsonResponse({ data: [] });
    if (call.path === "/withdraw") return bridgeUp ? jsonResponse({ address: { evm: BRIDGE } }, 201) : jsonResponse({ error: "down" }, 503);
    if (call.path === "/v1/account/transactions/params") return jsonResponse({ address: DUTY.address, nonce: "2" });
    if (call.path === "/submit") return jsonResponse({ state: "STATE_NEW", transactionID: "tx-5" });
    if (call.path === "/v1/account/transactions/tx-5") return jsonResponse({ transaction_id: "tx-5", state: "STATE_CONFIRMED", transaction_hash: `0x${"cd".repeat(32)}` });
    return jsonResponse({ error: "no route" }, 404);
  });
}

const submitted = (net) => JSON.parse(net.calls.find((c) => c.path === "/submit").body);

test("teardown: $3 or more goes to the duty wallet on Base through the bridge, as one pUSD transfer", async () => {
  const net = teardownNet(7_250_000);
  const signerMod = dutySigner({ relayer: { apiKey: "rk", address: DUTY.address }, bridge: { depositAddress: DEPOSIT_ADDR } });
  const out = await withdraw({ address: DUTY.address, everything: false, net, signerMod, sign: dutySign });
  assert.equal(out.moved.length, 1, JSON.stringify(out));
  assert.equal(out.moved[0].title, "sent to this wallet on Base via Polymarket's bridge");
  assert.equal(out.moved[0].valueUsd, 7.25);
  const body = submitted(net);
  assert.deepEqual(body.depositWalletParams.calls, pm.withdrawToBaseCalls(7_250_000n, BRIDGE));
  assert.equal(net.calls.filter((c) => c.path === "/withdraw").length, 2);
  assert.deepEqual(signerMod.writes, ["refused"]);
});

test("teardown: under $3 never leaves for Polygon: it stays in Polymarket and precheck lets the delete finish; a bridge that is down keeps the cash", async () => {
  const net = teardownNet(2_500_000);
  const signerMod = dutySigner({ relayer: { apiKey: "rk", address: DUTY.address } });
  const out = await withdraw({ address: DUTY.address, everything: true, net, signerMod, sign: dutySign });
  assert.deepEqual(out.moved, [], JSON.stringify(out));
  const cash = out.kept.find((k) => k.key === "cash");
  assert.equal(cash.reason, "below_minimum");
  assert.equal(cash.valueUsd, 2.5);
  assert.ok(!net.calls.some((c) => c.path === "/submit" || c.path === "/withdraw"));
  const pre = await precheck({ address: DUTY.address, net });
  assert.equal(pre.freeUsd, 0);
  const cashHeld = pre.held.find((h) => h.key === "cash");
  assert.equal(cashHeld.valueUsd, 2.5);
  assert.equal(cashHeld.minWithdrawUsd, 3);
  const withPosition = await precheck({ address: DUTY.address, net: venueNet({ cash: 2_500_000 }) });
  assert.equal(withPosition.freeUsd, 2.5);
  assert.equal(withPosition.held?.find((h) => h.key === "cash"), undefined);
  for (const h of withPosition.held ?? []) {
    assert.equal("minWithdrawUsd" in h, false);
  }

  const down = teardownNet(7_250_000, { bridgeUp: false });
  const kept = await withdraw({ address: DUTY.address, everything: false, net: down, signerMod, sign: dutySign });
  assert.deepEqual(kept.moved, []);
  const row = kept.kept.find((k) => k.key === "cash");
  assert.equal(row.reason, "refused");
  assert.match(row.title, /bridge_unavailable/);
  assert.ok(!down.calls.some((c) => c.path === "/submit"));
});

test("teardown: a later pass collects the card the owner signed instead of filing another", async () => {
  const home = process.env.HOME;
  process.env.HOME = mkdtempSync(join(tmpdir(), "pm-venue-card-"));
  try {
    const net = teardownNet(3_893_990);
    const signerMod = dutySigner({ relayer: { apiKey: "rk", address: DUTY.address } });
    const keys = [];
    let approved = false;
    const sign = async (td, key) => {
      keys.push(key);
      return approved ? dutySign(td) : { signature: null, approvalId: 18185 };
    };
    const first = await withdraw({ address: DUTY.address, everything: false, net, signerMod, sign, now: 1_000_000 });
    assert.equal(first.pending.length, 1, JSON.stringify(first));
    assert.equal(first.pending[0].approvalId, 18185);
    approved = true;
    const second = await withdraw({ address: DUTY.address, everything: false, net, signerMod, sign, now: 1_060_000 });
    assert.equal(second.moved.length, 1, JSON.stringify(second));
    assert.equal(keys.length, 2);
    assert.equal(keys[0], keys[1]);
    assert.equal(net.calls.filter((c) => c.path === "/submit").length, 1);
  } finally {
    process.env.HOME = home;
  }
});

test("precheck counts money in transit at both the deposit and the withdraw bridge address", async () => {
  const net = fakeNet(async (call) => {
    if (call.host.includes("rpc")) return rpcResult(call, (c) => (c.method === "eth_getCode" ? "0x6001" : word(0)));
    if (call.path === "/v2/positions") return jsonResponse({ data: [] });
    if (call.path === `/status/${DEPOSIT_ADDR}`) return jsonResponse({ transactions: [{ fromAmountBaseUnit: "4000000", status: "COMPLETED" }], nextCursor: null });
    if (call.path === `/status/${BRIDGE}`) return jsonResponse({ transactions: [{ fromAmountBaseUnit: "7250000", toChainId: "8453", status: "PROCESSING" }], nextCursor: null });
    return jsonResponse({ error: "no route" }, 404);
  });
  const signerMod = dutySigner({ bridge: { depositAddress: DEPOSIT_ADDR, withdrawAddress: BRIDGE } });
  const out = await precheck({ address: DUTY.address, net, signerMod });
  assert.equal(out.readable, true, JSON.stringify(out));
  assert.equal(out.inTransitUsd, 7.25);
});

test("precheck counts a confirmed withdraw the bridge has not shown yet, and stops once it shows a row", async () => {
  const { writeCache } = await import("../scripts/lib/common.mjs");
  const home = process.env.HOME;
  process.env.HOME = mkdtempSync(join(tmpdir(), "pm-venue-unseen-"));
  try {
    writeCache("batches", "pm-teardown-1-withdraw-base", {
      kind: "withdrawToBase",
      owner: DUTY.address,
      state: "confirmed",
      amountMicro: "7250000",
      bridgeAddress: BRIDGE,
      submittedAt: Date.now() - 10_000,
    });
    let rows = [{ fromAmountBaseUnit: "7250000", toChainId: "8453", status: "COMPLETED", createdTimeMs: Date.now() - 86_400_000 }];
    const net = fakeNet(async (call) => {
      if (call.host.includes("rpc")) return rpcResult(call, (c) => (c.method === "eth_getCode" ? "0x6001" : word(0)));
      if (call.path === "/v2/positions") return jsonResponse({ data: [] });
      if (call.path === `/status/${BRIDGE}`) return jsonResponse({ transactions: rows, nextCursor: null });
      return jsonResponse({ error: "no route" }, 404);
    });
    const signerMod = dutySigner({});
    assert.equal((await precheck({ address: DUTY.address, net, signerMod })).inTransitUsd, 7.25);
    rows = [{ fromAmountBaseUnit: "7250000", toChainId: "8453", status: "PROCESSING", createdTimeMs: Date.now() }, ...rows];
    assert.equal((await precheck({ address: DUTY.address, net, signerMod })).inTransitUsd, 7.25);
    rows[0] = { ...rows[0], status: "COMPLETED" };
    assert.equal((await precheck({ address: DUTY.address, net, signerMod })).inTransitUsd, 0);
  } finally {
    process.env.HOME = home;
  }
});

test("teardown: cash from a sale that has not settled on chain is never split onto Polygon; the next pass sends it all to Base", async () => {
  const home = process.env.HOME;
  process.env.HOME = mkdtempSync(join(tmpdir(), "pm-venue-settle-"));
  const session = privateKeyToAccount((await import("./helpers/fake.mjs")).SESSION_KEY);
  const chain = { cash: 2_967_011, shares: 2_000_000 };
  const net = fakeNet(async (call) => {
    if (call.host.includes("rpc")) {
      return rpcResult(call, (c) => {
        if (c.method === "eth_getCode") return "0x6001";
        return word(String(c.params?.[0]?.to ?? "").toLowerCase() === pm.PUSD.toLowerCase() ? chain.cash : chain.shares);
      });
    }
    if (call.path === "/v2/positions") return jsonResponse({ data: chain.shares > 0 ? [{ ...POSITIONS.data[0], current_size: "2", current_value: "0.79" }] : [] });
    if (call.path === "/api/geoblock") return jsonResponse({ blocked: false, country: "MY" });
    if (call.path === "/book") return jsonResponse({ bids: [{ price: "0.40", size: "100" }], asks: [{ price: "0.5", size: "100" }], tick_size: "0.01", neg_risk: false });
    if (call.path === "/order") return jsonResponse({ errorMsg: "", orderID: "0xabc", status: "matched", success: true, makingAmount: "2", takingAmount: "0.79149", transactionsHashes: [] });
    if (call.path === "/withdraw") return jsonResponse({ address: { evm: BRIDGE } }, 201);
    if (call.path === "/v1/account/transactions/params") return jsonResponse({ address: DUTY.address, nonce: "2" });
    if (call.path === "/submit") return jsonResponse({ state: "STATE_NEW", transactionID: "tx-5" });
    if (call.path === "/v1/account/transactions/tx-5") return jsonResponse({ transaction_id: "tx-5", state: "STATE_CONFIRMED", transaction_hash: `0x${"cd".repeat(32)}` });
    return jsonResponse({ error: "no route" }, 404);
  });
  const vault = {
    relayer: { apiKey: "rk", address: DUTY.address },
    clob: { apiKey: "ck", secret: Buffer.from("x".repeat(32)).toString("base64"), passphrase: "pp", address: session.address },
  };
  const signerMod = {
    venueCredentialName: (l, w) => `${l}.${w.toLowerCase()}`,
    getSecret: async () => ({ status: "ok", value: JSON.stringify(vault), etag: "e" }),
    updateSecret: async () => ({ status: "ok" }),
    agentKey: async () => ({ address: session.address, signerWallet: DUTY.address, signTypedData: (td) => session.signTypedData(td) }),
  };
  const sign = async (td) => {
    const { EIP712Domain: _d, ...types } = td.types;
    const message = { ...td.message, nonce: BigInt(td.message.nonce), deadline: BigInt(td.message.deadline), calls: td.message.calls.map((c) => ({ ...c, value: BigInt(c.value) })) };
    return { signature: await DUTY.signTypedData({ domain: td.domain, types, primaryType: td.primaryType, message }) };
  };
  const waits = [];
  try {
    const first = await withdraw({ address: DUTY.address, everything: true, net, signerMod, sign, sleep: async (ms) => waits.push(ms) });
    assert.equal(first.moved.length, 1, JSON.stringify(first));
    assert.match(first.moved[0].title, /^sold /);
    assert.ok(waits.length > 0);
    assert.ok(!net.calls.some((c) => c.path === "/submit"), "nothing may leave before the sale settles");
    assert.equal(first.pending.find((p) => p.key === "cash")?.approvalId, null, JSON.stringify(first));

    chain.cash = 3_758_501;
    chain.shares = 0;
    const second = await withdraw({ address: DUTY.address, everything: true, net, signerMod, sign, sleep: async () => {} });
    const cash = second.moved.find((m) => m.key === "cash");
    assert.equal(cash?.title, "sent to this wallet on Base via Polymarket's bridge", JSON.stringify(second));
    assert.equal(cash.valueUsd, 3.76);
    assert.deepEqual(submitted(net).depositWalletParams.calls, pm.withdrawToBaseCalls(3_758_501n, BRIDGE));
  } finally {
    process.env.HOME = home;
  }
});

test("teardown: under $3 never leaves for Polygon while a position is still unsold", async () => {
  const net = fakeNet(async (call) => {
    if (call.host.includes("rpc")) return rpcResult(call, (c) => (c.method === "eth_getCode" ? "0x6001" : word(2_500_000)));
    if (call.path === "/v2/positions") return jsonResponse({ data: [POSITIONS.data[0]] });
    if (call.path === "/v1/account/transactions/params") return jsonResponse({ address: DUTY.address, nonce: "2" });
    return jsonResponse({ error: "no route" }, 404);
  });
  const signerMod = dutySigner({ relayer: { apiKey: "rk", address: DUTY.address } });
  const out = await withdraw({ address: DUTY.address, everything: true, net, signerMod, sign: dutySign });
  assert.equal(out.kept.find((k) => k.key === TOKEN).reason, "close_failed");
  assert.equal(out.kept.find((k) => k.key === "cash").reason, "refused", JSON.stringify(out));
  assert.ok(!net.calls.some((c) => c.path === "/submit"));
});

const NOW = Date.UTC(2026, 11, 16, 6, 0, 0);
const CID = (c) => `0x${c.repeat(64)}`;
const settledRow = (over = {}) => ({
  tokenId: "1",
  conditionId: CID("a"),
  slug: "nba-lal",
  title: "Pelicans vs. Lakers",
  outcome: "Lakers",
  shares: 10,
  avgPrice: 0.4,
  price: 1,
  valueUsd: 10,
  redeemable: true,
  endDate: "2026-12-15",
  ...over,
});
const redeemRow = (over = {}) => ({
  type: "REDEEM",
  condition_id: CID("b"),
  title: "Timberwolves vs. Jazz",
  slug: "nba-min-uta",
  outcome: "Timberwolves",
  size: 8,
  usdc_size: 8,
  timestamp: Math.floor(NOW / 1000) - 3600,
  ...over,
});

test("settled notices: a claimed win, an unclaimed win and a loss each give one notice in three languages", () => {
  const notices = noticesOf({
    now: NOW,
    positions: [settledRow(), settledRow({ conditionId: CID("c"), title: "Spurs vs. Cavaliers", outcome: "Spurs", price: 0, valueUsd: 0 })],
    redeems: readRedeems([redeemRow()]),
  });
  assert.equal(notices.length, 3);
  const byKey = Object.fromEntries(notices.map((n) => [n.key, n]));
  const claimed = byKey[`settled:${"b".repeat(64)}`];
  assert.equal(claimed.text.en, 'Your Polymarket bet on "Timberwolves vs. Jazz" (Timberwolves) won and paid about $8.00.');
  assert.match(claimed.text.ko, /\$8\.00/);
  assert.match(claimed.text.zh, /\$8\.00/);
  assert.deepEqual(Object.keys(claimed.push).sort(), ["en", "ko", "zh"]);
  assert.equal(claimed.subject, null);
  assert.equal(claimed.expiresAt, new Date(NOW - 3_600_000 + 14 * 86_400_000).toISOString());
  assert.match(byKey[`settled:${"a".repeat(64)}`].text.en, /won about \$10\.00\. It moves to your Polymarket cash once it is claimed\./);
  assert.equal(byKey[`settled:${"c".repeat(64)}`].text.en, 'Your Polymarket bet on "Spurs vs. Cavaliers" (Spurs) lost, so it paid nothing.');
  for (const n of notices) {
    assert.match(n.key, /^[A-Za-z0-9][A-Za-z0-9:._-]*$/);
    assert.ok(n.key.length <= 80);
    for (const lang of ["en", "ko", "zh"]) assert.ok(n.text[lang].length <= 1000 && n.push[lang].length <= 120);
  }
});

test("settled notices: the same market gets the same key whether it was read claimed or unclaimed, so it is sent once", () => {
  const unclaimed = noticesOf({ now: NOW, positions: [settledRow({ conditionId: CID("b") })], redeems: [] });
  const claimed = noticesOf({ now: NOW, positions: [], redeems: readRedeems([redeemRow()]) });
  assert.equal(unclaimed[0].key, claimed[0].key);
  const lostRedeem = noticesOf({ now: NOW, positions: [], redeems: readRedeems([redeemRow({ usdc_size: 0 })]) });
  assert.match(lostRedeem[0].text.en, /lost, so it paid nothing/);
});

test("settled notices: both sides held, a split payout, and markets older than 14 days", () => {
  const both = noticesOf({
    now: NOW,
    positions: [],
    redeems: readRedeems([redeemRow({ outcome: "Timberwolves", size: 5, usdc_size: 5 }), redeemRow({ outcome: "Jazz", size: 3, usdc_size: 0 })]),
  });
  assert.equal(both.length, 1);
  assert.equal(both[0].text.en, 'Polymarket market "Timberwolves vs. Jazz" settled. Your bets on more than one side paid about $5.00 in total.');
  const split = noticesOf({ now: NOW, positions: [settledRow({ price: 0.5, valueUsd: 5 })], redeems: [] });
  assert.match(split[0].text.en, /split payout\. Your bet \(Lakers\) is worth about \$5\.00\./);
  const old = noticesOf({
    now: NOW,
    positions: [settledRow({ endDate: "2026-11-20" })],
    redeems: readRedeems([redeemRow({ timestamp: Math.floor(NOW / 1000) - 15 * 86_400 })]),
  });
  assert.deepEqual(old, []);
  const preview = noticesOf({ now: NOW, preview: true, positions: [settledRow({ endDate: "2026-11-20" })], redeems: [] });
  assert.equal(preview.length, 1);
  assert.match(preview[0].key, /^preview:settled:/);
});

test("settled notices: open bets, rows without an end day and bad redeem rows give none; at most 10", () => {
  assert.deepEqual(noticesOf({ now: NOW, positions: [settledRow({ redeemable: false }), settledRow({ endDate: null })], redeems: [] }), []);
  assert.deepEqual(noticesOf({ now: NOW, positions: [settledRow({ endDate: "2027-06-30" })], redeems: [] }), []);
  const first = noticesOf({ now: NOW, positions: [settledRow()], redeems: [] });
  const later = noticesOf({ now: NOW + 5 * 86_400_000, positions: [settledRow()], redeems: [] });
  assert.equal(first[0].expiresAt, "2026-12-29T00:00:00.000Z");
  assert.equal(later[0].expiresAt, first[0].expiresAt);
  assert.deepEqual(readRedeems([redeemRow({ type: "TRADE" }), redeemRow({ condition_id: "0x12" }), redeemRow({ usdc_size: -1 }), null]), []);
  const many = Array.from({ length: 12 }, (_, i) => settledRow({ conditionId: `0x${i.toString(16).padStart(64, "0")}` }));
  assert.equal(noticesOf({ now: NOW, positions: many, redeems: [] }).length, 10);
});

test("awakeUntil keeps the Butler up until a day after an open bet's end day, only for bets ending within 30 days", () => {
  const open = (endDate) => settledRow({ redeemable: false, endDate });
  assert.equal(awakeUntilOf({ now: NOW, positions: [open("2026-12-18"), open("2026-12-17")] }), "2026-12-20T00:00:00.000Z");
  assert.equal(awakeUntilOf({ now: NOW, positions: [open("2027-06-30")] }), null);
  assert.equal(awakeUntilOf({ now: NOW, positions: [open("2026-12-10"), settledRow()] }), null);
  assert.equal(awakeUntilOf({ now: NOW, positions: [] }), null);
});

test("portfolio: a done read carries notices from Polymarket's redeem activity and positions; a failed activity read still reports", async () => {
  const activity = { data: [redeemRow()] };
  const positions = {
    data: [
      { ...POSITIONS.data[0], end_date: "2026-12-20" },
      { ...POSITIONS.data[1], end_date: "2026-12-15" },
    ],
  };
  const net = fakeNet(async (call) => {
    if (call.host.includes("rpc")) return rpcResult(call, (c) => (c.method === "eth_getCode" ? "0x6001" : word(1_000_000)));
    if (call.path === "/v2/positions") return jsonResponse(positions);
    if (call.path === "/v2/activity") return jsonResponse(activity);
    return jsonResponse({ error: "no route" }, 404);
  });
  const r = await readPortfolio(OWNER, net, { now: NOW, preview: false });
  assert.equal(r.status, "done");
  const act = net.calls.find((c) => c.path === "/v2/activity");
  assert.match(act.search, /type=REDEEM/);
  assert.match(act.search, new RegExp(`user=${pm.depositWalletOf(OWNER)}`, "i"));
  assert.deepEqual(r.notices.map((n) => n.key).sort(), [`settled:${"b".repeat(64)}`, `settled:${"ef".repeat(32)}`]);
  assert.equal(r.awakeUntil, "2026-12-22T00:00:00.000Z");
  assert.equal(r.data.positions.length, 1);
  const down = await readPortfolio(OWNER, venueNet({ positions }), { now: NOW, preview: false });
  assert.equal(down.status, "done");
  assert.deepEqual(down.notices.map((n) => n.key), [`settled:${"ef".repeat(32)}`]);
  const unused = await readPortfolio(OWNER, venueNet({ cash: 0, code: "0x", positions: { data: [] } }), { now: NOW });
  assert.deepEqual(Object.keys(unused).sort(), ["data", "status"]);
});
