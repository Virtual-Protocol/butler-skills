import { badArgs, fromMicro, loadSigner, okEnvelope, parseArgs, round6, runScript, setWalletScope } from "./lib/common.mjs";
import { activityOf, depositWalletOf, netFrom, positionsOf, readBalances } from "./lib/pm.mjs";

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), { activity: { type: "string" } });
  const activity = args.activity === undefined ? 0 : Number(args.activity);
  if (!Number.isInteger(activity) || activity < 0 || activity > 50) throw badArgs("--activity is 0-50 rows");
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const probe = await signerMod.mainSigner({});
  setWalletScope(probe.walletScope);
  const owner = probe.address;
  const wallet = depositWalletOf(owner);
  const [balances, positions, rows] = await Promise.all([
    readBalances(net, { wallet, owner }),
    positionsOf(net, wallet),
    activity > 0 ? activityOf(net, wallet, null, activity) : Promise.resolve([]),
  ]);
  const open = positions.filter((p) => !p.redeemable);
  const won = positions.filter((p) => p.redeemable && (p.valueUsd ?? 0) > 0);
  const lost = positions.filter((p) => p.redeemable && !((p.valueUsd ?? 0) > 0));
  const view = (p) => ({
    market: p.slug,
    question: p.title,
    outcome: p.outcome,
    tokenId: p.tokenId,
    shares: p.shares,
    avgPrice: p.avgPrice,
    price: p.price,
    valueUsd: p.valueUsd,
    pnlUsd: p.avgPrice !== null && p.price !== null ? round6((p.price - p.avgPrice) * p.shares) : null,
  });
  const cashUsd = fromMicro(balances.pusdMicro);
  return okEnvelope("done", {
    wallet: owner,
    depositWallet: wallet,
    cashUsd,
    positionsValueUsd: round6(open.reduce((s, p) => s + (p.valueUsd ?? 0), 0)),
    walletPolygonUsdcE: fromMicro(balances.usdcMicro),
    positions: open.map(view),
    wonUnclaimed: won.map(view),
    lostResolved: lost.map((p) => ({ market: p.slug, question: p.title, outcome: p.outcome, shares: p.shares })),
    activity: rows.slice(0, activity).map((a) => ({
      type: a.type ?? null,
      at: Number.isFinite(Number(a.timestamp)) ? new Date(Number(a.timestamp) * 1000).toISOString() : null,
      question: a.title ?? null,
      outcome: a.outcome ?? null,
      side: a.side ?? null,
      shares: a.size == null ? null : Number(a.size),
      usd: a.usdc_size == null ? null : Number(a.usdc_size),
      price: a.price == null ? null : Number(a.price),
      txHash: a.transaction_hash ?? a.transactionHash ?? null,
    })),
  });
});
