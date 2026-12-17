import { SkillError, fromMicro, loadSigner, okEnvelope, parseArgs, parseUsdAmount, runScript, setWalletScope } from "./lib/common.mjs";
import { BLOCKED_HINT, assertRegion, depositWalletOf, netFrom, readBalances, readSetupState, sessionSigners, walletDeployed } from "./lib/pm.mjs";
import { clobReady, computeNext, readItem, relayerReady, sessionHealth, sessionKey, vaultSummary } from "./lib/vault.mjs";

const REGION_CODES = new Set(["GEOBLOCKED", "EXIT_MISMATCH", "COUNTRY_UNKNOWN", "PROXY_OFF"]);

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), { need: { type: "string" } });
  const needUsd = args.need === undefined ? 1 : parseUsdAmount(args.need, "need", 2);
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const probe = await signerMod.mainSigner({});
  setWalletScope(probe.walletScope);
  const owner = probe.address;
  const wallet = depositWalletOf(owner);
  let geo;
  let blockedLocally = null;
  try {
    geo = await assertRegion(net, { allowBlocked: true });
  } catch (err) {
    if (err instanceof SkillError && err.code === "VENUE_BLOCKED_LOCALLY") {
      blockedLocally = err;
      geo = { blocked: false, country: err.data?.country ?? null };
    } else if (err instanceof SkillError && REGION_CODES.has(err.code)) {
      const status = err.code === "COUNTRY_UNKNOWN" ? "country_unknown" : err.code === "PROXY_OFF" ? "proxy_off" : "geoblocked";
      return okEnvelope(status, { next: { status, code: err.code, reason: err.message, hint: err.hint }, region: err.data ?? null });
    } else {
      throw err;
    }
  }
  const [{ value, state: vaultState }, agent, deployed, chain, balances] = await Promise.all([
    readItem(signerMod, owner),
    sessionKey(signerMod, { create: false }),
    walletDeployed(net, wallet),
    readSetupState(net, wallet),
    readBalances(net, { wallet }),
  ]);
  let session = sessionHealth(value, agent);
  let verified = null;
  if (!blockedLocally && session.ok && clobReady(value, agent)) {
    const listed = await sessionSigners(net, value.clob).catch(() => null);
    if (Array.isArray(listed)) {
      verified = listed.some((s) => s.address === agent.address.toLowerCase());
      if (!verified) session = { ok: false, code: "NEEDS_SETUP", daysLeft: null, validUntil: null };
    }
  }
  const cashUsd = fromMicro(balances.pusdMicro);
  const computed = computeNext({
    relayerKey: relayerReady(value, owner),
    deployed: deployed || chain.deployed,
    approvalsOk: chain.approvalsOk,
    session,
    clob: clobReady(value, agent),
    autoClaim: chain.autoClaim,
    cashUsd,
    needUsd,
  });
  const isDeployed = deployed || chain.deployed;
  const moneyOut = blockedLocally?.data?.moneyOut === true;
  let next;
  if (blockedLocally) {
    const needsSetup = moneyOut && (!relayerReady(value, owner) || !isDeployed);
    next = {
      status: "blocked_locally",
      code: "VENUE_BLOCKED_LOCALLY",
      reason: blockedLocally.message,
      hint: blockedLocally.hint,
      moneyOut,
      step: !moneyOut ? null : needsSetup ? "setup" : "withdraw",
      command: !moneyOut ? null : needsSetup ? "setup.mjs" : "withdraw.mjs or claim.mjs",
    };
  } else next = geo.blocked
    ? { status: "geoblocked", code: "GEOBLOCKED", reason: `Polymarket isn't available for new bets in ${geo.country}.`, hint: BLOCKED_HINT, canSell: true }
    : computed;
  return okEnvelope(next.status, {
    wallet: owner,
    depositWallet: wallet,
    region: { country: geo.country, blocked: geo.blocked, ...(blockedLocally ? { blockedLocally: true } : {}) },
    account: { deployed: deployed || chain.deployed, approvals: chain.approvalsOk, autoClaim: chain.autoClaim },
    trading: { ...vaultSummary(value, agent), daysLeft: session.daysLeft, verified },
    vaultState,
    cashUsd,
    next,
  });
});
