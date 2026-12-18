import { spawnSync } from "node:child_process";
import { basename } from "node:path";
import { fileURLToPath } from "node:url";
import {
  ARBITRUM_CHAIN_ID,
  ARBITRUM_USDC,
  HL_BRIDGE2,
  SkillError,
  arbitrumClient,
  decimalString,
  envelopeFromError,
  hlInfo,
  parseArgs,
  parseUsdAmount,
  round6,
  withdrawLedgerHit,
} from "./common.mjs";

export const WITHDRAW_EXPECT_MINUTES = 5;
export const WITHDRAW_DEADLINE_MIN = 40;
export const WITHDRAW_START_MAX_AGE_MS = 30 * 60_000;
export const START_TIMEOUT_MS = 20_000;
const ARB_MAX_BLOCKS_PER_SECOND = 4;
const ARB_BLOCK_MARGIN = 240;
const LOG_CHUNK_BLOCKS = 5_000n;
const MAX_FEE_MICRO = 2_000_000n;
const REF_RE = /^[A-Za-z0-9:_.-]{1,128}$/;
const WALLET_RE = /^0x[0-9a-fA-F]{40}$/;
const NONCE_RE = /^\d{12,14}$/;
const DUTY_SESSION_PREFIX = "agent:main:bevo:duty:";
const TRANSFER_EVENT = {
  type: "event",
  name: "Transfer",
  inputs: [
    { type: "address", name: "from", indexed: true },
    { type: "address", name: "to", indexed: true },
    { type: "uint256", name: "value", indexed: false },
  ],
};

export function inDuty(env = process.env) {
  return String(env.BEVO_SESSION_ID ?? "").startsWith(DUTY_SESSION_PREFIX);
}

export const toMicro = (n) => BigInt(Math.round(round6(Number(n)) * 1e6));
const fromMicro = (m) => decimalString(Number(m) / 1e6, 6);

export function withdrawRef(key) {
  return `oxyz:wd:${key}`;
}

export function withdrawSpec(amount) {
  return {
    title: { key: "withdraw", venue: "Outcome.xyz" },
    stages: [
      { key: "withdraw", venue: "Hyperliquid" },
      { key: "bridge", chain: "Arbitrum" },
    ],
    expectMinutes: WITHDRAW_EXPECT_MINUTES,
    amount: { amount: decimalString(amount, 6), symbol: "USDC" },
    sourceLabel: "Hyperliquid",
    route: { from: "Outcome.xyz", to: "Your wallet on Arbitrum" },
  };
}

const stage = (index, state, tx = null) => ({ stage: { index, state, ...(tx ? { tx } : {}) } });

export function withdrawPicture({ ledgerHit = null, arrival = null } = {}) {
  if (!ledgerHit) return { updates: [stage(0, "active")], final: false };
  if (!arrival) return { updates: [stage(0, "done"), stage(1, "waiting")], final: false };
  return {
    updates: [
      stage(0, "done"),
      {
        ...stage(1, "done", { hash: arrival.hash, chainId: ARBITRUM_CHAIN_ID }),
        received: { amount: fromMicro(arrival.value), symbol: "USDC" },
      },
    ],
    final: true,
  };
}

export async function findArrival(client, { wallet, amount, nonce, now = Date.now() }) {
  const latest = BigInt(await client.getBlockNumber());
  const seconds = Math.max(0, now - Number(nonce)) / 1000;
  const span = BigInt(Math.ceil(seconds * ARB_MAX_BLOCKS_PER_SECOND) + ARB_BLOCK_MARGIN);
  const first = latest > span ? latest - span : 0n;
  const top = toMicro(amount);
  const floor = top > MAX_FEE_MICRO ? top - MAX_FEE_MICRO : 1n;
  const after = BigInt(Math.floor(Number(nonce) / 1000));
  for (let start = first; start <= latest; start += LOG_CHUNK_BLOCKS) {
    const end = start + LOG_CHUNK_BLOCKS - 1n < latest ? start + LOG_CHUNK_BLOCKS - 1n : latest;
    const logs = await client.getLogs({
      address: ARBITRUM_USDC,
      event: TRANSFER_EVENT,
      args: { from: HL_BRIDGE2, to: wallet },
      fromBlock: start,
      toBlock: end,
    });
    for (const log of logs ?? []) {
      const value = BigInt(log?.args?.value ?? 0n);
      if (value < floor || value > top) continue;
      const block = await client.getBlock({ blockNumber: BigInt(log.blockNumber) });
      if (BigInt(block.timestamp) < after) continue;
      return { hash: log.transactionHash, value };
    }
  }
  return null;
}

export async function checkWithdraw({ wallet, amount, nonce }, { info = hlInfo, client = arbitrumClient, now = Date.now(), last = false } = {}) {
  let ledgerHit = null;
  let arrival = null;
  try {
    const ledger = await info({ type: "userNonFundingLedgerUpdates", user: wallet, startTime: Number(nonce) - 60_000 });
    ledgerHit = withdrawLedgerHit(ledger, nonce);
    if (ledgerHit) arrival = await findArrival(await client(), { wallet, amount, nonce, now });
  } catch (err) {
    if (!last) throw err;
  }
  return withdrawPicture({ ledgerHit, arrival });
}

export function parseCheckArgs(argv) {
  const args = parseArgs(argv, {
    check: { type: "boolean" },
    wallet: { type: "string", required: true },
    amount: { type: "string", required: true },
    nonce: { type: "string", required: true },
  });
  if (!WALLET_RE.test(args.wallet)) throw new SkillError("BAD_ARGS", "--wallet must be a 0x address", { hint: "Internal command: run by the live-activity watcher only." });
  if (!NONCE_RE.test(args.nonce)) throw new SkillError("BAD_ARGS", "--nonce must be the withdrawal's millisecond nonce", { hint: "Internal command: run by the live-activity watcher only." });
  return { wallet: args.wallet, amount: parseUsdAmount(args.amount, "amount"), nonce: Number(args.nonce) };
}

export async function runWithdrawCheck(argv, deps = {}) {
  const write = process.stdout.write.bind(process.stdout);
  console.log = (...a) => console.error(...a);
  console.info = (...a) => console.error(...a);
  try {
    const target = parseCheckArgs(argv);
    const picture = await checkWithdraw(target, { ...deps, last: process.env.BEVO_ACTIVITY_LAST === "1" });
    write(JSON.stringify({ ok: true, ...picture }) + "\n");
    process.exitCode = 0;
  } catch (err) {
    write(JSON.stringify(envelopeFromError(err)) + "\n");
    process.exitCode = 1;
  }
}

export function lastJsonObject(text) {
  const s = String(text ?? "");
  for (let i = s.lastIndexOf("{"); i >= 0; i = s.lastIndexOf("{", i - 1)) {
    try {
      const v = JSON.parse(s.slice(i));
      if (v && typeof v === "object" && !Array.isArray(v)) return v;
    } catch {
      if (i === 0) break;
    }
  }
  return null;
}

const SKILL_NAME = basename(fileURLToPath(new URL("../..", import.meta.url)));

export function startWithdrawActivity(envelope, { key, rec, walletScope, script, watching }, deps = {}) {
  try {
    const { spawn = spawnSync, env = process.env, now = Date.now(), timeoutMs = START_TIMEOUT_MS } = deps;
    if (walletScope !== "main" || inDuty(env)) return envelope;
    if (!(now - Number(rec.time) < WITHDRAW_START_MAX_AGE_MS)) return envelope;
    if (!(timeoutMs >= 1_000)) return envelope;
    const ref = withdrawRef(key);
    if (!REF_RE.test(ref)) return envelope;
    const approval = /^\d+$/.test(String(rec.approvalId ?? "")) ? ["--approval-id", String(rec.approvalId)] : [];
    const argv = [
      "start",
      "--ref",
      ref,
      "--spec",
      JSON.stringify(withdrawSpec(rec.amount)),
      ...approval,
      "--watch",
      "--sync-venue",
      SKILL_NAME,
      "--sync-wallet",
      rec.mainWallet,
      "--every",
      "20",
      "--deadline-min",
      String(WITHDRAW_DEADLINE_MIN),
      "--",
      "node",
      script,
      "--check",
      "--wallet",
      rec.mainWallet,
      "--amount",
      decimalString(rec.amount, 6),
      "--nonce",
      String(rec.time),
    ];
    const res = spawn("bevo-activity", argv, { encoding: "utf8", timeout: timeoutMs, env, stdio: ["ignore", "pipe", "ignore"] });
    if (!res || res.error || res.status !== 0) return envelope;
    const got = lastJsonObject(res.stdout);
    if (got?.ok !== true || got.enabled !== true || !got.activityId || typeof got.watch?.next !== "string") return envelope;
    return {
      ...envelope,
      data: { ...envelope.data, next: `${watching} ${got.watch.next}`, liveActivity: { activityId: got.activityId } },
    };
  } catch {
    return envelope;
  }
}
