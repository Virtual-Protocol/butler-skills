#!/usr/bin/env node
// One bet, start to finish, the same steps the outcome-bet template runs: status, deposit once
// (acp, from this wallet's own chains), trading key, spot USDC, the best ask, shares =
// floor(usd / ask), one FAK buy, then the fill. Chat and duties both run it.
//
//   node bet.mjs --market <id> --outcome YES|NO --usd <budget> [--max-price <p>]
//                --idempotency-key <key> [--no-deposit]
//
// status: done | depositing | pending_owner_signature | in_progress | already_placed
// Re-run the SAME command (same key) after depositing / pending_owner_signature /
// in_progress: every step under it is keyed, so nothing runs twice.

import { spawn } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  runScript,
  parseArgs,
  okEnvelope,
  parseUsdAmount,
  idempotencyKeyFrom,
  budgetLeftMs,
  SkillError,
  SIGNER_FLAGS,
  rememberPlacedFrom,
} from "./lib/common.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
export const ORDER_MIN_USD = 2;
export const FIRST_DEPOSIT_MIN_USD = 5.5;
const MAX_STEPS = 6;
const STEP_RESERVE_MS = 25_000;
const LOST = new Set(["ORDER_UNKNOWN", "UNEXPECTED", "TIMEOUT", "NO_JSON"]);

export function lastJson(text) {
  const lines = String(text ?? "").trim().split("\n").reverse();
  for (const line of lines) {
    const start = line.indexOf("{");
    if (start < 0) continue;
    try {
      const value = JSON.parse(line.slice(start));
      if (value && typeof value === "object") return value;
    } catch {}
  }
  return null;
}

function run(cmd, args, timeoutMs) {
  return new Promise((resolve) => {
    let out = "";
    let err = "";
    let child;
    try {
      child = spawn(cmd, args, { env: process.env, stdio: ["ignore", "pipe", "pipe"] });
    } catch (e) {
      resolve({ answer: null, note: String(e?.message ?? e) });
      return;
    }
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill("SIGTERM");
    }, Math.max(1000, timeoutMs));
    child.stdout.on("data", (d) => (out += d));
    child.stderr.on("data", (d) => (err += d));
    child.on("error", (e) => {
      clearTimeout(timer);
      resolve({ answer: null, note: String(e?.message ?? e) });
    });
    child.on("close", () => {
      clearTimeout(timer);
      resolve({ answer: timedOut ? null : lastJson(out), timedOut, note: err.trim().slice(-200) });
    });
  });
}

export function makeSteps({ runNode, runAcp }) {
  async function script(name, args) {
    const { answer, note, timedOut } = await runNode(join(HERE, name), args);
    if (timedOut) return { ok: null, status: null, data: {}, code: "TIMEOUT", message: `${name} ran out of time`, raw: null };
    if (!answer) return { ok: null, status: null, data: {}, code: "NO_JSON", message: `${name} printed nothing readable ${note ?? ""}`.trim(), raw: null };
    const error = answer.error ?? {};
    return {
      ok: answer.ok === true ? true : answer.ok === false ? false : null,
      status: answer.status ?? null,
      data: answer.data && typeof answer.data === "object" ? answer.data : {},
      code: error.code ?? null,
      message: error.message ?? null,
      hint: error.hint ?? null,
      raw: answer,
    };
  }

  async function deposit(amount, key) {
    const { answer } = await runAcp(["trade", "--token-in", "usdc", "--amount-in", String(amount), "--token-out", "usdc", "--chain-out", "1337", "--idempotency-key", key, "--json"]);
    if (!answer) return { fate: "retry" };
    const status = answer.status;
    const code = answer.code;
    if (answer.executed || answer.asked || answer.ok || status === "accepted" || code === "IDEMPOTENT_IN_FLIGHT") return { fate: "placed" };
    if (status === "unknown_outcome" || status === "not_found" || status === "unknown" || code === "IDEMPOTENT_UNKNOWN_OUTCOME") return { fate: "retry" };
    if (["pocket_pending", "pocket_empty", "wallet_short", "INSUFFICIENT_FUNDS"].includes(code)) return { fate: "short", why: answer.error ?? code };
    return { fate: "refused", why: answer.error ?? status ?? code };
  }

  return { script, deposit };
}

export function depositAmount(next, usd) {
  const asked = Number(next?.acpSendUsdc);
  const amount = Number.isFinite(asked) && asked > 0 ? asked : Math.max(FIRST_DEPOSIT_MIN_USD, usd + 1.5);
  return Math.ceil(Math.max(amount, FIRST_DEPOSIT_MIN_USD) * 100) / 100;
}

export const BUY_SLIPPAGE = 0.02;

export function limitFor(ask, maxPrice = null) {
  const raw = Number((ask * (1 + BUY_SLIPPAGE)).toPrecision(5));
  return Math.min(raw, maxPrice ?? 0.999);
}

export function sizeFor(usd, price) {
  return Math.floor(usd / price + 1e-9);
}

function fail(code, message, hint, data = null) {
  return new SkillError(code, message, { hint, data });
}

export async function placeBet(opts, steps, { budgetLeft = () => budgetLeftMs(), now = () => Date.now(), remember = rememberPlacedFrom } = {}) {
  const { market, outcome, usd, maxPrice, key, noDeposit, resume } = opts;
  const base = { marketId: market, outcome, usd, resume };
  for (let i = 0; i < MAX_STEPS; i++) {
    if (budgetLeft() < STEP_RESERVE_MS) return okEnvelope("in_progress", { ...base, note: "Out of time for this run; nothing is lost. Run the same command again." });
    const st = await steps.script("status.mjs", ["--need", usd.toFixed(2)]);
    if (st.ok !== true) throw fail(st.code ?? "STATUS_FAILED", `status: ${st.message ?? st.code ?? "unreadable"}`, st.hint ?? "Run the same command again in a minute.");
    const next = st.data.next ?? {};
    const step = next.status ?? st.status;
    const walletScope = st.data.walletScope ?? null;
    if (step === "needs_deposit") {
      if (noDeposit) return okEnvelope("needs_deposit", { ...base, walletScope, next });
      const amount = depositAmount(next, usd);
      const dep = await steps.deposit(amount, `${key}:dep`);
      if (dep.fate === "placed" || dep.fate === "retry") {
        return okEnvelope("depositing", {
          ...base,
          walletScope,
          depositUsdc: amount,
          note: "The deposit into Hyperliquid is sent or waiting on the owner's card. Run the same command again in 1-2 minutes; it bets once the money lands. Never send another deposit.",
        });
      }
      if (dep.fate === "short") throw fail("INSUFFICIENT_FUNDS", `This wallet cannot cover the ${amount} USDC deposit.`, "Tell the owner to add USDC, then run the same command again.", { depositUsdc: amount, why: dep.why ?? null });
      throw fail("DEPOSIT_REFUSED", `The deposit was refused: ${typeof dep.why === "string" ? dep.why : JSON.stringify(dep.why)}`, "Tell the owner what acp said; nothing was bet.");
    }
    if (step === "needs_agent") {
      if (next.rotate) throw fail("AGENT_EXPIRING", "The trading key must be renewed first.", "Ask the owner, then run setup_agent.mjs --rotate, then this command again.");
      const ag = await steps.script("setup_agent.mjs", ["--idempotency-key", `${key}:key`]);
      if (ag.ok === null) return okEnvelope("in_progress", { ...base, walletScope, step: "trading_key", note: "The trading key step is still running or waits on a card. Run the same command again." });
      if (ag.status === "pending_owner_signature") return okEnvelope("pending_owner_signature", { ...base, walletScope, step: "trading_key", note: "The owner has a card for the trading key. Once they approve, run the same command again." });
      if (ag.ok !== true) throw fail(ag.code ?? "AGENT_FAILED", `trading key: ${ag.message ?? ag.code ?? "failed"}`, ag.hint);
      continue;
    }
    if (step === "needs_spot") {
      const sp = await steps.script("ensure_spot.mjs", ["--amount", usd.toFixed(2), "--idempotency-key", `${key}:spot:${Math.floor(now() / 60000)}`]);
      if (sp.ok === null) return okEnvelope("in_progress", { ...base, walletScope, step: "spot", note: "Moving USDC to spot is still running. Run the same command again." });
      if (sp.ok !== true) throw fail(sp.code ?? "SPOT_FAILED", `spot USDC: ${sp.message ?? sp.code ?? "failed"}`, sp.hint);
      continue;
    }
    if (step !== "ready") throw fail("UNEXPECTED", `status said ${step}`, "Run status.mjs and tell the owner.");

    const mk = await steps.script("markets.mjs", ["--id", market]);
    if (mk.ok !== true) throw fail(mk.code ?? "MARKET_UNREADABLE", `market ${market}: ${mk.message ?? mk.code ?? "unreadable"}`, mk.hint);
    const sides = mk.data.market?.sides ?? [];
    const side = sides.find((s) => String(s.outcome).toUpperCase() === outcome);
    const ask = Number(side?.bestAsk);
    if (!side || !Number.isFinite(ask) || ask <= 0 || ask >= 1) throw fail("NO_ASK", `No one is selling ${outcome} on market ${market} right now.`, "Tell the owner; nothing was bet.");
    if (maxPrice != null && ask > maxPrice) throw fail("ABOVE_MAX_PRICE", `The best ask ${ask} is above ${maxPrice}.`, "Tell the owner; nothing was bet.", { ask });
    const limit = limitFor(ask, maxPrice);
    const size = sizeFor(usd, limit);
    if (size * limit < ORDER_MIN_USD) throw fail("TOO_SMALL", `$${usd} buys ${size} shares at up to ${limit}, under the $2 minimum.`, "Raise the amount.", { ask, limit, size });

    const bet = await steps.script("place_bet.mjs", ["--market", market, "--outcome", outcome, "--side", "buy", "--size", String(size), "--price", String(limit), "--tif", "FAK", "--idempotency-key", `${key}:bet`]);
    if (bet.ok === true) {
      const filled = Number(bet.data.filledShares);
      const price = Number(bet.data.avgPrice) || ask;
      if (Number.isFinite(filled) && filled > 0) remember(bet.data.wallet, bet.data.coin, null);
      return okEnvelope("done", {
        ...base,
        walletScope,
        orderStatus: bet.data.orderStatus ?? null,
        partial: Number.isFinite(filled) && filled < size,
        orderedShares: size,
        filledShares: Number.isFinite(filled) ? filled : null,
        price,
        costUsd: Number.isFinite(filled) ? Math.round(filled * price * 100) / 100 : null,
      });
    }
    if (bet.code === "EXCHANGE_ERROR") throw fail("NOT_FILLED", `Nothing matched at up to ${limit}; nothing was bought.`, "To try again, run it with a NEW --idempotency-key.", { ask, limit, size });
    if (bet.code === "KEY_REUSED") {
      const acct = await steps.script("account.mjs", ["--days", "1"]);
      const row = (acct.ok === true ? acct.data.positions ?? [] : []).find((r) => String(r.marketId) === market && String(r.outcome).toUpperCase() === outcome);
      const held = acct.ok === true ? Number(row?.shares ?? 0) : null;
      return okEnvelope("already_placed", { ...base, walletScope, heldShares: Number.isFinite(held) ? held : null, note: "This key already placed its bet; heldShares is what the account holds of this side now. Never place it again under a new key." });
    }
    if (bet.ok === null || LOST.has(bet.code)) throw fail("ORDER_UNKNOWN", "The bet's answer was lost; it may have filled.", "Read account.mjs before anything else. Run the same command again only to retry under the same key; never a new key.");
    throw fail(bet.code ?? "BET_FAILED", `bet: ${bet.message ?? bet.code ?? "refused"}`, bet.hint);
  }
  return okEnvelope("in_progress", { ...base, note: "Still setting up; run the same command again." });
}

export function parseBetArgs(argv) {
  const args = parseArgs(argv, {
    ...SIGNER_FLAGS,
    market: { type: "string", required: true },
    outcome: { type: "string", required: true },
    usd: { type: "string", required: true },
    "max-price": { type: "string" },
    "no-deposit": { type: "boolean" },
  });
  const outcome = String(args.outcome).toUpperCase();
  if (outcome !== "YES" && outcome !== "NO") throw fail("BAD_ARGS", "--outcome must be YES or NO", "Check the command in SKILL.md.");
  if (!/^\d+$/.test(args.market)) throw fail("BAD_ARGS", "--market must be a market id", "Find it with markets.mjs.");
  const usd = parseUsdAmount(args.usd, "usd", 2);
  if (usd < ORDER_MIN_USD) throw fail("BAD_ARGS", "--usd must be at least 2", "Outcome's minimum order is $2.");
  let maxPrice = null;
  if (args["max-price"] !== undefined) {
    maxPrice = Number(args["max-price"]);
    if (!(maxPrice > 0 && maxPrice < 1)) throw fail("BAD_ARGS", "--max-price must be between 0 and 1", "Check the command in SKILL.md.");
  }
  const key = idempotencyKeyFrom(args, "bet");
  if (key.length > 100) throw fail("BAD_ARGS", "idempotency key must be at most 100 chars for bet.mjs", "Use a shorter key.");
  const resume = ["node", join(HERE, "bet.mjs"), ...argv].join(" ");
  return { market: args.market, outcome, usd, maxPrice, key, noDeposit: args["no-deposit"], resume };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  runScript(async () => {
    const opts = parseBetArgs(process.argv.slice(2));
    const left = () => Math.min(budgetLeftMs() - 5000, 110_000);
    const steps = makeSteps({
      runNode: (path, args) => run(process.execPath, [path, ...args], left()),
      runAcp: (args) => run("acp", args, left()),
    });
    return placeBet(opts, steps);
  });
}
