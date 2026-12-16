import { spawn } from "node:child_process";
import { createHash, randomUUID } from "node:crypto";
import { chmodSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, isAbsolute, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

export const SCRIPTS_DIR = dirname(dirname(fileURLToPath(import.meta.url)));
export const SKILL_ROOT = dirname(SCRIPTS_DIR);
export const SKILL_NAME = "butler-polymarket-web";
export const CACHE_NAME = "polymarket";

export const SCRIPT_BUDGET_MS = 110_000;
export const BUDGET_MARGIN_MS = 8_000;
const SCRIPT_STARTED_AT = Date.now();

export function budgetLeftMs(now = Date.now(), startedAt = SCRIPT_STARTED_AT) {
  return Math.max(0, startedAt + SCRIPT_BUDGET_MS - BUDGET_MARGIN_MS - now);
}

export function scriptDeadline() {
  return SCRIPT_STARTED_AT + SCRIPT_BUDGET_MS - BUDGET_MARGIN_MS;
}

export function stepBudgetMs(capMs, now = Date.now(), startedAt = SCRIPT_STARTED_AT) {
  return Math.min(capMs, budgetLeftMs(now, startedAt));
}

export class SkillError extends Error {
  constructor(code, message, { hint = null, status = "error", data = null } = {}) {
    super(message);
    this.name = "SkillError";
    this.code = code;
    this.hint = hint;
    this.status = status;
    this.data = data;
  }
}

export function okEnvelope(status, data = null) {
  return { ok: true, status, data, error: null };
}

export function errorEnvelope(code, message, { hint = null, status = "error", data = null } = {}) {
  return { ok: false, status, data, error: { code, message, hint } };
}

export function toJson(obj) {
  return JSON.stringify(obj, (_k, v) => (typeof v === "bigint" ? v.toString() : v));
}

export function isPendingOwnerAction(err) {
  return Boolean(err) && err.name === "PendingOwnerAction";
}

export function pendingEnvelope(err, resumeCommand = null) {
  const base = { kind: err.kind ?? null, key: err.key ?? null, route: err.route ?? null, approvalId: err.approvalId ?? null };
  if (err.resumable) {
    return {
      ok: true,
      status: "pending_owner_signature",
      data: { ...base, resume: resumeCommand },
      error: null,
    };
  }
  return {
    ok: false,
    status: "authorization_timeout",
    data: base,
    error: {
      code: "AUTHORIZATION_TIMEOUT",
      message: "The owner did not authorize in time; nothing was executed.",
      hint: "Tell the owner the card expired; nothing happened. Ask before trying again with a NEW --idempotency-key.",
    },
  };
}

const OWNER_DECLINED_CODES = new Set(["APPROVAL_REJECTED", "APPROVAL_EXPIRED", "APPROVAL_SUPERSEDED", "APPROVAL_FAILED", "OWNER_DECLINED"]);

const SIGNER_CODE_ALIASES = {
  VAULT_CONFLICT: "VAULT_UNAVAILABLE",
  VAULT_FULL: "VAULT_UNAVAILABLE",
  NO_VAULT: "VAULT_UNAVAILABLE",
  ACCOUNTS_REQUIRED: "SIGNER_OUTDATED",
  IDEMPOTENCY_KEY_REUSED: "KEY_REUSED",
  IDEMPOTENT_IN_FLIGHT: "IN_FLIGHT",
  POLYMARKET_BRIDGE_UNAVAILABLE: "BRIDGE_UNAVAILABLE",
};

const SIGNER_CODE_HINTS = {
  VAULT_PENDING: "The Butler's vault is waiting to be restored from the owner's phone. Run setup.mjs: it makes a fresh trading key.",
  VAULT_UNAVAILABLE: "The Butler's vault could not be reached. Retry once in a minute, then tell the owner.",
  SIGNER_OUTDATED: "The container must be redeployed onto the current image.",
  KEY_REUSED: "This --idempotency-key already ran. Run status.mjs or account.mjs to see what it did; use a NEW key only for a new ask.",
  IN_FLIGHT: "The same request is still running. Wait a minute and run the same command again.",
  BRIDGE_UNAVAILABLE: "Polymarket's bridge did not answer; nothing was sent. Run the SAME command again in a few minutes.",
  POLYMARKET_BRIDGE_REFUSED: "Polymarket's bridge refused this withdraw; nothing was sent. Tell the owner; do not retry.",
  POLYMARKET_BRIDGE_UNTRUSTED: "Polymarket's bridge gave an answer the signer does not trust; nothing was sent. Tell the owner; do not retry.",
};

export function normalizeCode(code) {
  const normalized = String(code)
    .trim()
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
    .replace(/[^A-Za-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .toUpperCase();
  return SIGNER_CODE_ALIASES[normalized] ?? normalized;
}

const PROXY_CODES = {
  PROXY_DISABLED: "PROXY_OFF",
  PROXY_FORBIDDEN: "PROXY_OFF",
  PROXY_UNAVAILABLE: "PROXY_OFF",
  PROXY_NO_ANSWER: "VENUE_DOWN",
  PROXY_COUNTRY_UNKNOWN: "COUNTRY_UNKNOWN",
  PROXY_COUNTRY_STALE: "COUNTRY_UNKNOWN",
  PROXY_DAILY_CAP: "RATE_LIMITED",
  PROXY_HOST_NOT_ALLOWED: "PROXY_OFF",
  PROXY_VENUE_BLOCKED_LOCALLY: "VENUE_BLOCKED_LOCALLY",
};

export function proxySkillError(err) {
  const raw = normalizeCode(err?.code ?? "proxy_failed");
  const code = PROXY_CODES[raw] ?? (err?.httpStatus === 429 ? "RATE_LIMITED" : raw.startsWith("PROXY_") ? "VENUE_DOWN" : raw);
  const sent = err?.sent === false ? false : err?.sent === true ? true : "unknown";
  const hints = {
    PROXY_OFF: "The country proxy is off for this Butler. Tell the owner Polymarket trading is not available right now; never try another way.",
    COUNTRY_UNKNOWN: "The owner's country is not known yet. Ask the owner to open the Bevo app once (it shares the country), then try again.",
    RATE_LIMITED: "Too many requests. Wait a few minutes, then try once more.",
    VENUE_DOWN: "Polymarket could not be reached through the proxy. Try again in a minute.",
  };
  if (code === "VENUE_BLOCKED_LOCALLY") {
    const country = typeof err?.details?.country === "string" && err.details.country ? err.details.country : null;
    const moneyOut = err?.details?.moneyOutFallback === true;
    const where = country ?? "the owner's country";
    const hint = moneyOut
      ? `Polymarket is blocked by internet providers in ${where}, so you can't bet, sell or deposit there. Money already on Polymarket can still come out: run status.mjs, then setup.mjs if it says so, then withdraw.mjs or claim.mjs. Never suggest a VPN or another country.`
      : `Polymarket is blocked by internet providers in ${where}. Nothing was sent and the money stays safe on Polymarket. Never suggest a VPN or another country.`;
    return new SkillError(code, `${String(err?.message ?? "Polymarket is blocked locally").slice(0, 300)}`, {
      hint,
      status: "blocked_locally",
      data: { proxyCode: raw, sent, country, moneyOut },
    });
  }
  return new SkillError(code, `${String(err?.message ?? "the proxy call failed").slice(0, 300)}`, {
    hint: hints[code] ?? null,
    data: { proxyCode: raw, sent },
  });
}

export function envelopeFromError(err) {
  if (isPendingOwnerAction(err)) return pendingEnvelope(err, err.resumeCommand ?? null);
  if (err instanceof SkillError) return errorEnvelope(err.code, err.message, { hint: err.hint, status: err.status, data: err.data });
  if (err?.name === "ProxyError") {
    const e = proxySkillError(err);
    return errorEnvelope(e.code, e.message, { hint: e.hint, data: e.data });
  }
  if (err?.name === "VaultError") {
    return errorEnvelope("VAULT_UNAVAILABLE", "The Butler's vault refused or could not be reached.", {
      hint: SIGNER_CODE_HINTS.VAULT_UNAVAILABLE,
      data: { vaultCode: String(err.code ?? "unknown") },
    });
  }
  if (err && typeof err.code === "string" && err.code.trim()) {
    const code = normalizeCode(err.code);
    if (OWNER_DECLINED_CODES.has(code)) {
      return errorEnvelope("OWNER_DECLINED", "The owner declined or let the card expire. Nothing was signed.", {
        hint: "Tell the owner nothing happened. Ask before trying again; a new attempt needs a NEW --idempotency-key.",
        data: { signerCode: code },
      });
    }
    return errorEnvelope(code, String(err.message ?? code).slice(0, 500), { hint: err.hint ?? SIGNER_CODE_HINTS[code] ?? null });
  }
  return errorEnvelope("UNEXPECTED", String(err?.message ?? err).slice(0, 500), {
    hint: "Unexpected failure. Run status.mjs before retrying anything that moves money.",
  });
}

let runIdempotencyKey = null;
let runWalletScope = null;

export function assertDutyRunsItself(walletScope, env = process.env) {
  if (walletScope !== "duty" || String(env.BEVO_SERVICE_ID ?? "").trim()) return;
  throw new SkillError("DUTY_RUNS_ITSELF", "This duty sets up and funds its own Polymarket account; nothing was sent.", {
    hint: "Never run setup or deposit for a duty's wallet. If its card waits, tell the owner to approve the card the duty filed.",
  });
}

export function setWalletScope(scope) {
  if (scope === "main" || scope === "duty") runWalletScope = scope;
}

export function currentWalletScope() {
  return runWalletScope;
}

export const PLATFORM_SYNC_DELAY_S = 15;
const PLATFORM_SYNC_AGAIN_S = 105;
const NO_SYNC_STATUSES = new Set(["pending_owner_signature", "deposit_card"]);

export function wantsPlatformSync(envelope) {
  return envelope?.ok === true && !NO_SYNC_STATUSES.has(envelope.status);
}

export function schedulePlatformSync({ spawnFn = spawn, delayS = PLATFORM_SYNC_DELAY_S, againS = PLATFORM_SYNC_AGAIN_S } = {}) {
  try {
    const child = spawnFn("sh", ["-c", `sleep ${Number(delayS)}; bevo-platforms sync; sleep ${Number(againS)}; exec bevo-platforms sync`], { detached: true, stdio: "ignore" });
    child.on?.("error", () => {});
    child.unref?.();
    return true;
  } catch {
    return false;
  }
}

export async function runScript(main, { bare = false, syncPlatforms = false } = {}) {
  const stdoutWrite = process.stdout.write.bind(process.stdout);
  console.log = (...a) => console.error(...a);
  console.info = (...a) => console.error(...a);
  let envelope;
  try {
    envelope = await main();
  } catch (err) {
    envelope = envelopeFromError(err);
    if (process.env.SKILL_DEBUG) console.error(err);
  }
  if (!bare) {
    if (runIdempotencyKey) envelope = { ...envelope, idempotencyKey: runIdempotencyKey };
    envelope = { ...envelope, walletScope: runWalletScope };
  }
  stdoutWrite(toJson(envelope) + "\n");
  process.exitCode = envelope.ok ? 0 : envelope.error?.code === "BAD_ARGS" ? 2 : 1;
  if (syncPlatforms && !process.env.PM_NO_PLATFORM_SYNC && wantsPlatformSync(envelope)) schedulePlatformSync();
}

export function badArgs(message) {
  return new SkillError("BAD_ARGS", message, { hint: "Check the command in SKILL.md or references/commands.md." });
}

export function parseArgs(argv, spec) {
  const out = {};
  for (let i = 0; i < argv.length; i++) {
    const tok = argv[i];
    if (!tok.startsWith("--")) throw badArgs(`unexpected argument "${tok}"`);
    let name = tok.slice(2);
    let value;
    const eq = name.indexOf("=");
    if (eq !== -1) {
      value = name.slice(eq + 1);
      name = name.slice(0, eq);
    }
    const def = spec[name];
    if (!def) throw badArgs(`unknown option --${name}`);
    if (def.type === "boolean") {
      if (value !== undefined) {
        if (value !== "true" && value !== "false") throw badArgs(`--${name} takes no value`);
        out[name] = value === "true";
      } else {
        out[name] = true;
      }
      continue;
    }
    if (value === undefined) {
      value = argv[i + 1];
      if (value === undefined || value.startsWith("--")) throw badArgs(`--${name} needs a value`);
      i++;
    }
    if (out[name] !== undefined) throw badArgs(`--${name} given twice`);
    out[name] = value;
  }
  for (const [name, def] of Object.entries(spec)) {
    if (def.type === "boolean" && out[name] === undefined) out[name] = false;
    if (def.required && out[name] === undefined) throw badArgs(`--${name} is required`);
  }
  return out;
}

export const KEY_FLAGS = { "idempotency-key": { type: "string" } };

const IDEMPOTENCY_KEY_RE = /^[A-Za-z0-9][A-Za-z0-9:_.-]{0,99}$/;

export function idempotencyKeyFrom(args, scriptName, { required = true } = {}) {
  const given = args["idempotency-key"];
  if (given !== undefined) {
    if (!IDEMPOTENCY_KEY_RE.test(given)) throw badArgs("--idempotency-key must be 1-100 chars of [A-Za-z0-9:_.-]");
    runIdempotencyKey = given;
    return given;
  }
  if (required) {
    throw new SkillError("IDEMPOTENCY_KEY_REQUIRED", `${scriptName} moves money or signs: --idempotency-key is required.`, {
      hint: "Pass a new key for every new ask, e.g. --idempotency-key pm-bet-1208-1030; a duty passes its slot key.",
    });
  }
  runIdempotencyKey = `pm-${scriptName}-${randomUUID()}`;
  return runIdempotencyKey;
}

export function parseUsdAmount(raw, name = "amount", maxDp = 6) {
  if (typeof raw !== "string" || !/^\d+(\.\d+)?$/.test(raw.trim())) throw badArgs(`--${name} must be a positive number, got "${raw}"`);
  const s = raw.trim();
  const dp = s.includes(".") ? s.split(".")[1].length : 0;
  if (dp > maxDp) throw badArgs(`--${name} has more than ${maxDp} decimals`);
  const n = Number(s);
  if (!(n > 0) || !Number.isFinite(n)) throw badArgs(`--${name} must be greater than 0`);
  return n;
}

export function parsePrice(raw, name) {
  if (raw === undefined) return null;
  if (typeof raw !== "string" || !/^0?\.\d{1,4}$/.test(raw.trim())) throw badArgs(`--${name} must be a price between 0 and 1 (at most 4 decimals), got "${raw}"`);
  const n = Number(raw);
  if (!(n > 0 && n < 1)) throw badArgs(`--${name} must be strictly between 0 and 1`);
  return n;
}

export function toMicro(amount) {
  const [whole, frac = ""] = decimalString(amount, 6).split(".");
  return BigInt(whole) * 1_000_000n + BigInt((frac + "000000").slice(0, 6));
}

export function fromMicro(micro) {
  const n = BigInt(micro);
  const sign = n < 0n ? "-" : "";
  const abs = n < 0n ? -n : n;
  const whole = abs / 1_000_000n;
  const frac = (abs % 1_000_000n).toString().padStart(6, "0").replace(/0+$/, "");
  return Number(`${sign}${whole}${frac ? `.${frac}` : ""}`);
}

export async function loadSigner() {
  const path = process.env.BEVO_SIGNER;
  if (!path) {
    throw new SkillError("SIGNER_OUTDATED", "BEVO_SIGNER is not set.", {
      hint: "The container sets BEVO_SIGNER; locally export BEVO_SIGNER=<abs path>/dev/local-signer.mjs.",
    });
  }
  if (!isAbsolute(path)) throw new SkillError("SIGNER_OUTDATED", "BEVO_SIGNER must be an absolute path.");
  const mod = await import(pathToFileURL(path).href);
  if (typeof mod.mainSigner !== "function" || typeof mod.agentKey !== "function") {
    throw new SkillError("SIGNER_OUTDATED", "BEVO_SIGNER does not export mainSigner/agentKey.", { hint: SIGNER_CODE_HINTS.SIGNER_OUTDATED });
  }
  if (mod.SESSION_WALLET_DEFAULT !== true || mod.AGENT_KEY_STORE !== "vault" || typeof mod.venueFetch !== "function") {
    throw new SkillError("SIGNER_OUTDATED", "BEVO_SIGNER is an older signer: it lacks the vault or venueFetch (the country proxy).", {
      hint: SIGNER_CODE_HINTS.SIGNER_OUTDATED,
    });
  }
  if (typeof mod.getSecret !== "function" || typeof mod.venueCredentialName !== "function") {
    throw new SkillError("SIGNER_OUTDATED", "BEVO_SIGNER does not export the vault helpers.", { hint: SIGNER_CODE_HINTS.SIGNER_OUTDATED });
  }
  return mod;
}

let accountsModule;

export async function viemAccounts() {
  accountsModule ??= await import("viem/accounts");
  return accountsModule;
}

export function cacheDir(kind) {
  return join(process.env.HOME || homedir(), ".cache", CACHE_NAME, kind);
}

export function cacheKeyFile(kind, key) {
  if (!IDEMPOTENCY_KEY_RE.test(key) && !/^[A-Za-z0-9:_.-]{1,160}$/.test(key)) throw badArgs("bad cache key");
  const safe = key.length > 100 ? `${key.slice(0, 60)}-${createHash("sha256").update(key).digest("hex").slice(0, 16)}` : key;
  return join(cacheDir(kind), `${safe.replace(/:/g, "_")}.json`);
}

export function readCache(kind, key) {
  const path = cacheKeyFile(kind, key);
  if (!existsSync(path)) return null;
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch {
    return null;
  }
}

export function readCacheAll(kind) {
  const dir = cacheDir(kind);
  if (!existsSync(dir)) return [];
  const out = [];
  for (const name of readdirSync(dir)) {
    if (!name.endsWith(".json")) continue;
    try {
      out.push(JSON.parse(readFileSync(join(dir, name), "utf8")));
    } catch {
      continue;
    }
  }
  return out;
}

export function writeCache(kind, key, record) {
  mkdirSync(cacheDir(kind), { recursive: true, mode: 0o700 });
  const path = cacheKeyFile(kind, key);
  const tmp = `${path}.tmp`;
  writeFileSync(tmp, toJson({ ...record, key, savedAt: new Date().toISOString() }) + "\n", { mode: 0o600 });
  chmodSync(tmp, 0o600);
  renameSync(tmp, path);
}

export function clearCache(kind, key) {
  const path = cacheKeyFile(kind, key);
  if (existsSync(path)) unlinkSync(path);
}

export function rethrowWithResume(err, command) {
  if (isPendingOwnerAction(err) && err.resumable) err.resumeCommand = command;
  throw err;
}

export function currentCommand() {
  const script = process.argv[1] ?? "";
  const args = process.argv.slice(2);
  return ["node", script, ...args].map((a) => (/^[\w@%+=:,./-]+$/.test(a) ? a : `'${a.replace(/'/g, "'\\''")}'`)).join(" ");
}

export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
export const round2 = (n) => Math.round(n * 100) / 100;
export const round6 = (n) => Math.round(n * 1e6) / 1e6;

export function decimalString(n, dp = 6) {
  const s = Number(n).toFixed(dp);
  return s.includes(".") ? s.replace(/0+$/, "").replace(/\.$/, "") : s;
}

export function floorCents(n) {
  return Math.floor(round6(n) * 100 + 1e-9) / 100;
}

export function ceilCents(n) {
  return Math.ceil(round6(n) * 100 - 1e-9) / 100;
}

export const num = (v) => {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
};
