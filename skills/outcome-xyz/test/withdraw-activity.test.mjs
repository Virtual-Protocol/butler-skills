import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, writeFileSync, readFileSync, existsSync, chmodSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import {
  WITHDRAW_DEADLINE_MIN,
  checkWithdraw,
  findArrival,
  inDuty,
  lastJsonObject,
  startWithdrawActivity,
  withdrawPicture,
  withdrawRef,
  withdrawSpec,
} from "../scripts/lib/activity.mjs";
import { ARBITRUM_CHAIN_ID, ARBITRUM_USDC, HL_BRIDGE2, SkillError } from "../scripts/lib/common.mjs";

const SCRIPT = fileURLToPath(new URL("../scripts/withdraw.mjs", import.meta.url));
const MAIN = "0x00000000000000000000000000000000000000a1";
const NONCE = 1_766_000_000_000;
const ARRIVAL_HASH = `0x${"ab".repeat(32)}`;
const DUTY_SESSION = "agent:main:bevo:duty:11111111-2222-3333-4444-555555555555";

const ledgerRow = (nonce = NONCE) => [{ time: nonce + 500, hash: `0x${"cd".repeat(32)}`, delta: { type: "withdraw", usdc: "20.0", nonce, fee: "1.0" } }];

function fakeClient({ latest = 100_000n, logs = [], blockTime = () => BigInt(NONCE / 1000 + 240), fail = null } = {}) {
  const calls = { getLogs: [] };
  return {
    calls,
    async getBlockNumber() {
      if (fail) throw fail;
      return latest;
    },
    async getLogs(q) {
      calls.getLogs.push(q);
      return logs.filter((l) => l.blockNumber >= q.fromBlock && l.blockNumber <= q.toBlock);
    },
    async getBlock({ blockNumber }) {
      return { number: blockNumber, timestamp: blockTime(blockNumber) };
    },
  };
}

const transfer = (value, blockNumber = 99_000n, hash = ARRIVAL_HASH) => ({ args: { from: HL_BRIDGE2, to: MAIN, value }, blockNumber, transactionHash: hash });

test("state table: no ledger row yet → stage 0 active, not final", () => {
  assert.deepEqual(withdrawPicture({}), { updates: [{ stage: { index: 0, state: "active" } }], final: false });
});

test("state table: ledger row, nothing on Arbitrum → stage 0 done, stage 1 waiting", () => {
  assert.deepEqual(withdrawPicture({ ledgerHit: ledgerRow()[0] }), {
    updates: [{ stage: { index: 0, state: "done" } }, { stage: { index: 1, state: "waiting" } }],
    final: false,
  });
});

test("state table: USDC arrived on Arbitrum → stage 1 done with the Arbitrum tx and received, final", () => {
  const out = withdrawPicture({ ledgerHit: ledgerRow()[0], arrival: { hash: ARRIVAL_HASH, value: 19_000_000n } });
  assert.deepEqual(out, {
    updates: [
      { stage: { index: 0, state: "done" } },
      { stage: { index: 1, state: "done", tx: { hash: ARRIVAL_HASH, chainId: ARBITRUM_CHAIN_ID } }, received: { amount: "19", symbol: "USDC" } },
    ],
    final: true,
  });
});

test("checkWithdraw reads the ledger by nonce, then Arbitrum; never reports failure", async () => {
  const asked = [];
  const info = async (body) => {
    asked.push(body);
    return ledgerRow();
  };
  const client = fakeClient({ logs: [transfer(19_000_000n)] });
  const out = await checkWithdraw({ wallet: MAIN, amount: 20, nonce: NONCE }, { info, client: async () => client, now: NONCE + 300_000 });
  assert.equal(out.final, true);
  assert.deepEqual(asked, [{ type: "userNonFundingLedgerUpdates", user: MAIN, startTime: NONCE - 60_000 }]);
  assert.equal(client.calls.getLogs[0].address, ARBITRUM_USDC);
  assert.deepEqual(client.calls.getLogs[0].args, { from: HL_BRIDGE2, to: MAIN });

  const none = await checkWithdraw({ wallet: MAIN, amount: 20, nonce: NONCE }, { info: async () => [], client: async () => assert.fail("no Arbitrum read before the ledger row") });
  assert.deepEqual(none.updates, [{ stage: { index: 0, state: "active" } }]);
});

test("checkWithdraw: an unreadable venue throws (the watcher retries); on the last tick it prints what it knows", async () => {
  const down = async () => {
    throw new SkillError("HL_UNREACHABLE", "down");
  };
  await assert.rejects(checkWithdraw({ wallet: MAIN, amount: 20, nonce: NONCE }, { info: down }), (e) => e.code === "HL_UNREACHABLE");
  const arbDown = fakeClient({ fail: new Error("rpc down") });
  await assert.rejects(checkWithdraw({ wallet: MAIN, amount: 20, nonce: NONCE }, { info: async () => ledgerRow(), client: async () => arbDown }), /rpc down/);
  const last = await checkWithdraw({ wallet: MAIN, amount: 20, nonce: NONCE }, { info: async () => ledgerRow(), client: async () => arbDown, last: true });
  assert.deepEqual(last.updates, [{ stage: { index: 0, state: "done" } }, { stage: { index: 1, state: "waiting" } }]);
  assert.equal(last.final, false);
});

test("findArrival skips amounts that cannot be this payout and transfers older than the nonce", async () => {
  const old = 99_100n;
  const client = fakeClient({
    logs: [transfer(21_000_000n, 99_000n), transfer(17_000_000n, 99_050n), transfer(19_000_000n, old, `0x${"01".repeat(32)}`), transfer(19_000_000n, 99_200n)],
    blockTime: (n) => (n === old ? BigInt(NONCE / 1000 - 10) : BigInt(NONCE / 1000 + 200)),
  });
  const hit = await findArrival(client, { wallet: MAIN, amount: 20, nonce: NONCE, now: NONCE + 600_000 });
  assert.deepEqual(hit, { hash: ARRIVAL_HASH, value: 19_000_000n });
});

test("findArrival scans from before the nonce to the latest block in chunks", async () => {
  const client = fakeClient({ latest: 100_000n });
  assert.equal(await findArrival(client, { wallet: MAIN, amount: 20, nonce: NONCE, now: NONCE + 40 * 60_000 }), null);
  const q = client.calls.getLogs;
  assert.equal(q[0].fromBlock, 100_000n - BigInt(40 * 60 * 4 + 240));
  assert.equal(q.at(-1).toBlock, 100_000n);
  for (let i = 1; i < q.length; i++) assert.equal(q[i].fromBlock, q[i - 1].toBlock + 1n);
});

test("spec: withdraw from Outcome.xyz, Hyperliquid then Arbitrum, ~5 minutes", () => {
  assert.deepEqual(withdrawSpec(20), {
    title: { key: "withdraw", venue: "Outcome.xyz" },
    stages: [{ key: "withdraw", venue: "Hyperliquid" }, { key: "bridge", chain: "Arbitrum" }],
    expectMinutes: 5,
    amount: { amount: "20", symbol: "USDC" },
    sourceLabel: "Hyperliquid",
    route: { from: "Outcome.xyz", to: "Your wallet on Arbitrum" },
  });
  assert.equal(withdrawRef("pm-wd-1"), "oxyz:wd:pm-wd-1");
  assert.equal(inDuty({ BEVO_SESSION_ID: DUTY_SESSION }), true);
  assert.equal(inDuty({ BEVO_SESSION_ID: "agent:main:bevo:chat:x" }), false);
  assert.deepEqual(lastJsonObject('log\n{"a":1}\n{"ok":true,"b":{"c":2}}\n'), { ok: true, b: { c: 2 } });
});

const ENVELOPE = { ok: true, status: "withdraw_pending", data: { amountUsdc: 20, arrivesInMinutes: 5 }, error: null };
const REC = { mainWallet: MAIN, amount: 20, time: NONCE };
const STARTED = { ok: true, enabled: true, activityId: "act-1", watch: { pid: 42, next: "Now call follow_up ..." } };

function fakeSpawn(result) {
  const calls = [];
  const fn = (bin, argv, opts) => {
    calls.push({ bin, argv, opts });
    if (result instanceof Error) throw result;
    return result;
  };
  fn.calls = calls;
  return fn;
}

const startArgs = (o = {}) => ({ key: "pm-wd-1", rec: REC, walletScope: "main", script: "/abs/withdraw.mjs", watching: "Not on Arbitrum yet.", ...o });
const startDeps = (spawn, o = {}) => ({ spawn, env: {}, now: NONCE + 20_000, ...o });

test("start: one bevo-activity call with the spec and the read-only check; watch.next joins data.next", () => {
  const spawn = fakeSpawn({ status: 0, stdout: JSON.stringify(STARTED) });
  const out = startWithdrawActivity(ENVELOPE, startArgs({ rec: { ...REC, approvalId: 77 } }), startDeps(spawn));
  assert.equal(spawn.calls.length, 1);
  assert.equal(spawn.calls[0].bin, "bevo-activity");
  const argv = spawn.calls[0].argv;
  assert.deepEqual(argv.slice(0, 3), ["start", "--ref", "oxyz:wd:pm-wd-1"]);
  assert.deepEqual(JSON.parse(argv[argv.indexOf("--spec") + 1]), withdrawSpec(20));
  assert.equal(argv[argv.indexOf("--approval-id") + 1], "77");
  assert.equal(argv[argv.indexOf("--deadline-min") + 1], String(WITHDRAW_DEADLINE_MIN));
  assert.equal(argv[argv.indexOf("--sync-venue") + 1], "outcome-xyz");
  assert.equal(argv[argv.indexOf("--sync-wallet") + 1], MAIN);
  assert.deepEqual(argv.slice(argv.indexOf("--")), ["--", "node", "/abs/withdraw.mjs", "--check", "--wallet", MAIN, "--amount", "20", "--nonce", String(NONCE)]);
  assert.equal(out.data.next, "Not on Arbitrum yet. Now call follow_up ...");
  assert.deepEqual(out.data.liveActivity, { activityId: "act-1" });
  assert.equal(out.status, "withdraw_pending");
});

test("start: a missing, failing, switched-off or refusing helper changes nothing", () => {
  const cases = [
    fakeSpawn({ error: Object.assign(new Error("spawn bevo-activity ENOENT"), { code: "ENOENT" }), status: null, stdout: "" }),
    fakeSpawn({ status: 1, stdout: '{"ok":false,"code":"no_butler_rail"}' }),
    fakeSpawn({ status: 0, stdout: '{"ok":true,"enabled":false,"activityId":null}' }),
    fakeSpawn({ status: 0, stdout: '{"ok":true,"enabled":false,"activityId":null,"duty":true}' }),
    fakeSpawn({ status: 0, stdout: "not json" }),
    fakeSpawn({ status: null, signal: "SIGTERM", stdout: "" }),
    fakeSpawn(new Error("boom")),
  ];
  for (const spawn of cases) {
    assert.deepEqual(startWithdrawActivity(ENVELOPE, startArgs(), startDeps(spawn)), ENVELOPE);
    assert.equal(spawn.calls.length, 1);
  }
});

test("start: never from a duty, a duty wallet, a stale resume, or with no time left", () => {
  const skip = [
    [startArgs(), { env: { BEVO_SESSION_ID: DUTY_SESSION } }],
    [startArgs({ walletScope: "duty" }), {}],
    [startArgs({ walletScope: null }), {}],
    [startArgs(), { now: NONCE + 31 * 60_000 }],
    [startArgs(), { timeoutMs: 500 }],
    [startArgs({ key: "k".repeat(121) }), {}],
  ];
  for (const [args, o] of skip) {
    const spawn = fakeSpawn({ status: 0, stdout: JSON.stringify(STARTED) });
    assert.deepEqual(startWithdrawActivity(ENVELOPE, args, startDeps(spawn, o)), ENVELOPE);
    assert.equal(spawn.calls.length, 0);
  }
});

const FAKE_SIGNER = `
export const SESSION_WALLET_DEFAULT = true;
export const AGENT_KEY_STORE = "vault";
export const isDev = false;
export async function agentKey() { return null; }
export async function keyStatus() { return { state: "not_found" }; }
export async function mainSigner() {
  return {
    address: "${MAIN}",
    walletScope: process.env.FAKE_SCOPE || "main",
    approval: "card",
    async signTypedData() {
      if (process.env.FAKE_SIGN === "pending") {
        const e = new Error("Owner action pending");
        e.name = "PendingOwnerAction";
        Object.assign(e, { kind: "signature", key: "k", route: "execute", approvalId: 77, resumable: true });
        throw e;
      }
      return "0x${"11".repeat(32)}${"22".repeat(32)}1b";
    },
  };
}
`;

const FETCH_STUB = `
import { appendFileSync } from "node:fs";
const env = process.env;
let sent = null;
const json = (v, status = 200) => new Response(JSON.stringify(v), { status, headers: { "content-type": "application/json" } });
const pad = (a) => "0x" + a.slice(2).toLowerCase().padStart(64, "0");
globalThis.fetch = async (url, init) => {
  const u = String(url);
  const body = JSON.parse(init?.body ?? "{}");
  if (u.endsWith("/exchange")) {
    sent = body.action?.time ?? body.nonce;
    appendFileSync(env.FAKE_LOG, JSON.stringify({ exchange: body.action?.type }) + "\\n");
    return json({ status: "ok", response: { type: "default" } });
  }
  if (u.endsWith("/info")) {
    if (env.FAKE_HL_DOWN) return json({}, 500);
    if (body.type === "spotClearinghouseState") return json({ balances: [{ coin: "USDC", total: "0", hold: "0" }] });
    if (body.type === "clearinghouseState") return json({ withdrawable: "50", marginSummary: { accountValue: "50" } });
    if (body.type === "userAbstraction") return json("default");
    if (body.type === "userRole") return json({ role: "user" });
    if (body.type === "userNonFundingLedgerUpdates") {
      const nonce = sent ?? (env.FAKE_LEDGER_NONCE ? Number(env.FAKE_LEDGER_NONCE) : null);
      return json(nonce ? [{ time: nonce, hash: "0x${"cd".repeat(32)}", delta: { type: "withdraw", usdc: "20.0", nonce, fee: "1.0" } }] : []);
    }
  }
  if (u.startsWith("http://arb.test")) {
    const r = (result) => json({ jsonrpc: "2.0", id: body.id, result });
    if (body.method === "eth_blockNumber") return r("0x186a0");
    if (body.method === "eth_chainId") return r("0xa4b1");
    if (body.method === "eth_getLogs") {
      if (!env.FAKE_ARRIVED) return r([]);
      return r([{ address: "${ARBITRUM_USDC.toLowerCase()}", topics: ["0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef", pad("${HL_BRIDGE2}"), pad("${MAIN}")], data: "0x" + (19000000).toString(16).padStart(64, "0"), blockNumber: "0x18000", transactionHash: "${ARRIVAL_HASH}", transactionIndex: "0x1", blockHash: "0x${"ee".repeat(32)}", logIndex: "0x0", removed: false }]);
    }
    if (body.method === "eth_getBlockByNumber") return r({ number: body.params[0], hash: "0x${"ee".repeat(32)}", timestamp: "0x" + (Math.floor(${NONCE} / 1000) + 240).toString(16), transactions: [] });
  }
  throw new Error("unexpected network call " + u + " " + (body.type ?? body.method ?? ""));
};
`;

const HELPER = `#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_ACTIVITY_ARGS"
if [ -n "$FAKE_ACTIVITY_OUT" ]; then printf '%s\\n' "$FAKE_ACTIVITY_OUT"; fi
exit \${FAKE_ACTIVITY_EXIT:-0}
`;

function sandbox({ helper = true } = {}) {
  const dir = mkdtempSync(join(tmpdir(), "oxyz-la-"));
  const bin = join(dir, "bin");
  const home = join(dir, "home");
  mkdirSync(bin);
  mkdirSync(home);
  writeFileSync(join(dir, "signer.mjs"), FAKE_SIGNER);
  writeFileSync(join(dir, "fetch-stub.mjs"), FETCH_STUB);
  if (helper) {
    writeFileSync(join(bin, "bevo-activity"), HELPER);
    chmodSync(join(bin, "bevo-activity"), 0o755);
  }
  const box = {
    dir,
    log: join(dir, "net.log"),
    argsFile: join(dir, "helper-args.txt"),
    run(args, env = {}) {
      const res = spawnSync(process.execPath, ["--import", join(dir, "fetch-stub.mjs"), SCRIPT, ...args], {
        encoding: "utf8",
        env: {
          PATH: `${bin}:${dirname(process.execPath)}:/usr/bin:/bin`,
          HOME: home,
          BEVO_SIGNER: join(dir, "signer.mjs"),
          FAKE_LOG: join(dir, "net.log"),
          FAKE_ACTIVITY_ARGS: join(dir, "helper-args.txt"),
          ARBITRUM_RPC_URL: "http://arb.test/rpc",
          ...env,
        },
      });
      return { code: res.status, out: lastJsonObject(res.stdout), stdout: res.stdout, stderr: res.stderr };
    },
    helperArgs() {
      return existsSync(box.argsFile) ? readFileSync(box.argsFile, "utf8").trim().split("\n") : null;
    },
    sends() {
      return existsSync(box.log) ? readFileSync(box.log, "utf8").trim().split("\n").length : 0;
    },
  };
  return box;
}

const STARTED_OUT = JSON.stringify(STARTED);

test("withdraw.mjs: a waiting card starts nothing; the money moving starts one card with the approval id", () => {
  const box = sandbox();
  const first = box.run(["--amount", "20", "--idempotency-key", "pm-wd-t1"], { FAKE_SIGN: "pending", FAKE_ACTIVITY_OUT: STARTED_OUT });
  assert.equal(first.out.status, "pending_owner_signature", first.stderr);
  assert.equal(first.out.data.approvalId, 77);
  assert.equal(box.sends(), 0);
  assert.equal(box.helperArgs(), null);

  const second = box.run(["--resume", "pm-wd-t1"], { FAKE_ACTIVITY_OUT: STARTED_OUT });
  assert.equal(second.out.status, "withdraw_pending", second.stderr);
  assert.equal(box.sends(), 1);
  const argv = box.helperArgs();
  assert.deepEqual(argv.slice(0, 3), ["start", "--ref", "oxyz:wd:pm-wd-t1"]);
  assert.equal(argv[argv.indexOf("--approval-id") + 1], "77");
  const check = argv.slice(argv.indexOf("--") + 1);
  assert.deepEqual(check.slice(0, 3), ["node", SCRIPT, "--check"]);
  assert.match(second.out.data.next, /arrives in about 5 minutes\. Now call follow_up/);
  assert.deepEqual(second.out.data.liveActivity, { activityId: "act-1" });
});

test("withdraw.mjs: without the helper, with a failing one, or with it switched off, the answer is exactly today's", () => {
  const runs = [
    sandbox({ helper: false }).run(["--amount", "20", "--idempotency-key", "pm-wd-t2"]),
    sandbox().run(["--amount", "20", "--idempotency-key", "pm-wd-t2"], { FAKE_ACTIVITY_EXIT: "1", FAKE_ACTIVITY_OUT: '{"ok":false}' }),
    sandbox().run(["--amount", "20", "--idempotency-key", "pm-wd-t2"], { FAKE_ACTIVITY_OUT: '{"ok":true,"enabled":false,"activityId":null}' }),
  ];
  for (const r of runs) {
    assert.equal(r.code, 0, r.stderr);
    assert.equal(r.out.status, "withdraw_pending");
    assert.equal(r.out.data.next, undefined);
    assert.equal(r.out.data.liveActivity, undefined);
    assert.deepEqual(r.out, runs[0].out);
  }
});

test("withdraw.mjs: a duty run or a duty wallet never starts a card", () => {
  for (const env of [{ BEVO_SESSION_ID: DUTY_SESSION }, { FAKE_SCOPE: "duty" }]) {
    const box = sandbox();
    const r = box.run(["--amount", "20", "--idempotency-key", "pm-wd-t3"], { FAKE_ACTIVITY_OUT: STARTED_OUT, ...env });
    assert.equal(r.out.status, "withdraw_pending", r.stderr);
    assert.equal(box.sends(), 1);
    assert.equal(box.helperArgs(), null);
    assert.equal(r.out.data.liveActivity, undefined);
  }
});

test("withdraw.mjs --check is read-only, needs no signer, and prints the whole picture", () => {
  const box = sandbox();
  const args = ["--check", "--wallet", MAIN, "--amount", "20", "--nonce", String(NONCE)];
  const noSigner = { BEVO_SIGNER: "" };

  const pending = box.run(args, noSigner);
  assert.equal(pending.code, 0, pending.stderr);
  assert.deepEqual(pending.out, { ok: true, updates: [{ stage: { index: 0, state: "active" } }], final: false });

  const waiting = box.run(args, { ...noSigner, FAKE_LEDGER_NONCE: String(NONCE) });
  assert.deepEqual(waiting.out.updates, [{ stage: { index: 0, state: "done" } }, { stage: { index: 1, state: "waiting" } }]);

  const arrived = box.run(args, { ...noSigner, FAKE_LEDGER_NONCE: String(NONCE), FAKE_ARRIVED: "1" });
  assert.equal(arrived.code, 0, arrived.stderr);
  assert.equal(arrived.out.final, true);
  assert.deepEqual(arrived.out.updates[1], { stage: { index: 1, state: "done", tx: { hash: ARRIVAL_HASH, chainId: ARBITRUM_CHAIN_ID } }, received: { amount: "19", symbol: "USDC" } });

  const down = box.run(args, { ...noSigner, FAKE_HL_DOWN: "1" });
  assert.notEqual(down.code, 0);
  assert.equal(down.out.updates, undefined);

  const lastDown = box.run(args, { ...noSigner, FAKE_HL_DOWN: "1", BEVO_ACTIVITY_LAST: "1" });
  assert.equal(lastDown.code, 0);
  assert.deepEqual(lastDown.out.updates, [{ stage: { index: 0, state: "active" } }]);

  assert.equal(box.sends(), 0);
  assert.equal(box.helperArgs(), null);
});
