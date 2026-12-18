import { spawn } from "node:child_process";
import { recoverTypedDataAddress, recoverMessageAddress } from "viem";
import {
  CACHE_NAME,
  SkillError,
  currentCommand,
  isPendingOwnerAction,
  readCache,
  rethrowWithResume,
  scriptDeadline,
  setWalletScope,
  sleep,
  stepBudgetMs,
  writeCache,
} from "./common.mjs";
import {
  TX_DEAD,
  TX_DONE,
  authorizeSession,
  bridgeWithdrawAddress,
  batchDeadline,
  batchTypedData,
  relayerNonce,
  relayerTx,
  revokeSession,
  submitBatch,
  waitRelayerTx,
} from "./pm.mjs";

export function signableBatch(td) {
  const { EIP712Domain: _d, ...types } = td.types;
  return {
    domain: td.domain,
    types,
    primaryType: td.primaryType,
    message: {
      ...td.message,
      nonce: BigInt(td.message.nonce),
      deadline: BigInt(td.message.deadline),
      calls: td.message.calls.map((c) => ({ ...c, value: BigInt(c.value) })),
    },
  };
}

export async function recoverBatchSigner(td, signature) {
  return recoverTypedDataAddress({ ...signableBatch(td), signature });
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

export function runCli(bin, args, { timeoutMs = 100_000 } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(bin, args, { env: { ...process.env, BUTLER_OUTPUT: "json" }, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "";
    let stderr = "";
    const timer = setTimeout(() => {
      child.kill("SIGKILL");
      reject(new SkillError("UNEXPECTED", `${bin} did not answer in time`, { data: { sent: "unknown" } }));
    }, timeoutMs);
    child.stdout.on("data", (d) => (stdout += d.toString()));
    child.stderr.on("data", (d) => (stderr += d.toString()));
    child.on("error", (e) => {
      clearTimeout(timer);
      reject(new SkillError("SIGNER_OUTDATED", `this Butler has no ${bin} command (${e.message})`));
    });
    child.on("close", (code) => {
      clearTimeout(timer);
      resolve({ code, json: lastJsonObject(stdout), stderr: stderr.slice(-300) });
    });
  });
}

function signRefusal(json, what) {
  const code = String(json?.code ?? json?.status ?? "signature_refused");
  const err = new Error(`${what} refused: ${json?.error ?? code}`);
  err.code = code;
  err.hint = json?.hint ?? null;
  return err;
}

export async function signSiwe(signerMod, { message, key, purpose, owner }) {
  let signature = null;
  let approvalId = null;
  if (typeof signerMod.devSignMessage === "function") {
    signature = await signerMod.devSignMessage(message, { idempotencyKey: key });
  } else {
    const { json } = await runCli("acp", ["wallet", "sign-message", "--message", message, "--purpose", purpose, "--idempotency-key", key, "--auto-execute", "--json"]);
    if (json?.status === "signed" && typeof json.signature === "string") {
      signature = json.signature;
    } else if (json?.status === "manual_signing_required" || (json?.ok === true && json?.status === "executed")) {
      approvalId = json.approvalId ?? null;
      try {
        signature = await signerMod.resumeSignature(key, { route: "execute", deadline: scriptDeadline() });
      } catch (err) {
        if (isPendingOwnerAction(err) && approvalId && !err.approvalId) err.approvalId = approvalId;
        throw err;
      }
    } else {
      throw signRefusal(json, "the sign-in signature");
    }
  }
  const by = await recoverMessageAddress({ message, signature });
  if (by.toLowerCase() !== owner.toLowerCase()) {
    throw new SkillError("UNEXPECTED", "The sign-in signature is not this wallet's; nothing was sent.", { hint: "Tell the owner; do not retry." });
  }
  return signature;
}

export async function dutySignBatch(td, key) {
  const pinned = process.env.BEVO_SIGNER_ADDRESS;
  const { json } = await runCli("bevo-wallet", [
    "sign-typed-data",
    "--data",
    JSON.stringify(td),
    "--chain-id",
    "137",
    "--idempotency-key",
    key,
    "--sign-by-duty-wallet",
    "--auto-execute",
  ]);
  if (json?.status === "signed" && typeof json.signature === "string") {
    if (!pinned || String(json.signer ?? "").toLowerCase() !== pinned.toLowerCase()) {
      throw new SkillError("UNEXPECTED", `the duty wallet signature came from ${json.signer ?? "an unknown wallet"}, not ${pinned}`);
    }
    return { signature: json.signature, approvalId: null };
  }
  if (json?.status === "manual_signing_required") {
    const row = (await runCli("bevo-read", ["request", key, "--route", "execute"]).catch(() => ({ json: null }))).json;
    const outcome = row?.approvalOutcome;
    if (typeof outcome?.signature === "string" && /^0x[0-9a-fA-F]+$/.test(outcome.signature)) {
      if (pinned && outcome.signer && String(outcome.signer).toLowerCase() !== pinned.toLowerCase()) {
        throw new SkillError("UNEXPECTED", `the approved signature came from ${outcome.signer}, not ${pinned}`);
      }
      return { signature: outcome.signature, approvalId: row.approvalId ?? json.approvalId ?? null };
    }
    if (["rejected", "expired", "withdrawn", "failed"].includes(String(row?.approvalStatus ?? ""))) {
      throw signRefusal({ code: `approval_${row.approvalStatus}`, error: `the owner's card was ${row.approvalStatus}` }, "the duty wallet signature");
    }
    return { signature: null, approvalId: json.approvalId ?? null };
  }
  throw signRefusal(json, "the duty wallet signature");
}

export async function mainSign(signerMod, td, key, { approval = "auto", purpose } = {}) {
  const signer = await signerMod.mainSigner({ idempotencyKey: key, skill: CACHE_NAME, deadline: scriptDeadline(), approval, ...(purpose ? { purpose } : {}) });
  setWalletScope(signer.walletScope);
  try {
    return await signer.signTypedData(td);
  } catch (err) {
    rethrowWithResume(err, currentCommand());
  }
}

const SUBMIT_RETRY = /wallet busy|in-flight action|active action/i;
const NONCE_STALE = /batch nonce\s+(\d+)\s+does not match on-chain nonce\s+(\d+)/i;

async function submitOnce(net, relayer, rec) {
  if (rec.kind === "sessionKey") {
    return authorizeSession(net, relayer, {
      typedData: rec.typedData,
      signature: rec.signature,
      sessionSigner: rec.sessionSigner,
      validUntil: rec.validUntil,
      idempotencyKey: rec.key,
    });
  }
  if (rec.kind === "sessionKeyRevoke") {
    return revokeSession(net, relayer, { typedData: rec.typedData, signature: rec.signature, sessionSigner: rec.sessionSigner, idempotencyKey: rec.key });
  }
  return submitBatch(net, relayer, { from: rec.owner, typedData: rec.typedData, signature: rec.signature, metadata: rec.metadata });
}

async function submit(net, relayer, rec) {
  const until = Date.now() + stepBudgetMs(60_000);
  for (;;) {
    try {
      const got = await submitOnce(net, relayer, rec);
      return { txId: got.id ?? null, status: got.status ?? got.state ?? null };
    } catch (err) {
      const msg = String(err?.message ?? "");
      const stale = NONCE_STALE.exec(msg);
      if (stale && BigInt(stale[1]) < BigInt(stale[2])) return { dead: true, why: "the Batch's nonce was already used" };
      const retry = err?.code === "RATE_LIMITED" || SUBMIT_RETRY.test(msg) || err?.data?.sent === false;
      if (!retry || Date.now() + 5_000 >= until) throw err;
      await sleep(1_500 + Math.floor(Math.random() * 2_500));
    }
  }
}

const CARD_GONE = new Set(["APPROVAL_EXPIRED", "APPROVAL_SUPERSEDED", "APPROVAL_FAILED"]);
const CARD_DECLINED = "APPROVAL_REJECTED";

export function deadCard(err) {
  const code = String(err?.code ?? "").toUpperCase();
  if (CARD_GONE.has(code)) return { declined: false, why: `the owner's card ended ${code.slice(9).toLowerCase()} before it was signed` };
  if (code === CARD_DECLINED) return { declined: true, why: "the owner declined the card" };
  return null;
}

export async function runBatch({ signerMod, net, relayer, owner, wallet, kind, calls, key, metadata, approval = "auto", sign = null, extra = {}, purpose, beforeSubmit = null, refileDeadCard = false }) {
  let rec = readCache("batches", key);
  const now = Math.floor(Date.now() / 1000);
  if (rec && rec.kind !== kind) {
    throw new SkillError("KEY_REUSED", `This key already holds a ${rec.kind} Batch.`, { hint: "Use a new key for a new action." });
  }
  if (rec?.state === "confirmed" || rec?.state === "failed" || rec?.state === "dead") return rec;
  if (!rec) {
    const nonce = await relayerNonce(net, owner, relayer);
    const typedData = batchTypedData({ wallet, nonce, deadline: batchDeadline(now), calls });
    rec = { kind, key, owner, wallet, metadata, typedData, state: "built", ...extra };
    writeCache("batches", key, rec);
  }
  const deadline = Number(rec.typedData.message.deadline);
  if (!rec.signature) {
    if (deadline <= now + 30) {
      rec = { ...rec, state: "dead", why: "its deadline passed before it was signed" };
      writeCache("batches", key, rec);
      return rec;
    }
    let signature = null;
    let approvalId = null;
    try {
      if (sign) {
        const got = await sign(rec.typedData, key);
        signature = got.signature;
        approvalId = got.approvalId ?? null;
      } else {
        signature = await mainSign(signerMod, rec.typedData, key, { approval, purpose });
      }
    } catch (err) {
      const gone = refileDeadCard ? deadCard(err) : null;
      if (!gone) throw err;
      rec = { ...rec, state: "dead", why: gone.why };
      writeCache("batches", key, rec);
      if (gone.declined) throw err;
      return rec;
    }
    if (!signature) {
      rec = { ...rec, state: "card", approvalId };
      writeCache("batches", key, rec);
      return rec;
    }
    const by = await recoverBatchSigner(rec.typedData, signature);
    if (by.toLowerCase() !== owner.toLowerCase()) {
      throw new SkillError("UNEXPECTED", `The Batch was signed by ${by}, not ${owner}; nothing was sent.`, { hint: "Tell the owner; do not retry." });
    }
    rec = { ...rec, signature, state: "signed" };
    writeCache("batches", key, rec);
  }
  if (!rec.txId && rec.state === "submitted") return rec;
  if (!rec.txId) {
    if (rec.state === "submit_unknown") {
      const nonce = await relayerNonce(net, owner, relayer);
      if (BigInt(nonce) > BigInt(rec.typedData.message.nonce)) {
        rec = { ...rec, state: "consumed" };
        writeCache("batches", key, rec);
        return rec;
      }
    }
    if (deadline <= now + 15) {
      rec = { ...rec, state: "dead", why: "its deadline passed before the relayer took it" };
      writeCache("batches", key, rec);
      return rec;
    }
    if (beforeSubmit && rec.state !== "submit_unknown") {
      const got = await beforeSubmit(rec);
      if (got && typeof got === "object") {
        rec = { ...rec, ...got };
        writeCache("batches", key, rec);
      } else if (got) {
        rec = { ...rec, state: "dead", why: got };
        writeCache("batches", key, rec);
        return rec;
      }
    }
    let sent;
    const submittedAt = rec.submittedAt ?? Date.now();
    try {
      sent = await submit(net, relayer, rec);
    } catch (err) {
      const unknown = err?.data?.sent !== false;
      rec = unknown ? { ...rec, state: "submit_unknown", submittedAt } : { ...rec, state: "signed" };
      writeCache("batches", key, rec);
      throw err;
    }
    if (sent.dead) {
      rec = { ...rec, state: "dead", why: sent.why };
      writeCache("batches", key, rec);
      return rec;
    }
    rec = { ...rec, txId: sent.txId, relayerStatus: sent.status, submittedAt, state: sent.txId || kind !== "sessionKeyRevoke" ? "submitted" : "confirmed" };
    writeCache("batches", key, rec);
    if (!rec.txId) return rec;
  }
  const tx = await waitRelayerTx(net, rec.txId, 75_000);
  if (tx?.state === TX_DONE) rec = { ...rec, state: "confirmed", hash: tx.hash };
  else if (TX_DEAD.has(tx?.state)) rec = { ...rec, state: "failed", why: tx.error ?? tx.state };
  else rec = { ...rec, state: "submitted" };
  writeCache("batches", key, rec);
  return rec;
}

export const BRIDGE_CHANGED = "the bridge address changed; nothing was sent";

export function bridgeRecheck(net, { wallet, owner }) {
  return async (rec) => {
    const now = await bridgeWithdrawAddress(net, { wallet, owner });
    return String(now).toLowerCase() === String(rec.bridgeAddress ?? "").toLowerCase() ? null : BRIDGE_CHANGED;
  };
}

export async function txState(net, id) {
  try {
    return await relayerTx(net, id);
  } catch {
    return null;
  }
}

export function publicBatch(rec) {
  if (!rec) return null;
  return {
    kind: rec.kind,
    state: rec.state,
    txId: rec.txId ?? null,
    txHash: rec.hash ?? null,
    approvalId: rec.approvalId ?? null,
    why: rec.why ?? null,
  };
}

export function batchStatus(rec) {
  if (rec.state === "confirmed") return "done";
  if (rec.state === "card") return "pending_owner_signature";
  if (rec.state === "failed" || rec.state === "dead") {
    throw new SkillError("VENUE_REFUSED", `Polymarket did not run it: ${rec.why ?? rec.state}. Nothing moved.`, {
      hint: "Tell the owner. A new attempt needs a NEW --idempotency-key.",
      data: publicBatch(rec),
    });
  }
  if (rec.state === "consumed") {
    throw new SkillError("ORDER_UNKNOWN", "The relayer used this Batch's slot, but its result is not known.", {
      hint: "Do not run it again. Run status.mjs or account.mjs to see whether it happened.",
      data: publicBatch(rec),
    });
  }
  return "in_progress";
}
