import {
  KEY_FLAGS,
  SkillError,
  assertDutyRunsItself,
  badArgs,
  budgetLeftMs,
  clearCache,
  currentCommand,
  idempotencyKeyFrom,
  loadSigner,
  okEnvelope,
  parseArgs,
  readCache,
  rethrowWithResume,
  runScript,
  setWalletScope,
  writeCache,
} from "./lib/common.mjs";
import {
  SESSION_SCOPES,
  approvalsCalls,
  assertRegion,
  clobCreds,
  depositWalletOf,
  deployWallet,
  gammaChallenge,
  gammaLogin,
  cookieHeader,
  listRelayerKeys,
  mintRelayerKey,
  netFrom,
  readSetupState,
  sessionKeyCalls,
  setupPlan,
  sessionValidUntil,
  waitRelayerTx,
  walletDeployed,
} from "./lib/pm.mjs";
import { deadCard, publicBatch, runBatch, signSiwe } from "./lib/batch.mjs";
import { claimSetupLock, clobReady, patchItem, readItem, relayerReady, releaseSetupLock, sessionHealth, sessionKey } from "./lib/vault.mjs";

const STEP_FLOOR_MS = 25_000;
const SIWE_MAX_AGE_MS = 12 * 60_000;
const OPEN_STATES = new Set(["built", "card", "signed", "submitted", "submit_unknown"]);
const AUTO_CLAIM_OFF_NOTE = "Auto-claim is off: claim.mjs --auto-claim on turns it on (one card).";
const SETUP_BATCHES = {
  setup: { slot: "setup", step: "approvals", metadata: "Trading setup approvals", purpose: "Let your Polymarket account trade and claim winnings automatically" },
  approvals: { slot: "approvals", step: "approvals", metadata: "Trading setup approvals", purpose: "Let your Polymarket account trade" },
  autoRedeem: { slot: "autoclaim", step: "auto_claim", metadata: "Enable auto-redeem", purpose: "Let Polymarket claim your winnings automatically" },
};

function inProgress(step, done, extra = {}) {
  return okEnvelope("in_progress", { step, done, next: "Run the same setup.mjs command again (same --idempotency-key) to continue.", ...extra });
}

function signInExpired(rec) {
  if (!rec) return true;
  if (Date.now() - Date.parse(rec.createdAt) > SIWE_MAX_AGE_MS) return true;
  const exp = /^Expiration Time: (.+)$/m.exec(rec.message)?.[1];
  return exp ? Date.parse(exp) - Date.now() < 60_000 : false;
}

async function ensureRelayerKey({ signerMod, net, owner, key, progress }) {
  const progressKey = `${key}:siwe`;
  let rec = readCache("siwe", progressKey);
  if (signInExpired(rec)) {
    const attempt = (progress.siwe ?? 0) + 1;
    progress.siwe = attempt;
    writeCache("setup", key, progress);
    const challenge = await gammaChallenge(net, owner);
    rec = { ...challenge, attempt, createdAt: new Date().toISOString() };
    writeCache("siwe", progressKey, rec);
  }
  let signature;
  try {
    signature = await signSiwe(signerMod, {
      message: rec.message,
      key: `${key}:siwe:${rec.attempt}`,
      purpose: "Sign in to Polymarket for this wallet",
      owner,
    });
  } catch (err) {
    const gone = deadCard(err);
    if (gone && !gone.declined) {
      clearCache("siwe", progressKey);
      throw new SkillError("CARD_EXPIRED", "The sign-in card ended before it was signed; nothing was sent.", { hint: "Run setup.mjs again: it files one new sign-in card." });
    }
    rethrowWithResume(err, currentCommand());
  }
  const cookies = await gammaLogin(net, { fields: rec.fields, signature, cookies: rec.cookies });
  const cookie = cookieHeader(cookies);
  const keys = (await listRelayerKeys(net, { cookie })) ?? [];
  const mine = keys.find((k) => String(k.address ?? "").toLowerCase() === owner.toLowerCase());
  const apiKey = mine?.apiKey ?? (await mintRelayerKey(net, cookie));
  await patchItem(signerMod, owner, { relayer: { apiKey, address: owner } });
  clearCache("siwe", progressKey);
  return { apiKey, address: owner, reused: Boolean(mine) };
}

function nextAttempt(progress, step, rec) {
  if (rec && ["dead", "failed", "consumed"].includes(rec.state)) progress[step] = (progress[step] ?? 1) + 1;
  return progress[step] ?? 1;
}

let lockHolder = null;

async function setup() {
  const args = parseArgs(process.argv.slice(2), { ...KEY_FLAGS, "auto-claim": { type: "string" }, rotate: { type: "boolean" } });
  const key = idempotencyKeyFrom(args, "setup");
  const autoClaim = args["auto-claim"] ?? "on";
  if (autoClaim !== "on" && autoClaim !== "off") throw badArgs("--auto-claim is on or off");
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const probe = await signerMod.mainSigner({ idempotencyKey: `${key}:probe` });
  setWalletScope(probe.walletScope);
  assertDutyRunsItself(probe.walletScope);
  const owner = probe.address;
  const wallet = depositWalletOf(owner);
  let moneyOutOnly = false;
  try {
    await assertRegion(net);
  } catch (err) {
    if (err?.code !== "VENUE_BLOCKED_LOCALLY" || err.data?.moneyOut !== true) throw err;
    moneyOutOnly = true;
  }
  const progress = readCache("setup", key) ?? { key };
  const done = [];
  lockHolder = { signerMod, owner, key };
  const otherSetup = async (step) => {
    if (vaultState === "pending") return null;
    const lock = await claimSetupLock(signerMod, owner, key);
    if (!lock.held) return null;
    return okEnvelope("pending_owner_signature", {
      step,
      otherSetup: true,
      done,
      resume: currentCommand(),
      next: "Another Polymarket setup for this wallet (a duty's, or an earlier one) has a card waiting. Tell the owner to approve that card, then run the same command.",
    });
  };

  let { value, state: vaultState } = await readItem(signerMod, owner);
  let relayer = relayerReady(value, owner) ? value.relayer : null;
  if (!relayer) {
    const wait = await otherSetup("relayer_key");
    if (wait) return wait;
    relayer = await ensureRelayerKey({ signerMod, net, owner, key, progress });
    done.push("relayer_key");
    ({ value, state: vaultState } = await readItem(signerMod, owner));
  }
  if (budgetLeftMs() < STEP_FLOOR_MS) return inProgress("account", done);

  if (!(await walletDeployed(net, wallet))) {
    let txId = progress.deployTx ?? null;
    if (!txId) {
      const tx = await deployWallet(net, relayer, owner);
      txId = tx?.id ?? null;
      progress.deployTx = txId;
      writeCache("setup", key, progress);
    }
    const tx = txId ? await waitRelayerTx(net, txId, 60_000) : null;
    if (tx?.state !== "STATE_CONFIRMED") {
      if (tx && ["STATE_FAILED", "STATE_INVALID"].includes(tx.state)) {
        progress.deployTx = null;
        writeCache("setup", key, progress);
        throw new SkillError("VENUE_REFUSED", `Polymarket could not create the account: ${tx.error ?? tx.state}.`, { hint: "Run setup.mjs again in a minute." });
      }
      return inProgress("account", done, { depositWallet: wallet });
    }
    done.push("account");
  }

  if (moneyOutOnly) {
    await releaseSetupLock(signerMod, owner, key);
    clearCache("setup", key);
    return okEnvelope("ready_money_out", {
      wallet: owner,
      depositWallet: wallet,
      done,
      next: "Polymarket is blocked by internet providers in the owner's country, so betting, selling and deposits stay off. Money already on Polymarket can come out: run withdraw.mjs or claim.mjs.",
      vaultState,
    });
  }

  const chain = await readSetupState(net, wallet);
  const wantAuto = autoClaim === "on";
  const cardFree = probe.walletScope === "duty";
  const slotRecord = (slot) => readCache("batches", `${key}:${slot}:${progress[slot] ?? 1}`);
  const fileSetup = async (plan) => {
    const spec = SETUP_BATCHES[plan.kind];
    const attempt = nextAttempt(progress, spec.slot, slotRecord(spec.slot));
    writeCache("setup", key, progress);
    return runBatch({
      signerMod,
      net,
      relayer,
      owner,
      wallet,
      kind: plan.kind,
      calls: plan.calls,
      key: `${key}:${spec.slot}:${attempt}`,
      metadata: spec.metadata,
      purpose: spec.purpose,
      refileDeadCard: true,
    });
  };
  const planFor = (state, free) => {
    const plan = setupPlan(state, { autoClaim: wantAuto, cardFree: free || Boolean(progress.splitSetup) });
    return progress.splitSetup && plan.kind === "setup" ? { kind: "approvals", calls: approvalsCalls(state.missing) } : plan;
  };

  let plan = planFor(chain, cardFree);
  for (let round = 0; round < 4 && plan.kind !== "skip" && plan.kind !== "note"; round++) {
    const step = SETUP_BATCHES[plan.kind].step;
    if (budgetLeftMs() < STEP_FLOOR_MS) return inProgress(step, done);
    const wait = await otherSetup(step);
    if (wait) return wait;
    const open = plan.kind === "setup" ? ["approvals", "autoRedeem"].map((k) => ({ kind: k, slot: SETUP_BATCHES[k].slot })).find((o) => OPEN_STATES.has(slotRecord(o.slot)?.state)) : null;
    if (open) {
      const rec = await fileSetup({ kind: open.kind, calls: [] });
      if (rec.state !== "confirmed") return inProgress(SETUP_BATCHES[open.kind].step, done, { batch: publicBatch(rec) });
      done.push(SETUP_BATCHES[open.kind].step);
      plan =
        open.kind === "approvals"
          ? planFor({ ...chain, approvalsOk: true, missing: { erc20: [], erc1155: [] } }, cardFree)
          : planFor({ ...chain, autoClaim: true, autoMissing: [] }, cardFree);
      continue;
    }
    let rec;
    try {
      rec = await fileSetup(plan);
    } catch (err) {
      if (plan.kind !== "setup" || String(err?.code ?? "").toUpperCase() !== "SIGN_TYPE_REFUSED") throw err;
      const slot = SETUP_BATCHES.setup.slot;
      const refused = slotRecord(slot);
      if (refused && !refused.signature) {
        writeCache("batches", `${key}:${slot}:${progress[slot] ?? 1}`, { ...refused, state: "dead", why: "this Polymarket signing service does not take the combined setup yet" });
      }
      progress.splitSetup = true;
      writeCache("setup", key, progress);
      plan = planFor(chain, cardFree);
      continue;
    }
    if (rec.state !== "confirmed") return inProgress(step, done, { batch: publicBatch(rec) });
    done.push(step);
    plan =
      plan.kind === "approvals" && progress.splitSetup && wantAuto && !chain.autoClaim
        ? planFor({ ...chain, approvalsOk: true, missing: { erc20: [], erc1155: [] } }, true)
        : { kind: "skip" };
  }
  const notes = plan.kind === "note" ? [AUTO_CLAIM_OFF_NOTE] : [];

  let agent = await sessionKey(signerMod, { create: false });
  const health = sessionHealth(value, agent);
  if (!health.ok || health.daysLeft < 14 || args.rotate) {
    if (budgetLeftMs() < STEP_FLOOR_MS) return inProgress("session_key", done);
    const wait = await otherSetup("session_key");
    if (wait) return wait;
    const attempt = nextAttempt(progress, "session", readCache("batches", `${key}:session:${progress.session ?? 1}`));
    writeCache("setup", key, progress);
    const batchKey = `${key}:session:${attempt}`;
    const prior = readCache("batches", batchKey);
    if (prior?.sessionSigner) {
      if (!agent || agent.address.toLowerCase() !== prior.sessionSigner.toLowerCase()) {
        progress.session = attempt + 1;
        writeCache("setup", key, progress);
        throw new SkillError("SESSION_KEY_CHANGED", "The trading key changed while its grant was waiting.", { hint: "Run setup.mjs again." });
      }
    } else {
      const renew = health.code === "SESSION_EXPIRING" || health.code === "SESSION_EXPIRED" || health.ok;
      agent = await sessionKey(signerMod, { create: true, rotate: Boolean(agent) && (args.rotate || renew) });
    }
    const validUntil = prior?.validUntil ?? sessionValidUntil();
    const rec = await runBatch({
      signerMod,
      net,
      relayer,
      owner,
      wallet,
      kind: "sessionKey",
      calls: sessionKeyCalls(wallet, agent.address, validUntil),
      key: batchKey,
      metadata: "Authorize session key",
      extra: { sessionSigner: agent.address, validUntil },
      purpose: "Let Butler trade on Polymarket from this wallet",
      refileDeadCard: true,
    });
    if (rec.state !== "confirmed") return inProgress("session_key", done, { batch: publicBatch(rec) });
    const until = new Date(validUntil * 1000).toISOString();
    await agent.markApproved({ validUntil: until }).catch(() => null);
    await patchItem(signerMod, owner, {
      session: { address: agent.address, validUntil, scopes: SESSION_SCOPES, txId: rec.txId ?? null },
      clob: null,
    });
    ({ value } = await readItem(signerMod, owner));
    done.push("session_key");
  }

  if (!clobReady(value, agent)) {
    const creds = await clobCreds(net, { address: agent.address, signTypedData: (td) => agent.signTypedData(td) });
    await patchItem(signerMod, owner, { clob: creds });
    done.push("trading_login");
  }

  await releaseSetupLock(signerMod, owner, key);
  clearCache("setup", key);
  const final = sessionHealth((await readItem(signerMod, owner)).value, agent);
  return okEnvelope("ready", {
    wallet: owner,
    depositWallet: wallet,
    done,
    sessionKey: agent.address,
    sessionValidUntil: final.validUntil,
    autoClaim: wantAuto && notes.length === 0,
    ...(notes.length ? { notes } : {}),
    vaultState,
  });
}

await runScript(async () => {
  try {
    return await setup();
  } catch (err) {
    if (lockHolder && deadCard(err)?.declined) await releaseSetupLock(lockHolder.signerMod, lockHolder.owner, lockHolder.key);
    throw err;
  }
});
