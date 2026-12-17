import { KEY_FLAGS, SkillError, idempotencyKeyFrom, loadSigner, okEnvelope, parseArgs, readCache, runScript, setWalletScope } from "./lib/common.mjs";
import { depositWalletOf, netFrom, sessionKeyRevokeCalls } from "./lib/pm.mjs";
import { batchStatus, publicBatch, runBatch } from "./lib/batch.mjs";
import { patchItem, readItem, relayerReady, sessionKey } from "./lib/vault.mjs";

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), { ...KEY_FLAGS });
  const key = idempotencyKeyFrom(args, "revoke");
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const probe = await signerMod.mainSigner({ idempotencyKey: `${key}:probe` });
  setWalletScope(probe.walletScope);
  const owner = probe.address;
  const wallet = depositWalletOf(owner);
  const batchKey = `${key}:revoke`;
  const prior = readCache("batches", batchKey);
  const agent = await sessionKey(signerMod, { create: false });
  const target = prior?.sessionSigner ?? agent?.address ?? null;
  if (!target) return okEnvelope("done", { revoked: false, reason: "no trading key is kept here" });
  const { value } = await readItem(signerMod, owner);
  if (!relayerReady(value, owner)) {
    throw new SkillError("NEEDS_SETUP", "Polymarket sign-in is missing, so the key cannot be revoked from here.", { hint: "Run setup.mjs first (sign-in only), then revoke again." });
  }
  const rec = await runBatch({
    signerMod,
    net,
    relayer: value.relayer,
    owner,
    wallet,
    kind: "sessionKeyRevoke",
    calls: sessionKeyRevokeCalls(wallet, target),
    key: batchKey,
    metadata: "Revoke session key",
    extra: { sessionSigner: target },
    purpose: "Stop Butler trading on Polymarket from this wallet",
  });
  const status = batchStatus(rec);
  if (status === "done") {
    if (agent && agent.address.toLowerCase() === target.toLowerCase()) await agent.forget();
    await patchItem(signerMod, owner, { session: null, clob: null });
  }
  return okEnvelope(status, { revoked: status === "done", sessionKey: target, batch: publicBatch(rec) });
});
