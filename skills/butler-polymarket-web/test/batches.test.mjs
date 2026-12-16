import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { privateKeyToAccount } from "viem/accounts";
import * as pm from "../scripts/lib/pm.mjs";
import { recoverBatchSigner } from "../scripts/lib/batch.mjs";
import { OWNER, OWNER_KEY, WALLET, jsonResponse, fakeNet, rpcResult, word } from "./helpers/fake.mjs";

const SESSION = "0x1111111111111111111111111111111111111111";
const DEADLINE = 1765000000;
const NOW = DEADLINE - 3300;
const VALID_UNTIL = NOW + 4315 * 3600;
const CONDITION = `0x${"ab".repeat(32)}`;
const FIXTURES = JSON.parse(readFileSync(new URL("./fixtures/batches.json", import.meta.url), "utf8"));
const SERVER_FIXTURES = "/Users/steven/bevo/bevo-server/.claude/worktrees/polymarket-skill/tests/fixtures/polymarket-skill-batches/";
const BRIDGE = "0x23566f8b2E82aDfCf01846E54899d110e97AC053";
const KINDS = ["approvals", "setup", "autoRedeem", "redeem", "sessionKey", "sessionKeyRevoke", "withdrawToBase"];

const ours = {
  approvals: () => pm.approvalsCalls(),
  setup: () => pm.setupCalls(),
  autoRedeem: () => pm.autoRedeemCalls(),
  redeem: () => pm.redeemCalls(CONDITION),
  sessionKey: () => pm.sessionKeyCalls(WALLET, SESSION, VALID_UNTIL),
  sessionKeyRevoke: () => pm.sessionKeyRevokeCalls(WALLET, SESSION),
  withdrawToBase: () => pm.withdrawToBaseCalls(3000000n, BRIDGE),
};

const fixtureText = (kind) => `${JSON.stringify(FIXTURES[kind], null, 2)}\n`;
const built = (kind) => pm.batchTypedData({ wallet: WALLET, nonce: "7", deadline: DEADLINE, calls: ours[kind]() });
const plain = (v) => JSON.parse(JSON.stringify(v, (_k, x) => (typeof x === "bigint" ? x.toString() : x)));

for (const kind of KINDS) {
  test(`${kind}: builder output equals the golden fixture byte for byte`, () => {
    assert.equal(`${JSON.stringify(built(kind), null, 2)}\n`, fixtureText(kind));
  });

  test(`${kind}: fixture equals bevo-server's copy when that checkout is present`, (t) => {
    const path = `${SERVER_FIXTURES}${kind}.json`;
    if (!existsSync(path)) return t.skip("bevo-server worktree not on this machine");
    assert.equal(fixtureText(kind), readFileSync(path, "utf8"));
  });
}

test("deposit wallet derivation gives the Step 0 wallet (beacon), and the old UUPS address apart", () => {
  assert.equal(pm.depositWalletOf(OWNER).toLowerCase(), WALLET);
  assert.equal(pm.legacyDepositWalletOf(OWNER), "0xE56eD4F079e1a184DAA790509e31AAa22FBee2c6");
});

test("nothing in the skill can pay pUSD out on Polygon: no Offramp unwrap builder", () => {
  assert.equal(pm.withdrawToSelfCalls, undefined);
  assert.equal(pm.COLLATERAL_OFFRAMP, undefined);
  assert.ok(!Object.keys(FIXTURES).includes("withdrawToSelf"));
});

test("withdraw to Base is ONE pUSD transfer of exactly n to the bridge address", () => {
  const calls = ours.withdrawToBase();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].target, pm.PUSD);
  assert.equal(calls[0].value, "0");
  assert.equal(calls[0].data, `0xa9059cbb${BRIDGE.slice(2).toLowerCase().padStart(64, "0")}${(3000000n).toString(16).padStart(64, "0")}`);
  assert.throws(() => pm.withdrawToBaseCalls(0n, BRIDGE));
  assert.throws(() => pm.withdrawToBaseCalls(3000000n, pm.PUSD));
  assert.throws(() => pm.withdrawToBaseCalls(3000000n, "0x1234"));
});

test("the bridge withdraw body is the exact checksummed W0 body, in key order", async () => {
  const lower = "0x9e7b5b7bf979467f931cdbdbd0b3b29c5591464c";
  assert.equal(
    pm.withdrawBridgeBody(lower, OWNER.toLowerCase()),
    `{"address":"${pm.depositWalletOf(OWNER)}","toChainId":"8453","toTokenAddress":"0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913","recipientAddr":"${OWNER}"}`,
  );
  const net = fakeNet(async () => jsonResponse({ address: { evm: BRIDGE, svm: "x", btc: "y" }, note: "n" }, 201));
  assert.equal(await pm.bridgeWithdrawAddress(net, { wallet: WALLET, owner: OWNER }), BRIDGE);
  assert.equal(net.calls[0].kind, "direct");
  assert.equal(net.calls[0].method, "POST");
  assert.equal(net.calls[0].path, "/withdraw");
  assert.equal(net.calls[0].body, pm.withdrawBridgeBody(WALLET, OWNER));
  assert.equal(net.calls[0].headers["X-Builder-Code"], undefined);
  for (const evm of [BRIDGE.toLowerCase(), pm.PUSD, pm.depositWalletOf(OWNER), OWNER, `0x${"0".repeat(40)}`]) {
    const bad = fakeNet(async () => jsonResponse({ address: { evm } }, 201));
    await assert.rejects(pm.bridgeWithdrawAddress(bad, { wallet: WALLET, owner: OWNER }), (e) => e.code === "BRIDGE_UNTRUSTED" && e.data.sent === false, evm);
  }
  const garbled = fakeNet(async () => jsonResponse({ address: { evm: "nope" } }, 201));
  await assert.rejects(pm.bridgeWithdrawAddress(garbled, { wallet: WALLET, owner: OWNER }), (e) => e.code === "BRIDGE_UNAVAILABLE" && /Nothing was sent/.test(e.hint));
  const down = fakeNet(async () => new Error("socket hang up"));
  await assert.rejects(pm.bridgeWithdrawAddress(down, { wallet: WALLET, owner: OWNER }), (e) => e.code === "BRIDGE_UNAVAILABLE");
  const fail = fakeNet(async () => jsonResponse({ error: "x" }, 500));
  await assert.rejects(pm.bridgeWithdrawAddress(fail, { wallet: WALLET, owner: OWNER }), (e) => e.code === "BRIDGE_UNAVAILABLE");
});

test("bridge status: only this withdraw's Base row counts, never an older same-amount one; quote is fail-soft", async () => {
  const SENT = 1_765_000_000_000;
  const rows = [
    { fromAmountBaseUnit: "3000000", toChainId: "137", status: "PROCESSING", createdTimeMs: SENT },
    { fromAmountBaseUnit: "3000000", toChainId: "8453", status: "COMPLETED", txHash: "0xbase", createdTimeMs: SENT + 20_000 },
    { fromAmountBaseUnit: "3000000", toChainId: "8453", status: "FAILED", createdTimeMs: SENT - 86_400_000 },
  ];
  const net = fakeNet(async (call) => (call.path.startsWith("/status/") ? jsonResponse({ transactions: rows, nextCursor: null }) : jsonResponse({}, 500)));
  assert.deepEqual(await pm.bridgeTxFor(net, BRIDGE, 3000000n, SENT), { status: "COMPLETED", txHash: "0xbase", seen: true });
  assert.deepEqual(await pm.bridgeTxFor(net, BRIDGE, 4000000n, SENT), { status: "not_seen", txHash: null, seen: false });
  const old = (status) => [{ fromAmountBaseUnit: "3000000", toChainId: "8453", status, createdTimeMs: SENT - 86_400_000 }];
  assert.deepEqual(pm.bridgeRowFor(old("COMPLETED"), 3000000n, SENT), { status: "not_seen", txHash: null, seen: false });
  assert.deepEqual(pm.bridgeRowFor(old("FAILED"), 3000000n, SENT), { status: "not_seen", txHash: null, seen: false });
  assert.equal(pm.bridgeRowFor([{ fromAmountBaseUnit: "3000000", toChainId: "8453", status: "COMPLETED" }], 3000000n, SENT).seen, false);
  assert.deepEqual(pm.bridgeRowFor([{ fromAmountBaseUnit: "3000000", toChainId: "8453", status: "DEPOSIT_DETECTED" }], 3000000n, SENT), { status: "DEPOSIT_DETECTED", txHash: null, seen: true });
  assert.equal(pm.bridgeRowFor([{ fromAmountBaseUnit: "3000000", toChainId: "8453", status: "COMPLETED", createdTimeMs: SENT }], 3000000n, undefined).seen, false);
  assert.equal(await pm.bridgeQuote(net, { amountMicro: 3000000n, owner: OWNER }), null);
  const quoted = fakeNet(async () => jsonResponse({ estOutputUsd: 9.9967, estCheckoutTimeMs: 26000, estFeeBreakdown: { minReceived: 9.797 } }));
  assert.deepEqual(await pm.bridgeQuote(quoted, { amountMicro: 10000000n, owner: OWNER }), { estOutputUsd: 10, minReceivedUsd: 9.8, etaSeconds: 26 });
  assert.equal(JSON.parse(quoted.calls[0].body).fromTokenAddress, pm.PUSD);
});

test("in transit counts unfinished rows at both the deposit and the withdraw address", async () => {
  const A = "0x1111111111111111111111111111111111111111";
  const net = fakeNet(async (call) => {
    if (call.path === `/status/${A}`) return jsonResponse({ transactions: [{ fromAmountBaseUnit: "5000000", status: "PROCESSING" }, { fromAmountBaseUnit: "9000000", status: "COMPLETED" }] });
    if (call.path === `/status/${BRIDGE}`) return jsonResponse({ transactions: [{ fromAmountBaseUnit: "3000000", status: "DEPOSIT_DETECTED" }] });
    return jsonResponse({}, 404);
  });
  assert.equal(await pm.bridgeInTransitUsd(net, [A, BRIDGE]), 8);
  assert.equal(await pm.bridgeInTransitUsd(net, A), 5);
});

test("auto-claim is the server's 3-call shape with the site operator first", () => {
  const calls = ours.autoRedeem();
  assert.equal(calls.length, 3);
  assert.ok(calls[0].data.toLowerCase().includes(pm.AUTO_REDEEM_OPERATOR.slice(2).toLowerCase()));
  assert.deepEqual(calls.map((c) => c.target), [pm.CONTRACTS.conditionalTokens, pm.CONTRACTS.conditionalTokens, pm.CONTRACTS.positionManager]);
});

test("a signed Batch recovers to its signer", async () => {
  const owner = privateKeyToAccount(OWNER_KEY);
  const td = pm.batchTypedData({ wallet: pm.depositWalletOf(owner.address), nonce: "1", deadline: DEADLINE, calls: ours.autoRedeem() });
  const { EIP712Domain: _d, ...types } = td.types;
  const sig = await owner.signTypedData({ ...td, types, message: { ...td.message, nonce: 1n, deadline: BigInt(DEADLINE), calls: td.message.calls.map((c) => ({ ...c, value: 0n })) } });
  assert.equal(await recoverBatchSigner(td, sig), owner.address);
});

async function sdk() {
  const client = await import("@polymarket/client");
  const actions = await import("@polymarket/client/actions");
  return { ...client, actions };
}

test("our calls and Batch wrapper equal @polymarket/client's own output", async () => {
  const { actions, production, erc20ApprovalCall, erc20TransferCall, erc1155ApprovalForAllCall, ctfRedeemPositionsCall, authorizeSessionSignerCall, revokeSessionSignerCall } =
    await sdk();
  const c = production.contracts;
  const MAX = 2n ** 256n - 1n;
  const sdkCalls = {
    approvals: [
      ...[c.standardExchange, c.negRiskExchange, c.collateralAdapter, c.negRiskCollateralAdapter, c.protocolV2Router, c.exchangeV3, c.perpsDepositContract].map((s) =>
        erc20ApprovalCall(c.collateralToken, s, MAX),
      ),
      ...[c.standardExchange, c.negRiskExchange, c.collateralAdapter, c.negRiskCollateralAdapter, c.autoRedeemOperator, c.binaryModule, c.negRiskModule].map((o) =>
        erc1155ApprovalForAllCall(c.conditionalTokens, o, true),
      ),
      ...[c.protocolV2Router, c.exchangeV3, c.autoRedeemOperator].map((o) => erc1155ApprovalForAllCall(c.positionManager, o, true)),
    ],
    redeem: [ctfRedeemPositionsCall(c.collateralAdapter, c.collateralToken, CONDITION)],
    sessionKey: [authorizeSessionSignerCall(WALLET, SESSION, BigInt(VALID_UNTIL))],
    sessionKeyRevoke: [revokeSessionSignerCall(WALLET, SESSION)],
    withdrawToBase: [erc20TransferCall(c.collateralToken, BRIDGE, 3000000n)],
  };
  for (const [name, a] of Object.entries(pm.CONTRACTS)) assert.equal(a, c[name], name);
  const realNow = Date.now;
  Date.now = () => (DEADLINE - 600) * 1000;
  try {
    for (const kind of KINDS) {
      const calls = sdkCalls[kind] ?? ours[kind]().map((x) => ({ to: x.target, data: x.data }));
      const fake = {
        account: { signer: OWNER, wallet: WALLET, signerType: "OWNER", walletType: 3 },
        environment: production,
        relayer: { get: async () => ({ address: OWNER, nonce: "7" }) },
      };
      const gen = actions.buildDepositWalletExecuteRequest(fake, calls);
      const first = await gen.next();
      assert.equal(first.value.kind, "signGaslessTypedData");
      assert.deepEqual(plain(first.value.payload), JSON.parse(fixtureText(kind)), kind);
    }
  } finally {
    Date.now = realNow;
  }
});

test("relayer bodies equal the SDK's: session-key grant and an approvals Batch", async () => {
  const { createSecureClient, relayerApiKey, production } = await sdk();
  const { privateKey } = await import("@polymarket/client/viem");
  const owner = privateKeyToAccount(OWNER_KEY);
  const wallet = pm.depositWalletOf(owner.address);
  const relayer = { apiKey: "relayer-key-1", address: owner.address };
  const creds = { key: "00000000-1111-2222-3333-444444444444", secret: Buffer.from("x".repeat(32)).toString("base64"), passphrase: "pp" };
  const T = 1765000000123;
  let validUntil = null;
  const seen = [];
  const fetch = async (input, init) => {
    const req = new Request(input, init);
    const url = new URL(req.url);
    const body = req.method === "GET" ? null : await req.text();
    seen.push({ method: req.method, path: url.pathname, headers: Object.fromEntries(req.headers), body });
    if (url.pathname === "/auth/api-keys") return jsonResponse({ apiKeys: [creds.key] });
    if (url.pathname === "/deployed") return jsonResponse({ deployed: true });
    if (url.pathname === "/v1/account/transactions/params") return jsonResponse({ address: owner.address, nonce: "7" });
    if (url.pathname === "/v1/session-signers/authorizations") {
      validUntil = Number(JSON.parse(body).validUntil);
      return jsonResponse({ status: "SUBMITTED", transactionId: "tx-1", transactionHash: null });
    }
    if (url.pathname === "/submit") return jsonResponse({ state: "STATE_NEW", transactionID: "tx-2", transactionHash: null });
    if (url.pathname.startsWith("/v1/account/transactions/")) {
      return jsonResponse({ transaction_id: url.pathname.split("/").pop(), state: "STATE_CONFIRMED", transaction_hash: `0x${"ef".repeat(32)}`, error_msg: null });
    }
    if (url.pathname === "/v1/user/session-signers") return jsonResponse({ wallet, signers: [{ address: "0x1111111111111111111111111111111111111111", scopes: ["CLOB"], validUntil }] });
    if (url.host.includes("rpc") || url.host.includes("drpc")) {
      return new Response(JSON.stringify(JSON.parse(body).map((x) => ({ jsonrpc: "2.0", id: x.id, result: word(0) }))), { headers: { "content-type": "application/json" } });
    }
    return jsonResponse({ error: `unhandled ${url.pathname}` }, 404);
  };
  const realNow = Date.now;
  Date.now = () => T;
  try {
    const client = await createSecureClient({ signer: privateKey(OWNER_KEY), wallet, credentials: creds, apiKey: relayerApiKey({ key: relayer.apiKey, address: owner.address }), fetch, environment: production });
    await client.authorizeSessionKey({ address: SESSION, scopes: ["CLOB"], idempotencyKey: "k-1" }).catch(() => null);
    await client.setupTradingApprovals().catch(() => null);
  } finally {
    Date.now = realNow;
  }
  const grant = seen.find((s) => s.path === "/v1/session-signers/authorizations");
  const submit = seen.find((s) => s.path === "/submit");
  assert.ok(grant && submit, "the SDK reached both relayer writes");
  const g = JSON.parse(grant.body);
  const tdGrant = pm.batchTypedData({ wallet, nonce: g.nonce, deadline: g.deadline, calls: pm.sessionKeyCalls(wallet, SESSION, g.validUntil) });
  assert.equal(await recoverBatchSigner(tdGrant, g.signature), owner.address);
  const net = fakeNet(async (call) => jsonResponse({ status: "SUBMITTED", transactionId: "tx-1" }));
  await pm.authorizeSession(net, relayer, { typedData: tdGrant, signature: g.signature, sessionSigner: SESSION, validUntil: g.validUntil, idempotencyKey: "k-1" });
  assert.deepEqual(JSON.parse(net.calls[0].body), g);
  assert.equal(net.calls[0].headers["Idempotency-Key"], grant.headers["idempotency-key"]);
  assert.equal(net.calls[0].headers.RELAYER_API_KEY, grant.headers.relayer_api_key);
  assert.equal(net.calls[0].headers.RELAYER_API_KEY_ADDRESS, grant.headers.relayer_api_key_address);
  const s = JSON.parse(submit.body);
  const tdApprovals = pm.batchTypedData({ wallet, nonce: s.nonce, deadline: s.depositWalletParams.deadline, calls: pm.approvalsCalls() });
  assert.equal(await recoverBatchSigner(tdApprovals, s.signature), owner.address);
  const net2 = fakeNet(async () => jsonResponse({ state: "STATE_NEW", transactionID: "tx-2" }));
  await pm.submitBatch(net2, relayer, { from: owner.address, typedData: tdApprovals, signature: s.signature, metadata: s.metadata });
  assert.deepEqual(JSON.parse(net2.calls[0].body), s);
});

test("setup state reads which approvals are missing from one RPC batch", async () => {
  const net = fakeNet(async (call) =>
    rpcResult(call, (c, i) => {
      if (c.method === "eth_getCode") return "0x6001";
      if (i === 1) return word(0);
      return i <= 7 ? word(2n ** 256n - 1n) : word(1);
    }),
  );
  const st = await pm.readSetupState(net, WALLET);
  assert.equal(st.deployed, true);
  assert.equal(st.missing.erc20.length, 1);
  assert.equal(st.missing.erc1155.length, 0);
  assert.equal(st.autoClaim, true);
  assert.deepEqual(pm.approvalsCalls(st.missing).length, 1);
});

test("a Batch is signed once per key: a retry after a lost submit resends the same signature, never a new one", async () => {
  const { mkdtempSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { runBatch } = await import("../scripts/lib/batch.mjs");
  process.env.HOME = mkdtempSync(join(tmpdir(), "pm-batch-"));
  const owner = privateKeyToAccount(OWNER_KEY);
  const wallet = pm.depositWalletOf(owner.address);
  let signs = 0;
  let submits = 0;
  let nonce = "4";
  const sign = async (td) => {
    signs++;
    const { EIP712Domain: _d, ...types } = td.types;
    const signature = await owner.signTypedData({ ...td, types, message: { ...td.message, nonce: BigInt(td.message.nonce), deadline: BigInt(td.message.deadline), calls: td.message.calls.map((c) => ({ ...c, value: 0n })) } });
    return { signature };
  };
  const bodies = [];
  const net = fakeNet(async (call) => {
    if (call.path === "/v1/account/transactions/params") return jsonResponse({ address: owner.address, nonce });
    if (call.path === "/submit") {
      submits++;
      bodies.push(call.body);
      if (submits === 1) return Object.assign(new Error("lost"), { name: "ProxyError", code: "proxy_upstream_timeout", sent: "unknown" });
      return jsonResponse({ state: "STATE_NEW", transactionID: "tx-9" });
    }
    if (call.path === "/v1/account/transactions/tx-9") return jsonResponse({ transaction_id: "tx-9", state: "STATE_CONFIRMED", transaction_hash: `0x${"aa".repeat(32)}` });
    return jsonResponse({}, 404);
  });
  const args = { signerMod: null, net, relayer: { apiKey: "k", address: owner.address }, owner: owner.address, wallet, kind: "autoRedeem", calls: pm.autoRedeemCalls(), key: "rb-1", metadata: "m", sign };
  await assert.rejects(runBatch(args), (e) => e.code === "VENUE_DOWN");
  const done = await runBatch(args);
  assert.equal(done.state, "confirmed");
  assert.equal(signs, 1);
  assert.equal(submits, 2);
  assert.equal(bodies[0], bodies[1]);
  const again = await runBatch(args);
  assert.equal(again.state, "confirmed");
  assert.equal(submits, 2);

  submits = 0;
  signs = 0;
  const args2 = { ...args, key: "rb-2" };
  await assert.rejects(runBatch(args2));
  nonce = "5";
  const consumed = await runBatch(args2);
  assert.equal(consumed.state, "consumed");
  assert.equal(signs, 1);
  assert.equal(submits, 1);
});

test("a duty card the owner approved is collected from the ledger; a declined one is a refusal", async () => {
  const { mkdtempSync, writeFileSync, chmodSync } = await import("node:fs");
  const { tmpdir } = await import("node:os");
  const { join } = await import("node:path");
  const { dutySignBatch } = await import("../scripts/lib/batch.mjs");
  const dir = mkdtempSync(join(tmpdir(), "pm-duty-sign-"));
  const sig = `0x${"ab".repeat(65)}`;
  const tool = (name, body) => {
    writeFileSync(join(dir, name), `#!/bin/sh\ncat <<'JSON'\n${JSON.stringify(body)}\nJSON\n`);
    chmodSync(join(dir, name), 0o755);
  };
  const PATH = process.env.PATH;
  const pinned = process.env.BEVO_SIGNER_ADDRESS;
  process.env.PATH = `${dir}:${PATH}`;
  process.env.BEVO_SIGNER_ADDRESS = OWNER;
  try {
    tool("bevo-wallet", { status: "manual_signing_required", approvalId: 18185 });
    tool("bevo-read", { state: "manual", approvalId: 18185, approvalStatus: "confirmed", approvalOutcome: { signature: sig, signer: OWNER } });
    assert.deepEqual(await dutySignBatch({}, "pm-teardown-1-withdraw-base"), { signature: sig, approvalId: 18185 });

    tool("bevo-read", { state: "manual", approvalId: 18185, approvalStatus: "pending", approvalOutcome: null });
    assert.deepEqual(await dutySignBatch({}, "pm-teardown-1-withdraw-base"), { signature: null, approvalId: 18185 });

    tool("bevo-read", { state: "manual", approvalId: 18185, approvalStatus: "rejected", approvalOutcome: null });
    await assert.rejects(dutySignBatch({}, "pm-teardown-1-withdraw-base"), (e) => e.code === "approval_rejected");
  } finally {
    process.env.PATH = PATH;
    if (pinned === undefined) delete process.env.BEVO_SIGNER_ADDRESS;
    else process.env.BEVO_SIGNER_ADDRESS = pinned;
  }
});
