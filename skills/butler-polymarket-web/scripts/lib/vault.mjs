import { SkillError, viemAccounts, scriptDeadline } from "./common.mjs";

export const VAULT_LABEL = "polymarket";
export const VENUE_KIND = "venue_credentials";
const DAY_MS = 86_400_000;

export function itemName(signerMod, wallet) {
  const name = signerMod.venueCredentialName(VAULT_LABEL, wallet);
  if (!name) throw new SkillError("UNEXPECTED", "The signing wallet has no vault name.");
  return name;
}

function displayLabel(wallet) {
  return `Polymarket · ${wallet.slice(0, 6)}…${wallet.slice(-4)}`;
}

const isPlainObject = (x) => x !== null && typeof x === "object" && !Array.isArray(x);

function parse(text) {
  if (typeof text !== "string") return {};
  try {
    const v = JSON.parse(text);
    return v && typeof v === "object" && !Array.isArray(v) ? v : {};
  } catch {
    return {};
  }
}

function vaultError(err) {
  if (err instanceof SkillError) return err;
  const code = String(err?.code ?? "");
  if (code === "pending" || code === "vault_pending") {
    return new SkillError("VAULT_PENDING", "The Butler's vault is waiting to be restored from the owner's phone.", {
      hint: "Run setup.mjs: it makes a fresh trading key.",
      status: "needs_setup",
    });
  }
  if (code === "forbidden" || code === "venue_wallet_write_refused") {
    return new SkillError("VAULT_UNAVAILABLE", "The vault refused this write here.", { hint: "This runs only from a chat or the duty's own session." });
  }
  return new SkillError("VAULT_UNAVAILABLE", "The Butler's vault could not be reached.", {
    hint: "Retry once in a minute, then tell the owner.",
    data: { vaultCode: code || null },
  });
}

export async function readItem(signerMod, wallet) {
  let got;
  try {
    got = await signerMod.getSecret(itemName(signerMod, wallet));
  } catch (err) {
    throw vaultError(err);
  }
  if (got?.status === "pending") return { state: "pending", value: {} };
  if (got?.status !== "ok") return { state: "missing", value: {} };
  return { state: "ok", value: parse(got.value) };
}

export async function patchItem(signerMod, wallet, patch) {
  if (Object.hasOwn(patch, "agent_key")) throw new SkillError("UNEXPECTED", "agent_key is written by the signer only");
  try {
    await signerMod.updateSecret(
      itemName(signerMod, wallet),
      (prev) => {
        const value = parse(prev);
        for (const [k, v] of Object.entries(patch)) {
          if (v === undefined || v === null) delete value[k];
          else if (k === "bridge" && isPlainObject(value[k]) && isPlainObject(v)) value[k] = { ...value[k], ...v };
          else value[k] = v;
        }
        return Object.keys(value).length > 0 ? JSON.stringify(value) : null;
      },
      { label: displayLabel(wallet), kind: VENUE_KIND },
    );
  } catch (err) {
    throw vaultError(err);
  }
}

export const SETUP_LOCK_MS = 35 * 60_000;

export async function claimSetupLock(signerMod, wallet, key, now = Date.now()) {
  let heldBy = null;
  try {
    await signerMod.updateSecret(
      itemName(signerMod, wallet),
      (prev) => {
        const value = parse(prev);
        const lock = value.setupLock;
        const age = isPlainObject(lock) ? now - Date.parse(lock.at) : NaN;
        if (isPlainObject(lock) && lock.key !== key && age >= 0 && age < SETUP_LOCK_MS) {
          heldBy = String(lock.key);
          return undefined;
        }
        heldBy = null;
        value.setupLock = { key, at: new Date(now).toISOString() };
        return JSON.stringify(value);
      },
      { label: displayLabel(wallet), kind: VENUE_KIND },
    );
  } catch {
    return { held: false, by: null };
  }
  return { held: heldBy !== null, by: heldBy };
}

export async function releaseSetupLock(signerMod, wallet, key) {
  try {
    await signerMod.updateSecret(
      itemName(signerMod, wallet),
      (prev) => {
        const value = parse(prev);
        if (value.setupLock?.key !== key) return undefined;
        delete value.setupLock;
        return Object.keys(value).length > 0 ? JSON.stringify(value) : null;
      },
      { label: displayLabel(wallet), kind: VENUE_KIND },
    );
  } catch {
    return;
  }
}

export async function sessionKey(signerMod, { create = false, rotate = false } = {}) {
  try {
    return await signerMod.agentKey({
      label: VAULT_LABEL,
      accounts: await viemAccounts(),
      create,
      rotate,
      deadline: scriptDeadline(),
    });
  } catch (err) {
    const code = String(err?.code ?? "");
    if (code === "vault_pending" && !create) return null;
    if (code.startsWith("vault_")) throw vaultError({ code: code.replace(/^vault_/, "") });
    throw err;
  }
}

export function sessionHealth(value, agent, now = Date.now()) {
  const session = value?.session ?? null;
  const validUntilMs = Number(session?.validUntil) * 1000;
  const matches = Boolean(agent) && String(session?.address ?? "").toLowerCase() === String(agent?.address ?? "").toLowerCase();
  if (!agent || !session || !matches || !Number.isFinite(validUntilMs)) return { ok: false, code: "NEEDS_SETUP", daysLeft: null, validUntil: null };
  const daysLeft = Math.floor((validUntilMs - now) / DAY_MS);
  if (validUntilMs <= now) return { ok: false, code: "SESSION_EXPIRED", daysLeft: 0, validUntil: new Date(validUntilMs).toISOString() };
  return { ok: true, code: daysLeft < 14 ? "SESSION_EXPIRING" : "SESSION_OK", daysLeft, validUntil: new Date(validUntilMs).toISOString() };
}

export function clobReady(value, agent) {
  const c = value?.clob;
  return Boolean(
    agent &&
      c &&
      typeof c.apiKey === "string" &&
      typeof c.secret === "string" &&
      typeof c.passphrase === "string" &&
      String(c.address ?? "").toLowerCase() === agent.address.toLowerCase(),
  );
}

export function relayerReady(value, owner) {
  const r = value?.relayer;
  return Boolean(r && typeof r.apiKey === "string" && String(r.address ?? "").toLowerCase() === String(owner).toLowerCase());
}

export function vaultSummary(value, agent) {
  return {
    relayerKey: Boolean(value?.relayer?.apiKey),
    sessionKey: agent ? agent.address : null,
    clobLogin: clobReady(value, agent),
    sessionValidUntil: value?.session?.validUntil ? new Date(Number(value.session.validUntil) * 1000).toISOString() : null,
  };
}

export async function requireTrading(signerMod) {
  const agent = await sessionKey(signerMod, { create: false });
  if (!agent) {
    throw new SkillError("NEEDS_SETUP", "No Polymarket trading key here yet.", { hint: "Run setup.mjs (one or two cards), then retry once.", status: "needs_setup" });
  }
  const { value } = await readItem(signerMod, agent.signerWallet);
  const health = sessionHealth(value, agent);
  if (!health.ok) {
    throw new SkillError(health.code, health.code === "SESSION_EXPIRED" ? "The Polymarket trading key has expired." : "Polymarket trading is not set up.", {
      hint: "Run setup.mjs, then retry once.",
      status: "needs_setup",
    });
  }
  if (!clobReady(value, agent)) {
    throw new SkillError("NEEDS_SETUP", "The trading login is missing.", { hint: "Run setup.mjs (no card for this step), then retry once.", status: "needs_setup" });
  }
  return { agent, value, health };
}

export function computeNext({ relayerKey, deployed, approvalsOk, session, clob, autoClaim, cashUsd, needUsd }) {
  const setup = (step, reason, card) => ({ status: "needs_setup", step, reason, card, command: "setup.mjs" });
  if (!relayerKey) return setup("relayer_key", "Polymarket sign-in has not been done for this wallet.", true);
  if (!deployed) return setup("account", "The Polymarket account (Deposit Wallet) is not created yet.", false);
  if (!approvalsOk) return setup("approvals", "The account cannot trade yet (approvals missing).", true);
  if (!session?.ok) {
    return { ...setup("session_key", session?.code === "SESSION_EXPIRED" ? "The trading key has expired." : "No trading key yet.", true), code: session?.code ?? "NEEDS_SETUP" };
  }
  if (!clob) return setup("clob", "The trading login is missing.", false);
  if (cashUsd !== null && cashUsd + 1e-9 < needUsd) {
    const gap = Math.ceil((needUsd - cashUsd) * 100) / 100;
    return {
      status: "needs_deposit",
      reason: `Polymarket holds $${cashUsd} cash; $${needUsd} is needed.`,
      suggestedDepositUsd: Math.max(3, gap),
    };
  }
  const notes = [];
  if (!autoClaim) notes.push("Auto-claim is off: claim.mjs --auto-claim on turns it on (one card).");
  if (session.code === "SESSION_EXPIRING") {
    return { status: "ready", code: "SESSION_EXPIRING", reason: `Ready, but the trading key expires in ${session.daysLeft} day(s); run setup.mjs soon to renew it (one card).`, notes };
  }
  return { status: "ready", reason: "Set up and funded.", notes };
}
