import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { chmodSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { privateKeyToAccount } from "viem/accounts";
import { getAddress } from "viem";
import { OWNER, OWNER_KEY, SECRETS, SESSION_KEY, TOKEN } from "./helpers/fake.mjs";
import { envelopeFromError, fromMicro, idempotencyKeyFrom, parseArgs, parsePrice, proxySkillError, schedulePlatformSync, toMicro, wantsPlatformSync, SkillError } from "../scripts/lib/common.mjs";
import * as pm from "../scripts/lib/pm.mjs";
import { computeNext, sessionHealth } from "../scripts/lib/vault.mjs";

const ROOT = fileURLToPath(new URL("..", import.meta.url));
const SIGNER = fileURLToPath(new URL("./helpers/fake-signer.mjs", import.meta.url));
const session = privateKeyToAccount(SESSION_KEY);

function scenario(overrides = {}) {
  return {
    owner: OWNER,
    exitCountry: "MY",
    rpcWord: 50_000_000,
    vault: {
      [`polymarket.${OWNER.toLowerCase()}`]: {
        agent_key: { secret: SESSION_KEY, address: session.address },
        relayer: { apiKey: SECRETS.relayerKey, address: OWNER },
        clob: { apiKey: "clob-key-id", secret: SECRETS.clobSecret, passphrase: SECRETS.clobPassphrase, address: session.address },
        session: { address: session.address, validUntil: Math.floor(Date.now() / 1000) + 100 * 86400, scopes: ["CLOB"] },
      },
    },
    routes: [
      { kind: "proxy", path: "/api/geoblock", json: { blocked: false, country: "MY", region: "14" } },
      { kind: "direct", path: "/book", json: { bids: [{ price: "0.40", size: "100" }], asks: [{ price: "0.50", size: "100" }], tick_size: "0.01", neg_risk: false } },
      { kind: "proxy", path: "/order", json: { errorMsg: "", orderID: "0xabc", status: "matched", success: true, makingAmount: "2", takingAmount: "4", transactionsHashes: [] } },
    ],
    ...overrides,
  };
}

function run(script, args, state, dir = mkdtempSync(join(tmpdir(), "pm-script-")), extraEnv = {}) {
  writeFileSync(join(dir, "state.json"), JSON.stringify(state));
  writeFileSync(join(dir, "log.jsonl"), "");
  const res = spawnSync(process.execPath, [join(ROOT, "scripts", script), ...args], {
    env: { PATH: process.env.PATH, HOME: dir, BEVO_SIGNER: SIGNER, PM_FAKE_STATE: join(dir, "state.json"), PM_FAKE_LOG: join(dir, "log.jsonl"), PM_NO_PLATFORM_SYNC: "1", ...extraEnv },
    encoding: "utf8",
  });
  const lines = res.stdout.trim().split("\n");
  const calls = readFileSync(join(dir, "log.jsonl"), "utf8").trim().split("\n").filter(Boolean).map((l) => JSON.parse(l));
  return { out: JSON.parse(lines.at(-1)), stdout: res.stdout, lines, calls, code: res.status };
}

const noSecrets = (stdout) => {
  for (const s of [SESSION_KEY, SESSION_KEY.slice(2), SECRETS.clobSecret, SECRETS.clobPassphrase, SECRETS.relayerKey]) assert.ok(!stdout.includes(s), "a secret reached stdout");
};

test("bet.mjs places one FAK buy through the proxy and prints one envelope with no secret", () => {
  const r = run("bet.mjs", ["--token", TOKEN, "--usd", "2", "--idempotency-key", "e2e-bet-1"], scenario());
  assert.equal(r.lines.length, 1);
  assert.equal(r.out.ok, true, JSON.stringify(r.out));
  assert.equal(r.out.data.filledShares, 4);
  assert.equal(r.out.walletScope, "main");
  assert.equal(r.out.idempotencyKey, "e2e-bet-1");
  assert.ok(r.calls.some((c) => c.kind === "proxy" && c.path === "/order"));
  assert.ok(r.calls.every((c) => !(c.host === "clob.polymarket.com" && c.path === "/order" && c.kind === "direct")));
  noSecrets(r.stdout);
});

test("a geoblocked country refuses before any order and offers nothing else", () => {
  const state = scenario();
  state.routes[0] = { kind: "proxy", path: "/api/geoblock", json: { blocked: true, country: "US", region: "NY" } };
  state.exitCountry = "US";
  const r = run("bet.mjs", ["--token", TOKEN, "--usd", "2", "--idempotency-key", "e2e-bet-2"], state);
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "GEOBLOCKED");
  assert.ok(!r.calls.some((c) => c.path === "/order" || c.path === "/book"));
  noSecrets(r.stdout);
});

test("Polymarket seeing another country than the exit refuses (EXIT_MISMATCH)", () => {
  const state = scenario();
  state.exitCountry = "SG";
  const r = run("bet.mjs", ["--token", TOKEN, "--usd", "2", "--idempotency-key", "e2e-bet-3"], state);
  assert.equal(r.out.error.code, "EXIT_MISMATCH");
  assert.ok(!r.calls.some((c) => c.path === "/order"));
});

function blocked(state, country = "US") {
  state.routes[0] = { kind: "proxy", path: "/api/geoblock", json: { blocked: true, country, region: "" } };
  state.exitCountry = country;
  return state;
}

test("blocked country: a sell is still sent through the proxy and Polymarket decides", () => {
  const r = run("sell.mjs", ["--token", TOKEN, "--all", "--idempotency-key", "e2e-sell-blocked"], blocked(scenario()));
  assert.equal(r.out.ok, true, JSON.stringify(r.out));
  const orders = r.calls.filter((c) => c.path === "/order");
  assert.equal(orders.length, 1);
  assert.equal(orders[0].kind, "proxy");
  noSecrets(r.stdout);
});

test("blocked country: Polymarket's region rejection of a sell is GEOBLOCKED, sent once", () => {
  const state = blocked(scenario());
  state.routes[2] = { kind: "proxy", path: "/order", status: 403, json: { error: "Trading restricted in your region, please refer to available regions" } };
  const r = run("sell.mjs", ["--token", TOKEN, "--all", "--idempotency-key", "e2e-sell-region"], state);
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "GEOBLOCKED");
  assert.equal(r.out.data.sent, true);
  assert.equal(r.calls.filter((c) => c.path === "/order").length, 1);
});

test("a sell whose exit is not the owner's country is refused before any order", () => {
  const state = blocked(scenario(), "MY");
  state.exitCountry = "SG";
  const r = run("sell.mjs", ["--token", TOKEN, "--all", "--idempotency-key", "e2e-sell-exit"], state);
  assert.equal(r.out.error.code, "EXIT_MISMATCH");
  assert.ok(!r.calls.some((c) => c.path === "/order" || c.path === "/book"));
});

test("money scripts refuse to run without an idempotency key", () => {
  for (const [script, args] of [
    ["bet.mjs", ["--token", TOKEN, "--usd", "2"]],
    ["withdraw.mjs", ["--all"]],
    ["deposit.mjs", ["--amount", "5"]],
    ["setup.mjs", []],
  ]) {
    const r = run(script, args, scenario());
    assert.equal(r.out.error.code, "IDEMPOTENCY_KEY_REQUIRED", script);
    assert.equal(r.calls.length, 0, script);
  }
});

test("a bet bigger than the cash is refused before signing", () => {
  const r = run("bet.mjs", ["--token", TOKEN, "--usd", "80", "--idempotency-key", "e2e-bet-4"], scenario());
  assert.equal(r.out.error.code, "INSUFFICIENT_CASH");
  assert.ok(!r.calls.some((c) => c.path === "/order"));
});

test("no trading key means NEEDS_SETUP, never a key printed", () => {
  const state = scenario();
  delete state.vault[`polymarket.${OWNER.toLowerCase()}`].agent_key;
  const r = run("sell.mjs", ["--token", TOKEN, "--all", "--idempotency-key", "e2e-sell-1"], state);
  assert.equal(r.out.error.code, "NEEDS_SETUP");
  noSecrets(r.stdout);
});

test("args: flags, booleans, unknown and repeated options", () => {
  assert.deepEqual(parseArgs(["--usd", "2", "--all"], { usd: { type: "string" }, all: { type: "boolean" } }), { usd: "2", all: true });
  assert.throws(() => parseArgs(["--nope"], {}), (e) => e.code === "BAD_ARGS");
  assert.throws(() => parseArgs(["--usd", "1", "--usd", "2"], { usd: { type: "string" } }), (e) => e.code === "BAD_ARGS");
  assert.throws(() => parseArgs(["positional"], {}), (e) => e.code === "BAD_ARGS");
});

test("idempotency key is required for money and validated", () => {
  assert.throws(() => idempotencyKeyFrom({}, "bet"), (e) => e.code === "IDEMPOTENCY_KEY_REQUIRED");
  assert.throws(() => idempotencyKeyFrom({ "idempotency-key": "bad key" }, "bet"), (e) => e.code === "BAD_ARGS");
  assert.equal(idempotencyKeyFrom({ "idempotency-key": "pm-bet-1208-1030" }, "bet"), "pm-bet-1208-1030");
});

test("prices and micro amounts", () => {
  assert.equal(parsePrice("0.42", "max-price"), 0.42);
  assert.throws(() => parsePrice("1.2", "max-price"));
  assert.equal(toMicro(1.23), 1_230_000n);
  assert.equal(fromMicro(1_230_000n), 1.23);
});

test("signer and vault errors map to the plan's codes", () => {
  const e = (code) => Object.assign(new Error("x"), { code });
  assert.equal(envelopeFromError(e("approval_rejected")).error.code, "OWNER_DECLINED");
  assert.equal(envelopeFromError(e("IDEMPOTENCY_KEY_REUSED")).error.code, "KEY_REUSED");
  assert.equal(envelopeFromError(e("vault_conflict")).error.code, "VAULT_UNAVAILABLE");
  assert.equal(envelopeFromError(Object.assign(new Error("v"), { name: "VaultError", code: "unavailable" })).error.code, "VAULT_UNAVAILABLE");
  const pending = envelopeFromError(Object.assign(new Error("p"), { name: "PendingOwnerAction", resumable: true, key: "k:1", approvalId: "a1", resumeCommand: "node x" }));
  assert.equal(pending.ok, true);
  assert.equal(pending.status, "pending_owner_signature");
  assert.equal(pending.data.resume, "node x");
});

test("proxy errors keep whether anything was sent", () => {
  const p = (code, sent, httpStatus = null) => proxySkillError({ name: "ProxyError", code, sent, httpStatus, message: code });
  assert.equal(p("proxy_disabled", false).code, "PROXY_OFF");
  assert.equal(p("proxy_country_unknown", false).code, "COUNTRY_UNKNOWN");
  assert.equal(p("proxy_daily_cap", false).code, "RATE_LIMITED");
  assert.equal(p("proxy_upstream_timeout", "unknown").code, "VENUE_DOWN");
  assert.equal(p("proxy_upstream_timeout", "unknown").data.sent, "unknown");
  assert.equal(p("proxy_exit_unavailable", false).data.sent, false);
});

test("proxy_venue_blocked_locally maps with country and the money-out flag", () => {
  const p = (details) => proxySkillError({ name: "ProxyError", code: "proxy_venue_blocked_locally", sent: false, httpStatus: 502, message: "blocked", details });
  const open = p({ country: "ES", moneyOutFallback: true });
  assert.equal(open.code, "VENUE_BLOCKED_LOCALLY");
  assert.equal(open.status, "blocked_locally");
  assert.deepEqual(open.data, { proxyCode: "PROXY_VENUE_BLOCKED_LOCALLY", sent: false, country: "ES", moneyOut: true });
  assert.match(open.hint, /blocked by internet providers in ES/);
  assert.match(open.hint, /withdraw\.mjs or claim\.mjs/);
  assert.match(open.hint, /Never suggest a VPN/);
  const closed = p({ country: "ES", moneyOutFallback: false });
  assert.equal(closed.data.moneyOut, false);
  assert.match(closed.hint, /Nothing was sent/);
  assert.ok(!/withdraw\.mjs/.test(closed.hint));
  const bare = p(undefined);
  assert.equal(bare.data.country, null);
  assert.equal(bare.data.moneyOut, false);
});

test("region: blocked, a different exit, or no country all refuse; open passes", () => {
  assert.equal(pm.regionVerdict({ blocked: false, country: "MY", exitCountry: "MY" }), null);
  assert.equal(pm.regionVerdict({ blocked: true, country: "US", exitCountry: "US" }).code, "GEOBLOCKED");
  assert.equal(pm.regionVerdict({ blocked: true, country: "SG", exitCountry: "SG" }).code, "GEOBLOCKED");
  assert.equal(pm.regionVerdict({ blocked: false, country: "MY", exitCountry: "SG" }).code, "EXIT_MISMATCH");
  assert.equal(pm.regionVerdict({ blocked: false, country: "MY", exitCountry: null }).code, "COUNTRY_UNKNOWN");
  assert.equal(pm.regionVerdict({ blocked: true, country: "US", exitCountry: "US" }, { allowBlocked: true }), null);
  assert.equal(pm.regionVerdict({ blocked: true, country: "US", exitCountry: "SG" }, { allowBlocked: true }).code, "EXIT_MISMATCH");
  assert.equal(pm.regionVerdict({ blocked: true, country: null, exitCountry: "US" }, { allowBlocked: true }).code, "COUNTRY_UNKNOWN");
});

test("sign-in: only polymarket.com's own six-field message is signed", () => {
  const msg = [
    "polymarket.com wants you to sign in with your Ethereum account:",
    OWNER,
    "",
    "Welcome to Polymarket! Sign to connect.",
    "",
    "URI: https://polymarket.com",
    "Version: 1",
    "Chain ID: 137",
    "Nonce: abcDEF123456",
    "Issued At: 2026-12-08T07:00:00.000Z",
    "Expiration Time: 2026-12-08T07:15:00.000Z",
  ].join("\n");
  assert.equal(pm.checkSignIn(msg, OWNER), true);
  assert.equal(pm.checkSignIn(msg.replace("polymarket.com wants", "evil.com wants"), OWNER), false);
  assert.equal(pm.checkSignIn(msg.replace("Chain ID: 137", "Chain ID: 1"), OWNER), false);
  assert.equal(pm.checkSignIn(`${msg}\nResources:`, OWNER), false);
  assert.equal(pm.checkSignIn(msg, "0x0000000000000000000000000000000000000001"), false);
});

test("HMAC equals the SDK's buildHmacSignature", async () => {
  const { buildHmacSignature } = await import("@polymarket/client");
  const secret = Buffer.from("0123456789abcdef0123456789abcdef").toString("base64").replace(/\+/g, "-").replace(/\//g, "_");
  for (const body of [undefined, '{"a":1}']) {
    assert.equal(pm.hmacSignature(secret, 1765000000, "POST", "/order", body), await buildHmacSignature(secret, 1765000000, "POST", "/order", body));
  }
});

test("session health: missing, expired, expiring and fine", () => {
  const agent = { address: "0xAbC0000000000000000000000000000000000001" };
  const now = 1_800_000_000_000;
  const at = (days) => ({ session: { address: agent.address.toLowerCase(), validUntil: Math.floor(now / 1000) + days * 86400 } });
  assert.equal(sessionHealth({}, agent, now).code, "NEEDS_SETUP");
  assert.equal(sessionHealth(at(-1), agent, now).code, "SESSION_EXPIRED");
  assert.equal(sessionHealth(at(10), agent, now).code, "SESSION_EXPIRING");
  assert.equal(sessionHealth(at(100), agent, now).code, "SESSION_OK");
  assert.equal(sessionHealth(at(100), null, now).ok, false);
});

test("status next step, in setup order", () => {
  const ok = { ok: true, code: "SESSION_OK", daysLeft: 100 };
  const base = { relayerKey: true, deployed: true, approvalsOk: true, session: ok, clob: true, autoClaim: true, cashUsd: 10, needUsd: 2 };
  assert.equal(computeNext({ ...base, relayerKey: false }).step, "relayer_key");
  assert.equal(computeNext({ ...base, deployed: false }).step, "account");
  assert.equal(computeNext({ ...base, approvalsOk: false }).step, "approvals");
  assert.equal(computeNext({ ...base, session: { ok: false, code: "SESSION_EXPIRED" } }).code, "SESSION_EXPIRED");
  assert.equal(computeNext({ ...base, clob: false }).step, "clob");
  const dep = computeNext({ ...base, cashUsd: 0.5, needUsd: 2 });
  assert.equal(dep.status, "needs_deposit");
  assert.equal(dep.suggestedDepositUsd, 3);
  assert.equal(computeNext({ ...base, session: { ok: true, code: "SESSION_EXPIRING", daysLeft: 5 } }).code, "SESSION_EXPIRING");
  assert.equal(computeNext(base).status, "ready");
});

test("an unknown error never leaks a stack", () => {
  const env = envelopeFromError(new TypeError("boom"));
  assert.equal(env.error.code, "UNEXPECTED");
  assert.ok(!JSON.stringify(env).includes("common.mjs"));
  assert.ok(new SkillError("X", "y") instanceof Error);
});

const owner = privateKeyToAccount(OWNER_KEY).address;
const B1 = "0x23566f8b2E82aDfCf01846E54899d110e97AC053";
const B2 = getAddress("0x2e54000000000000000000000000000000007a40");
const WD = ["--amount", "10", "--idempotency-key", "e2e-wd-1"];

function wdState({ signMode = "sign", bridge = B1, status = null, base = 0, baseWords = null, skewMs = 0, rows: given = null, cash = 50_000_000, relayerState = "STATE_CONFIRMED", walletScope = "main" } = {}) {
  const rows = given ?? (status ? [{ fromAmountBaseUnit: "10000000", toChainId: "8453", status, createdTimeMs: Date.now(), ...(status === "COMPLETED" ? { txHash: "0xbasehash" } : {}) }] : []);
  return {
    owner,
    ownerKey: OWNER_KEY,
    signMode,
    walletScope,
    refuseCode: "POLYMARKET_BRIDGE_UNAVAILABLE",
    fastClock: true,
    skewMs,
    exitCountry: "MY",
    rpcWord: cash,
    baseWord: base,
    baseWords,
    vault: { [`polymarket.${owner.toLowerCase()}`]: { relayer: { apiKey: SECRETS.relayerKey, address: owner } } },
    routes: [
      { kind: "direct", path: "/withdraw", status: 201, json: { address: { evm: bridge, svm: "s", btc: "b" }, note: "n" } },
      { kind: "direct", path: "/quote", json: { estOutputUsd: 9.99, estCheckoutTimeMs: 26000, estFeeBreakdown: { minReceived: 9.8 } } },
      { kind: "direct", path: "/status/", json: { transactions: rows, nextCursor: null } },
      { kind: "direct", path: "/v1/account/transactions/params", json: { address: owner, nonce: "3" } },
      { kind: "proxy", path: "/submit", json: { state: "STATE_NEW", transactionID: "tx-1" } },
      { kind: "direct", path: "/v1/account/transactions/tx-1", json: { transaction_id: "tx-1", state: relayerState, transaction_hash: `0x${"ab".repeat(32)}` } },
    ],
  };
}

const count = (r, pred) => r.calls.filter(pred).length;
const signs = (r) => count(r, (c) => c.kind === "sign");
const submits = (r) => count(r, (c) => c.path === "/submit");

test("withdraw: a card first, then sent is on_the_way (NOT arrived), then arrived; one signature, one submit", () => {
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  const card = run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir);
  assert.equal(card.out.status, "pending_owner_signature", JSON.stringify(card.out));
  assert.equal(card.out.data.amountUsd, 10);
  assert.equal(card.out.data.approvalId, "ap-1");
  assert.equal(submits(card), 0);
  assert.ok(card.calls.some((c) => c.kind === "vault-write"));
  noSecrets(card.stdout);

  const sent = run("withdraw.mjs", WD, wdState({ status: "PROCESSING" }), dir);
  assert.equal(sent.out.ok, true, JSON.stringify(sent.out));
  assert.equal(sent.out.status, "on_the_way");
  assert.equal(sent.out.data.arrived, false);
  assert.deepEqual(sent.out.data.bridge, { address: B1, status: "PROCESSING" });
  assert.equal(sent.out.data.chain, "base");
  assert.equal(sent.out.data.asset, "USDC");
  assert.equal(sent.out.data.to, owner);
  assert.equal(sent.out.data.polygonTxHash, `0x${"ab".repeat(32)}`);
  assert.equal(sent.out.data.next, "It left Polymarket and is on its way. It has NOT arrived. Run the same command again later.");
  assert.equal(signs(sent), 1);
  assert.equal(submits(sent), 1);
  assert.equal(count(sent, (c) => c.path === "/withdraw"), 1);
  noSecrets(sent.stdout);

  const late = run("withdraw.mjs", WD, wdState({ status: "PROCESSING", skewMs: 31 * 60_000 }), dir);
  assert.equal(late.out.status, "on_the_way");
  assert.equal(late.out.data.arrived, false);
  assert.equal(late.out.data.note, "BRIDGE_DELAYED");
  assert.match(late.out.data.support, /^https:\/\/intercom\.help\/funxyz\//);

  const done = run("withdraw.mjs", WD, wdState({ status: "COMPLETED" }), dir);
  assert.equal(done.out.status, "arrived", JSON.stringify(done.out));
  assert.equal(done.out.data.arrived, true);
  assert.equal(done.out.data.baseTxHash, "0xbasehash");
  assert.equal(signs(late) + signs(done), 0);
  assert.equal(submits(late) + submits(done), 0);
  assert.equal(count(late, (c) => c.path === "/withdraw") + count(done, (c) => c.path === "/withdraw"), 0);
  noSecrets(done.stdout);
});

test("withdraw: the bridge's FAILED is BRIDGE_FAILED with the support link", () => {
  const r = run("withdraw.mjs", WD, wdState({ status: "FAILED" }));
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "BRIDGE_FAILED");
  assert.deepEqual(r.out.data.bridge, { address: B1, status: "FAILED" });
  assert.equal(r.out.data.support, pm.BRIDGE_SUPPORT);
  noSecrets(r.stdout);
});

test("withdraw: USDC landing on Base counts as arrived when the bridge row is not seen yet", () => {
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir);
  const r = run("withdraw.mjs", WD, wdState({ baseWords: [1_000_000, 10_800_000] }), dir);
  assert.equal(r.out.status, "arrived", JSON.stringify(r.out));
  assert.equal(r.out.data.receivedUsd, 9.8);
});

test("withdraw: unrelated USDC that lands during the card wait, or a jump that is not this amount, is NOT arrived", () => {
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card", base: 0 }), dir);
  const r = run("withdraw.mjs", WD, wdState({ baseWords: [20_000_000] }), dir);
  assert.equal(r.out.status, "on_the_way", JSON.stringify(r.out));
  assert.equal(r.out.data.arrived, false);

  const dir2 = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir2);
  const jump = run("withdraw.mjs", WD, wdState({ baseWords: [0, 25_000_000] }), dir2);
  assert.equal(jump.out.status, "on_the_way", JSON.stringify(jump.out));
});

test("withdraw: an older same-amount COMPLETED or FAILED row at the bridge address is never this withdraw's result", () => {
  for (const status of ["COMPLETED", "FAILED"]) {
    const rows = [{ fromAmountBaseUnit: "10000000", toChainId: "8453", status, txHash: "0xold", createdTimeMs: Date.now() - 86_400_000 }];
    const r = run("withdraw.mjs", ["--amount", "10", "--idempotency-key", `e2e-wd-old-${status}`], wdState({ rows }));
    assert.equal(r.out.ok, true, JSON.stringify(r.out));
    assert.equal(r.out.status, "on_the_way", status);
    assert.equal(r.out.data.arrived, false);
    assert.equal(r.out.data.bridge.status, "not_seen");
  }
});

test("withdraw --all above $10,000 takes $10,000 and says the rest stays, for a NEW key", () => {
  const r = run("withdraw.mjs", ["--all", "--idempotency-key", "e2e-wd-big"], wdState({ signMode: "card", cash: 12_000_500_000 }));
  assert.equal(r.out.status, "pending_owner_signature", JSON.stringify(r.out));
  assert.equal(r.out.data.amountUsd, 10000);
  assert.equal(r.out.data.restUsd, 2000.5);
  assert.match(r.out.data.next, /stays on Polymarket/);
  assert.match(r.out.data.next, /NEW --idempotency-key/);
});

test("withdraw: a bridge address that is one of our own is BRIDGE_UNTRUSTED, nothing signed", () => {
  const r = run("withdraw.mjs", WD, wdState({ bridge: owner }));
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "BRIDGE_UNTRUSTED");
  assert.equal(signs(r) + submits(r), 0);
});

test("withdraw: a bridge address that changed before submit sends nothing and never re-signs", () => {
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir);
  const r = run("withdraw.mjs", WD, wdState({ bridge: B2 }), dir);
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "BRIDGE_ADDRESS_CHANGED");
  assert.equal(r.out.data.state, "dead");
  assert.equal(submits(r), 0);
  const again = run("withdraw.mjs", WD, wdState(), dir);
  assert.equal(again.out.error.code, "BRIDGE_ADDRESS_CHANGED");
  assert.equal(signs(again) + submits(again), 0);
});

test("bet: under $1 is refused before any call and never raised to $1", () => {
  const r = run("bet.mjs", ["--token", TOKEN, "--usd", "0.5", "--idempotency-key", "e2e-bet-small"], scenario());
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "AMOUNT_BELOW_MINIMUM");
  assert.equal(r.out.data.minUsd, 1);
  assert.equal(r.out.data.askedUsd, 0.5);
  assert.equal(r.calls.length, 0);
});

test("withdraw: under $3 is refused and a different amount on the same key is KEY_REUSED", () => {
  const small = run("withdraw.mjs", ["--amount", "2.5", "--idempotency-key", "e2e-wd-small"], wdState());
  assert.equal(small.out.error.code, "AMOUNT_BELOW_MINIMUM");
  assert.equal(count(small, (c) => c.path === "/withdraw") + signs(small), 0);
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir);
  const other = run("withdraw.mjs", ["--amount", "12", "--idempotency-key", "e2e-wd-1"], wdState(), dir);
  assert.equal(other.out.error.code, "KEY_REUSED");
  assert.equal(signs(other) + submits(other), 0);
});

test("withdraw: the server's bridge-down refusal is BRIDGE_UNAVAILABLE and the same key may retry", () => {
  const r = run("withdraw.mjs", WD, wdState({ signMode: "refuse" }));
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "BRIDGE_UNAVAILABLE");
  assert.match(r.out.error.hint, /SAME command/);
  assert.equal(submits(r), 0);
});

test("a finished money action refreshes the Platforms tab, a waiting card does not", () => {
  assert.equal(wantsPlatformSync({ ok: true, status: "done" }), true);
  assert.equal(wantsPlatformSync({ ok: true, status: "on_the_way" }), true);
  assert.equal(wantsPlatformSync({ ok: true, status: "pending_owner_signature" }), false);
  assert.equal(wantsPlatformSync({ ok: true, status: "deposit_card" }), false);
  assert.equal(wantsPlatformSync({ ok: false, status: "error" }), false);
});

test("the Platforms refresh runs detached after a delay and never throws", () => {
  const calls = [];
  const child = { on: () => child, unref: () => calls.push("unref") };
  const ok = schedulePlatformSync({ delayS: 15, spawnFn: (bin, args, opts) => (calls.push([bin, args, opts]), child) });
  assert.equal(ok, true);
  assert.deepEqual(calls[0], ["sh", ["-c", "sleep 15; bevo-platforms sync; sleep 105; exec bevo-platforms sync"], { detached: true, stdio: "ignore" }]);
  assert.equal(calls[1], "unref");
  assert.equal(schedulePlatformSync({ spawnFn: () => { throw new Error("no sh"); } }), false);
});

test("bet, sell, claim, deposit and withdraw ask for the refresh; reads do not", () => {
  for (const name of ["bet", "sell", "claim", "deposit", "withdraw"]) {
    assert.match(readFileSync(join(ROOT, "scripts", `${name}.mjs`), "utf8"), /\{ syncPlatforms: true \}\);\s*$/);
  }
  for (const name of ["portfolio", "status", "account", "markets"]) {
    assert.doesNotMatch(readFileSync(join(ROOT, "scripts", `${name}.mjs`), "utf8"), /syncPlatforms/);
  }
});

test("--round names the live rolling round and the next one, not a round listed hours ahead", () => {
  const now = Date.UTC(2026, 11, 10, 6, 18, 20);
  const [live, next] = pm.roundSlugs("BTC-15m", now);
  assert.equal(live.slug, "btc-updown-15m-1796883300");
  assert.equal(next.slug, "btc-updown-15m-1796884200");
  assert.ok(live.startsAt * 1000 <= now && now < live.endsAt * 1000);
  assert.equal(pm.roundSlugs("eth-1h", now)[0].slug, "eth-updown-1h-1796882400");
  assert.equal(pm.roundSlugs("sol-5m", now)[0].slug, "sol-updown-5m-1796883300");
  for (const bad of ["btc-4h", "doge-15m", "btc", ""]) assert.throws(() => pm.roundSlugs(bad, now), /--round/);
});

test("a Butler turn never runs setup or deposit for a duty's wallet; only the duty itself does", () => {
  for (const [script, args] of [
    ["setup.mjs", ["--idempotency-key", "pm-setup-1210-0405"]],
    ["deposit.mjs", ["--amount", "5", "--idempotency-key", "pm-dep-1210-0405"]],
  ]) {
    const r = run(script, args, { ...scenario(), walletScope: "duty" });
    assert.equal(r.out.error.code, "DUTY_RUNS_ITSELF", `${script}: ${JSON.stringify(r.out)}`);
    assert.equal(r.calls.filter((c) => c.kind === "sign" || c.path).length, 0, script);
  }
  const duty = run("setup.mjs", ["--idempotency-key", "polymarket-setup:d1"], { ...scenario(), walletScope: "duty" }, undefined, { BEVO_SERVICE_ID: "d1" });
  assert.notEqual(duty.out.error?.code, "DUTY_RUNS_ITSELF", JSON.stringify(duty.out));
});

test("an expired or replaced setup card ends its Batch, so the next run files ONE new card; a declined one is still refused", async () => {
  const { runBatch } = await import("../scripts/lib/batch.mjs");
  process.env.HOME = mkdtempSync(join(tmpdir(), "pm-dead-card-"));
  const owner = privateKeyToAccount(OWNER_KEY);
  const net = fakeNetForNonce(owner.address);
  const base = { signerMod: null, net, relayer: { apiKey: "k", address: owner.address }, owner: owner.address, wallet: pm.depositWalletOf(owner.address), kind: "sessionKey", calls: pm.autoRedeemCalls(), metadata: "m" };
  const failWith = (code) => async () => {
    throw Object.assign(new Error(`the owner's card ended ${code}`), { code: `approval_${code}` });
  };
  for (const code of ["expired", "superseded"]) {
    const rec = await runBatch({ ...base, key: `s:session:1:${code}`, sign: failWith(code), refileDeadCard: true });
    assert.equal(rec.state, "dead", code);
  }
  await assert.rejects(runBatch({ ...base, key: "s:session:1:kept", sign: failWith("expired") }), (e) => e.code === "approval_expired");
  await assert.rejects(runBatch({ ...base, key: "s:session:1:no", sign: failWith("rejected"), refileDeadCard: true }), (e) => e.code === "approval_rejected");
  const declined = await runBatch({ ...base, key: "s:session:1:no", sign: failWith("rejected"), refileDeadCard: true });
  assert.equal(declined.state, "dead");
});

function fakeNetForNonce(address) {
  const calls = [];
  const respond = async (url) => {
    calls.push(String(url));
    if (String(url).includes("/v1/account/transactions/params")) return new Response(JSON.stringify({ address, nonce: "3" }), { status: 200, headers: { "content-type": "application/json" } });
    return new Response("{}", { status: 404, headers: { "content-type": "application/json" } });
  };
  return { calls, proxy: true, venueFetch: respond };
}

test("one setup per wallet files cards: a second key waits while the first one's card is open, then takes over", async () => {
  const { claimSetupLock, releaseSetupLock, SETUP_LOCK_MS } = await import("../scripts/lib/vault.mjs");
  let stored = JSON.stringify({ relayer: { apiKey: "k", address: owner } });
  let writes = 0;
  const signerMod = {
    venueCredentialName: (l, w) => `${l}.${w.toLowerCase()}`,
    updateSecret: async (_name, fn) => {
      const next = fn(stored);
      if (next !== undefined) stored = next;
      writes += next !== undefined ? 1 : 0;
    },
  };
  const t0 = Date.UTC(2026, 11, 10, 4, 6, 0);
  assert.deepEqual(await claimSetupLock(signerMod, owner, "polymarket-setup:d1", t0), { held: false, by: null });
  assert.deepEqual(await claimSetupLock(signerMod, owner, "pm-setup-1210-0405", t0 + 8_000), { held: true, by: "polymarket-setup:d1" });
  assert.equal((await claimSetupLock(signerMod, owner, "polymarket-setup:d1", t0 + 60_000)).held, false);
  assert.equal((await claimSetupLock(signerMod, owner, "pm-setup-1210-0408", t0 + 60_000 + SETUP_LOCK_MS - 1)).held, true);
  assert.equal((await claimSetupLock(signerMod, owner, "pm-setup-1210-0440", t0 + 60_000 + SETUP_LOCK_MS)).held, false);
  const before = writes;
  await releaseSetupLock(signerMod, owner, "polymarket-setup:d1");
  assert.equal(writes, before, "releasing someone else's lock writes nothing");
  assert.equal(JSON.parse(stored).setupLock.key, "pm-setup-1210-0440");
  await releaseSetupLock(signerMod, owner, "pm-setup-1210-0440");
  assert.deepEqual(JSON.parse(stored), { relayer: { apiKey: "k", address: owner } });
  await claimSetupLock(signerMod, owner, "clock-ahead", t0 + 10 * SETUP_LOCK_MS);
  assert.equal((await claimSetupLock(signerMod, owner, "other", t0)).held, false, "a lock dated in the future does not hold");
  const refused = { venueCredentialName: signerMod.venueCredentialName, updateSecret: async () => { throw Object.assign(new Error("no"), { code: "forbidden" }); } };
  assert.deepEqual(await claimSetupLock(refused, owner, "polymarket-setup:d1", t0), { held: false, by: null });
});

test("the deposit card names Polymarket and the amount", () => {
  const state = scenario({ baseWords: [10_000_000], routes: [...scenario().routes, { kind: "direct", path: "/deposit", status: 201, json: { address: { evm: "0x23566f8b2E82aDfCf01846E54899d110e97AC053" } } }] });
  const r = run("deposit.mjs", ["--amount", "3", "--idempotency-key", "pm-dep-1210-1200"], state);
  const send = r.calls.find((c) => c.kind === "send");
  assert.ok(send, JSON.stringify(r.out));
  assert.equal(send.purpose, "Deposit $3 USDC to your Polymarket account");
});

function setupState({ approvalsDone = false, session = false, signMode = "sign", refuseCode = "SIGN_TYPE_REFUSED" } = {}) {
  const vaultItem = {
    agent_key: { secret: SESSION_KEY, address: session ? undefined : privateKeyToAccount(SESSION_KEY).address },
    relayer: { apiKey: SECRETS.relayerKey, address: owner },
  };
  if (session) {
    vaultItem.clob = { apiKey: "clob-key-id", secret: SECRETS.clobSecret, passphrase: SECRETS.clobPassphrase, address: privateKeyToAccount(SESSION_KEY).address };
    vaultItem.session = { address: privateKeyToAccount(SESSION_KEY).address, validUntil: Math.floor(Date.now() / 1000) + 5 * 86400, scopes: ["CLOB"] };
  }
  return {
    owner,
    ownerKey: OWNER_KEY,
    signMode,
    refuseCode,
    approvalsDone,
    rpcWord: 0,
    exitCountry: "MY",
    vault: { [`polymarket.${owner.toLowerCase()}`]: vaultItem },
    routes: [
      { kind: "proxy", path: "/api/geoblock", json: { blocked: false, country: "MY", region: "14" } },
      { kind: "direct", path: "/deployed", json: { deployed: true } },
      { kind: "direct", path: "/v1/account/transactions/params", json: { address: owner, nonce: "3" } },
      { kind: "proxy", path: "/submit", json: { state: "STATE_NEW", transactionID: "tx-1" } },
      { kind: "proxy", path: "/v1/session-signers/authorizations", status: 201, json: { status: "STATE_NEW", transactionId: "tx-2" } },
      { kind: "direct", path: "/v1/account/transactions/tx-", json: { transaction_id: "tx-1", state: "STATE_CONFIRMED", transaction_hash: `0x${"ab".repeat(32)}` } },
      { kind: "proxy", path: "/auth/api-key", json: { apiKey: "k", secret: "s", passphrase: "p" } },
    ],
  };
}

const SETUP_ARGS = ["--idempotency-key", "pm-setup-1210-0900"];

test("setupPlan: the five outcomes", () => {
  const missing = { erc20: pm.REQUIRED_ERC20_APPROVALS, erc1155: pm.REQUIRED_ERC1155_APPROVALS };
  const todo = { approvalsOk: false, missing, autoClaim: false, autoMissing: pm.AUTO_REDEEM_APPROVALS };
  const approvalsDone = { approvalsOk: true, missing: { erc20: [], erc1155: [] }, autoClaim: false, autoMissing: pm.AUTO_REDEEM_APPROVALS };
  const all = { approvalsOk: true, missing: { erc20: [], erc1155: [] }, autoClaim: true, autoMissing: [] };
  const setup = pm.setupPlan(todo, { autoClaim: true, cardFree: false });
  assert.equal(setup.kind, "setup");
  assert.equal(setup.calls.length, 18);
  assert.deepEqual(setup.calls.slice(0, 17), pm.approvalsCalls());
  assert.deepEqual(setup.calls[17], pm.autoRedeemCalls()[0]);
  assert.equal(pm.setupPlan(todo, { autoClaim: false, cardFree: false }).kind, "approvals");
  assert.equal(pm.setupPlan({ ...todo, autoClaim: true, autoMissing: [] }, { autoClaim: true, cardFree: false }).kind, "approvals");
  assert.deepEqual(pm.setupPlan(approvalsDone, { autoClaim: true, cardFree: true }), { kind: "autoRedeem", calls: pm.autoRedeemCalls() });
  assert.deepEqual(pm.setupPlan(approvalsDone, { autoClaim: true, cardFree: false }), { kind: "note" });
  assert.deepEqual(pm.setupPlan(approvalsDone, { autoClaim: false, cardFree: true }), { kind: "skip" });
  assert.deepEqual(pm.setupPlan(all, { autoClaim: true, cardFree: false }), { kind: "skip" });
  const some = pm.setupPlan({ ...todo, missing: { erc20: [], erc1155: [pm.REQUIRED_ERC1155_APPROVALS[0]] }, autoMissing: [pm.AUTO_REDEEM_APPROVALS[0]] }, { autoClaim: true, cardFree: false });
  assert.equal(some.calls.length, 2);
  const dup = new Set(pm.setupCalls().map((c) => `${c.target}:${c.data}`));
  assert.equal(dup.size, 18);
});

test("setup on the main wallet: a new account signs ONE setup Batch and the trading key; a renewal signs one", () => {
  const fresh = run("setup.mjs", SETUP_ARGS, setupState());
  assert.equal(fresh.out.ok, true, JSON.stringify(fresh.out));
  assert.equal(fresh.out.status, "ready");
  assert.deepEqual(fresh.out.data.done, ["approvals", "session_key", "trading_login"]);
  assert.equal(signs(fresh), 2);
  assert.equal(submits(fresh), 1);
  assert.equal(count(fresh, (c) => c.path === "/v1/session-signers/authorizations"), 1);

  const renewal = run("setup.mjs", ["--idempotency-key", "pm-setup-1210-0901"], setupState({ approvalsDone: true, session: true }));
  assert.equal(renewal.out.ok, true, JSON.stringify(renewal.out));
  assert.deepEqual(renewal.out.data.done, ["session_key"]);
  assert.equal(signs(renewal), 1);
  assert.equal(submits(renewal), 0);

  const off = run("setup.mjs", ["--idempotency-key", "pm-setup-1210-0902", "--auto-claim", "off"], setupState());
  assert.equal(off.out.data.autoClaim, false);
  assert.equal(signs(off), 2);
});

test("setup: approvals done and auto-claim missing on the main wallet files no card for it and says so", () => {
  const r = run("setup.mjs", ["--idempotency-key", "pm-setup-1210-0903"], { ...setupState({ approvalsDone: true, session: true }), autoMissing: true });
  assert.equal(r.out.ok, true, JSON.stringify(r.out));
  assert.deepEqual(r.out.data.notes, ["Auto-claim is off: claim.mjs --auto-claim on turns it on (one card)."]);
  assert.equal(r.out.data.autoClaim, false);
  assert.equal(signs(r), 1);
});

test("setup: a server that refuses to sign the setup Batch ends it dead and the next runs use the split path", () => {
  const dir = mkdtempSync(join(tmpdir(), "pm-split-"));
  const first = run("setup.mjs", SETUP_ARGS, setupState({ signMode: "refuse" }), dir);
  assert.equal(first.out.ok, false);
  assert.equal(first.out.error.code, "SIGN_TYPE_REFUSED");
  assert.equal(signs(first), 2);
  const second = run("setup.mjs", SETUP_ARGS, setupState({ signMode: "card" }), dir);
  assert.equal(second.out.status, "pending_owner_signature", JSON.stringify(second.out));
  assert.equal(signs(second), 1);
  assert.equal(count(second, (c) => c.path === "/submit"), 0);
  const cache = join(dir, ".cache");
  const [skill] = readdirSync(cache);
  const progress = JSON.parse(readFileSync(join(cache, skill, "setup", "pm-setup-1210-0900.json"), "utf8"));
  assert.equal(progress.splitSetup, true);
  const dead = JSON.parse(readFileSync(join(cache, skill, "batches", "pm-setup-1210-0900_setup_1.json"), "utf8"));
  assert.equal(dead.state, "dead");
  assert.equal(JSON.parse(readFileSync(join(cache, skill, "batches", "pm-setup-1210-0900_approvals_1.json"), "utf8")).kind, "approvals");
});

const BLOCKED_LOCAL = (moneyOutFallback = true) => ({ kind: "proxy", path: "/api/geoblock", proxyError: { code: "proxy_venue_blocked_locally", details: { country: "ES", moneyOutFallback } } });
const withBlockedGeo = (state, moneyOutFallback = true) => {
  state.routes = [BLOCKED_LOCAL(moneyOutFallback), ...state.routes.filter((r) => r.path !== "/api/geoblock")];
  return state;
};

test("blocked locally: bet, sell and deposit fail closed with no order, no bridge call and no card", () => {
  const dep = scenario({ baseWords: [10_000_000], routes: [...scenario().routes, { kind: "direct", path: "/deposit", status: 201, json: { address: { evm: "0x23566f8b2E82aDfCf01846E54899d110e97AC053" } } }] });
  const cases = [
    ["bet.mjs", ["--token", TOKEN, "--usd", "2", "--idempotency-key", "e2e-bl-bet"], scenario()],
    ["sell.mjs", ["--token", TOKEN, "--all", "--idempotency-key", "e2e-bl-sell"], scenario()],
    ["deposit.mjs", ["--amount", "3", "--idempotency-key", "e2e-bl-dep"], dep],
  ];
  for (const [script, args, state] of cases) {
    for (const flag of [true, false]) {
      const r = run(script, args, withBlockedGeo(JSON.parse(JSON.stringify(state)), flag));
      assert.equal(r.out.ok, false, script);
      assert.equal(r.out.error.code, "VENUE_BLOCKED_LOCALLY", `${script} ${JSON.stringify(r.out)}`);
      assert.equal(r.out.data.sent, false);
      assert.equal(r.out.data.moneyOut, flag);
      assert.ok(!r.calls.some((c) => c.path === "/order" || c.path === "/book" || c.path === "/deposit" || c.path === "/withdraw" || c.kind === "send" || c.kind === "sign"), script);
      noSecrets(r.stdout);
    }
  }
});

test("blocked locally: status keeps reading cash and points to setup or withdraw", () => {
  const statusState = (extra = {}) => scenario({ rpcWord: 7_000_000, approvalsDone: true, routes: [...scenario().routes, { kind: "direct", path: "/deployed", json: { deployed: true } }], ...extra });
  const ready = run("status.mjs", [], withBlockedGeo(statusState(), true));
  assert.equal(ready.out.ok, true, JSON.stringify(ready.out));
  assert.equal(ready.out.status, "blocked_locally");
  assert.equal(ready.out.data.cashUsd, 7);
  assert.equal(ready.out.data.next.step, "withdraw");
  assert.equal(ready.out.data.next.moneyOut, true);
  assert.ok(!ready.calls.some((c) => c.path.startsWith("/v1/session-signers")));
  const noKey = statusState();
  delete noKey.vault[`polymarket.${OWNER.toLowerCase()}`].relayer;
  const needs = run("status.mjs", [], withBlockedGeo(noKey, true));
  assert.equal(needs.out.status, "blocked_locally");
  assert.equal(needs.out.data.next.step, "setup");
  const closed = run("status.mjs", [], withBlockedGeo(statusState(), false));
  assert.equal(closed.out.status, "blocked_locally");
  assert.equal(closed.out.data.cashUsd, 7);
  assert.equal(closed.out.data.next.moneyOut, false);
  assert.equal(closed.out.data.next.step, null);
});

test("blocked locally: setup with money-out files only the relayer key and the deploy", () => {
  const state = withBlockedGeo(setupState({ session: false }), true);
  state.routes.find((r) => r.path === "/deployed").json = { deployed: false };
  const r = run("setup.mjs", SETUP_ARGS, state);
  assert.equal(r.out.ok, true, JSON.stringify(r.out));
  assert.ok(["ready_money_out", "in_progress"].includes(r.out.status), JSON.stringify(r.out));
  assert.ok(!r.calls.some((c) => c.kind === "send" || c.path === "/v1/session-signers/authorizations" || c.path === "/auth/api-key" || c.host === "clob.polymarket.com"));
  noSecrets(r.stdout);
});

test("blocked locally: setup with money-out on a deployed account returns ready_money_out and signs nothing", () => {
  const r = run("setup.mjs", SETUP_ARGS, withBlockedGeo(setupState(), true));
  assert.equal(r.out.ok, true, JSON.stringify(r.out));
  assert.equal(r.out.status, "ready_money_out");
  assert.match(r.out.data.next, /withdraw\.mjs or claim\.mjs/);
  assert.equal(signs(r), 0);
  assert.equal(submits(r), 0);
  assert.equal(count(r, (c) => c.path === "/v1/session-signers/authorizations"), 0);
  assert.equal(count(r, (c) => c.path === "/auth/api-key"), 0);
});

test("blocked locally: setup without the money-out fallback rethrows", () => {
  const r = run("setup.mjs", SETUP_ARGS, withBlockedGeo(setupState(), false));
  assert.equal(r.out.ok, false);
  assert.equal(r.out.error.code, "VENUE_BLOCKED_LOCALLY");
  assert.equal(r.out.data.moneyOut, false);
  assert.equal(signs(r), 0);
  assert.equal(submits(r), 0);
});

test("blocked locally: withdraw and claim answer VENUE_BLOCKED_LOCALLY with sent false when /submit is blocked", () => {
  const blockSubmit = (state) => {
    state.routes = state.routes.map((r) => (r.path === "/submit" ? { kind: "proxy", path: "/submit", proxyError: { code: "proxy_venue_blocked_locally", details: { country: "ES", moneyOutFallback: false } } } : r));
    return state;
  };
  const wd = run("withdraw.mjs", WD, blockSubmit(wdState()));
  assert.equal(wd.out.ok, false, JSON.stringify(wd.out));
  assert.equal(wd.out.error.code, "VENUE_BLOCKED_LOCALLY");
  assert.equal(wd.out.data.sent, false);
  const claimState = blockSubmit(setupState({ approvalsDone: true }));
  claimState.autoMissing = true;
  claimState.fastClock = true;
  const cl = run("claim.mjs", ["--auto-claim", "on", "--idempotency-key", "e2e-bl-claim"], claimState);
  assert.equal(cl.out.ok, false, JSON.stringify(cl.out));
  assert.equal(cl.out.error.code, "VENUE_BLOCKED_LOCALLY");
  assert.equal(cl.out.data.sent, false);
});

test("SKILL.md names every scripts/*.mjs the way the link installer reads it", () => {
  const re = /(?<![\w./~$-])(?:(?:~|\$HOME)\/skills\/[a-z0-9-]+\/|skills\/[a-z0-9-]+\/)?(references\/[\w./-]+\.md|scripts\/[\w./-]+\.(?:md|py|mjs))\b/g;
  const named = new Set([...readFileSync(join(ROOT, "SKILL.md"), "utf8").matchAll(re)].map((m) => m[1]));
  const onDisk = readdirSync(join(ROOT, "scripts")).filter((f) => f.endsWith(".mjs")).map((f) => `scripts/${f}`);
  assert.equal(onDisk.length, 13);
  assert.deepEqual(onDisk.filter((f) => !named.has(f)), []);
});

test("SKILL.md stays inside the hub's limits: body at most 12,000 characters, at most 50 files", () => {
  const body = readFileSync(join(ROOT, "SKILL.md"), "utf8").split("---").slice(2).join("---");
  assert.ok(body.length <= 12_000, `SKILL.md body is ${body.length} characters`);
  const files = spawnSync("git", ["-C", ROOT, "ls-files"], { encoding: "utf8" }).stdout.trim().split("\n");
  assert.ok(files.length <= 50, `${files.length} files`);
});

const POLYGON_HASH = `0x${"ab".repeat(32)}`;

function fakeActivity(body) {
  const bin = mkdtempSync(join(tmpdir(), "pm-bin-"));
  const argvFile = join(bin, "argv.json");
  const file = join(bin, "bevo-activity");
  writeFileSync(file, `#!/bin/sh\nnode -e 'require("fs").writeFileSync(process.argv[1], JSON.stringify(process.argv.slice(2)))' "${argvFile}" "$@"\n${body}\n`);
  chmodSync(file, 0o755);
  return { bin, argv: () => JSON.parse(readFileSync(argvFile, "utf8")) };
}

const withPath = (fake) => ({ PATH: `${fake.bin}:${process.env.PATH}` });
const ENABLED = `echo '{"ok":true,"enabled":true,"activityId":"act-1","ref":"r","state":"active","stages":[],"watch":{"pid":4242,"log":"/tmp/l","next":"Call follow_up with pid 4242 and do what it says."}}'`;

test("withdraw live activity: a fake bevo-activity adds the watch line and activityId to on_the_way and in_progress", () => {
  const fake = fakeActivity(ENABLED);
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir);
  const sent = run("withdraw.mjs", WD, wdState({ status: "PROCESSING" }), dir, withPath(fake));
  assert.equal(sent.out.status, "on_the_way", JSON.stringify(sent.out));
  assert.equal(sent.out.data.next, "It left Polymarket and is on its way. It has NOT arrived. Call follow_up with pid 4242 and do what it says.");
  assert.doesNotMatch(sent.out.data.next, /again/);
  assert.deepEqual(sent.out.data.liveActivity, { activityId: "act-1" });
  const argv = fake.argv();
  assert.equal(argv[0], "start");
  assert.equal(argv[argv.indexOf("--ref") + 1], "pm:e2e-wd-1:withdraw");
  assert.deepEqual(JSON.parse(argv[argv.indexOf("--spec") + 1]), {
    title: { key: "withdraw", venue: "Polymarket" },
    stages: [{ key: "withdraw", venue: "Polymarket" }, { key: "bridge", chain: "Base" }],
    expectMinutes: 10,
    amount: { amount: "10", symbol: "USDC" },
    sourceLabel: "Polymarket",
    route: { from: "Polymarket", to: "Your wallet on Base" },
  });
  assert.ok(argv.includes("--watch"));
  assert.equal(argv[argv.indexOf("--every") + 1], "20");
  assert.equal(argv[argv.indexOf("--deadline-min") + 1], "45");
  const tail = argv.slice(argv.indexOf("--") + 1);
  assert.equal(tail[0], "node");
  assert.ok(tail[1].endsWith("/scripts/withdraw.mjs"));
  assert.deepEqual(tail.slice(2), ["--check", "--idempotency-key", "e2e-wd-1"]);

  const dir2 = mkdtempSync(join(tmpdir(), "pm-wd-"));
  const pending = run("withdraw.mjs", ["--amount", "10", "--idempotency-key", "e2e-wd-2"], wdState({ relayerState: "STATE_NEW" }), dir2, withPath(fake));
  assert.equal(pending.out.status, "in_progress", JSON.stringify(pending.out));
  assert.match(pending.out.data.next, /Call follow_up with pid 4242/);
  assert.doesNotMatch(pending.out.data.next, /again|same command/i);
  assert.equal(pending.out.data.next, "Polymarket's relayer has the withdraw but has not confirmed it. Nothing has arrived. Call follow_up with pid 4242 and do what it says.");
  assert.deepEqual(pending.out.data.liveActivity, { activityId: "act-1" });
});

test("withdraw live activity: no helper, a failing helper, a flag-off helper or bad JSON leave the answer exactly as before", () => {
  const plain = run("withdraw.mjs", WD, wdState({ status: "PROCESSING" }));
  assert.equal(plain.out.data.liveActivity, undefined);
  for (const body of ["exit 3", `echo '{"ok":true,"enabled":false,"activityId":null}'`, "echo not-json", `echo '{"ok":true,"enabled":true,"activityId":"a"}'`, `echo '{"ok":false,"code":"x"}'; exit 1`]) {
    const fake = fakeActivity(body);
    const r = run("withdraw.mjs", WD, wdState({ status: "PROCESSING" }), mkdtempSync(join(tmpdir(), "pm-wd-")), withPath(fake));
    assert.equal(r.stdout, plain.stdout, body);
    assert.equal(r.code, plain.code);
  }
});

test("withdraw live activity: not started for arrived, a card, or a duty wallet", () => {
  const fake = fakeActivity(ENABLED);
  const done = run("withdraw.mjs", WD, wdState({ status: "COMPLETED" }), mkdtempSync(join(tmpdir(), "pm-wd-")), withPath(fake));
  assert.equal(done.out.status, "arrived");
  assert.equal(done.out.data.liveActivity, undefined);
  const card = run("withdraw.mjs", WD, wdState({ signMode: "card" }), mkdtempSync(join(tmpdir(), "pm-wd-")), withPath(fake));
  assert.equal(card.out.status, "pending_owner_signature");
  assert.equal(card.out.data.liveActivity, undefined);
  const duty = run("withdraw.mjs", WD, wdState({ status: "PROCESSING", walletScope: "duty" }), mkdtempSync(join(tmpdir(), "pm-wd-")), withPath(fake));
  assert.equal(duty.out.status, "on_the_way", JSON.stringify(duty.out));
  assert.equal(duty.out.data.liveActivity, undefined);
});

function filed(relayerState, extra = {}) {
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir);
  const first = run("withdraw.mjs", WD, wdState({ relayerState, ...extra }), dir);
  return { dir, first };
}

const CHECK = ["--check", "--idempotency-key", "e2e-wd-1"];

function assertReadOnly(r) {
  assert.equal(signs(r), 0);
  assert.equal(submits(r), 0);
  assert.equal(count(r, (c) => c.path === "/withdraw" || c.kind === "vault-write" || c.kind === "send"), 0);
}

test("withdraw --check: relayer pending is stage 0 active, nothing signed or sent", () => {
  const { dir } = filed("STATE_NEW");
  const r = run("withdraw.mjs", CHECK, wdState({ relayerState: "STATE_NEW" }), dir);
  assert.equal(r.code, 0, r.stdout);
  assert.deepEqual(r.out.updates, [{ stage: { index: 0, state: "active" } }]);
  assert.equal(r.out.final, false);
  assert.ok(Date.parse(r.out.expectBy) > Date.now());
  assertReadOnly(r);
});

test("withdraw --check: relayer confirmed is stage 0 done and stage 1 waiting with the Polygon tx", () => {
  const { dir } = filed("STATE_CONFIRMED", { status: "PROCESSING" });
  const r = run("withdraw.mjs", CHECK, wdState({ status: "PROCESSING" }), dir);
  assert.equal(r.code, 0, r.stdout);
  assert.deepEqual(r.out.updates, [{ stage: { index: 0, state: "done" } }, { stage: { index: 1, state: "waiting", tx: { hash: POLYGON_HASH, chainId: 137 } } }]);
  assert.equal(r.out.final, false);
  const again = run("withdraw.mjs", CHECK, wdState({ status: "PROCESSING" }), dir);
  assert.deepEqual(again.out.updates, r.out.updates);
  assertReadOnly(r);
});

test("withdraw --check: bridge COMPLETED finishes stage 1 with what landed", () => {
  const { dir } = filed("STATE_CONFIRMED", { status: "PROCESSING", baseWords: [1_000_000] });
  const baseHash = `0x${"cd".repeat(32)}`;
  const rows = [{ fromAmountBaseUnit: "10000000", toChainId: "8453", status: "COMPLETED", createdTimeMs: Date.now(), txHash: baseHash }];
  const r = run("withdraw.mjs", CHECK, wdState({ rows, baseWords: [10_900_000] }), dir);
  assert.equal(r.code, 0, r.stdout);
  assert.equal(r.out.final, true);
  assert.deepEqual(r.out.updates[0], { stage: { index: 0, state: "done" } });
  assert.deepEqual(r.out.updates[1], { stage: { index: 1, state: "done", tx: { hash: baseHash, chainId: 8453 } }, received: { amount: "9.9", symbol: "USDC" } });
  assertReadOnly(r);
});

test("withdraw --check: USDC landing on Base finishes stage 1 even before the bridge row shows", () => {
  const { dir } = filed("STATE_CONFIRMED", { status: "PROCESSING", baseWords: [1_000_000] });
  const r = run("withdraw.mjs", CHECK, wdState({ baseWords: [10_900_000] }), dir);
  assert.equal(r.out.final, true);
  assert.equal(r.out.updates[1].stage.state, "done");
  assert.deepEqual(r.out.updates[1].received, { amount: "9.9", symbol: "USDC" });
  assertReadOnly(r);
});

test("withdraw --check: bridge FAILED fails stage 1 with the money in transit", () => {
  const { dir } = filed("STATE_CONFIRMED", { status: "PROCESSING" });
  const r = run("withdraw.mjs", CHECK, wdState({ status: "FAILED" }), dir);
  assert.equal(r.code, 0, r.stdout);
  assert.equal(r.out.final, true);
  assert.deepEqual(r.out.updates[0], { stage: { index: 0, state: "done" } });
  const u = r.out.updates[1];
  assert.deepEqual(u.stage, { index: 1, state: "failed" });
  assert.equal(u.failure.moneyAt, "inTransit");
  assert.equal(u.failure.reasonCode, "bridgeFailed");
  assert.deepEqual(u.failure.amount, { amount: "10", symbol: "USDC" });
  assert.ok(u.failure.reason.includes(pm.BRIDGE_SUPPORT));
  assertReadOnly(r);
});

test("withdraw --check: a batch the relayer failed leaves the cash on Polymarket", () => {
  const { dir, first } = filed("STATE_FAILED");
  assert.equal(first.out.ok, false);
  const r = run("withdraw.mjs", CHECK, wdState({ relayerState: "STATE_FAILED" }), dir);
  assert.equal(r.code, 0, r.stdout);
  assert.equal(r.out.final, true);
  assert.equal(r.out.updates.length, 1);
  assert.deepEqual(r.out.updates[0].stage, { index: 0, state: "failed" });
  assert.equal(r.out.updates[0].failure.moneyAt, "source");
  assert.equal(r.out.updates[0].failure.moneyAtLabel, "Polymarket");
  assertReadOnly(r);
});

test("withdraw --check: unreadable exits non-zero, except the last run prints what is known and never invents a failure", () => {
  const empty = mkdtempSync(join(tmpdir(), "pm-wd-"));
  const none = run("withdraw.mjs", CHECK, wdState(), empty);
  assert.notEqual(none.code, 0);
  const last = run("withdraw.mjs", CHECK, wdState(), mkdtempSync(join(tmpdir(), "pm-wd-")), { BEVO_ACTIVITY_LAST: "1" });
  assert.equal(last.code, 0, last.stdout);
  assert.deepEqual(last.out, { ok: true, updates: [], expectBy: null, final: false });
  const { dir } = filed("STATE_NEW");
  const down = wdState({ relayerState: "STATE_NEW" });
  down.routes = down.routes.filter((r) => !r.path.startsWith("/v1/account/transactions/tx-1"));
  const miss = run("withdraw.mjs", CHECK, down, dir);
  assert.notEqual(miss.code, 0);
  const missLast = run("withdraw.mjs", CHECK, down, dir, { BEVO_ACTIVITY_LAST: "1" });
  assert.equal(missLast.code, 0, missLast.stdout);
  assert.equal(missLast.out.final, false);
  assertReadOnly(miss);
  assertReadOnly(missLast);
});

test("withdraw live activity: a submit_unknown record (no relayer id) starts no card and changes nothing", () => {
  const fake = fakeActivity(ENABLED);
  const dir = mkdtempSync(join(tmpdir(), "pm-wd-"));
  run("withdraw.mjs", WD, wdState({ signMode: "card" }), dir);
  const file = readdirSync(dir, { recursive: true }).map(String).find((f) => f.endsWith("e2e-wd-1_withdraw.json"));
  assert.ok(file, "cached batch not found");
  const path = join(dir, file);
  const rec = JSON.parse(readFileSync(path, "utf8"));
  writeFileSync(path, JSON.stringify({ ...rec, signature: "0x", state: "submitted", txId: null, submittedAt: Date.now() }));
  const r = run("withdraw.mjs", WD, wdState({ status: "PROCESSING" }), dir, withPath(fake));
  assert.equal(r.out.status, "in_progress", JSON.stringify(r.out));
  assert.equal(r.out.data.liveActivity, undefined);
  assert.throws(() => fake.argv());
});
