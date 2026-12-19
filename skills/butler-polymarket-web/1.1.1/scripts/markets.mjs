import { badArgs, okEnvelope, parseArgs, runScript, SkillError } from "./lib/common.mjs";
import { gammaGet, netFrom, readGammaMarket, roundSlugs, startFacts } from "./lib/pm.mjs";

function compact(m, nowMs) {
  return {
    slug: m.slug,
    question: m.question,
    option: m.option,
    outcomes: m.outcomes,
    negRisk: m.negRisk,
    tickSize: m.tickSize,
    accepting: m.accepting,
    closed: m.closed,
    startsAt: m.startsAt,
    ...startFacts(m.startsAt, nowMs),
    endsAt: m.endsAt,
    volume24h: m.volume24h,
  };
}

function fromRows(rows, limit, nowMs) {
  return (Array.isArray(rows) ? rows : [])
    .map(readGammaMarket)
    .filter(Boolean)
    .slice(0, limit)
    .map((m) => compact(m, nowMs));
}

await runScript(async () => {
  const args = parseArgs(process.argv.slice(2), {
    query: { type: "string" },
    slug: { type: "string" },
    event: { type: "string" },
    trending: { type: "boolean" },
    round: { type: "string" },
    limit: { type: "string" },
  });
  const limit = args.limit === undefined ? 8 : Number(args.limit);
  if (!Number.isInteger(limit) || limit < 1 || limit > 25) throw badArgs("--limit is 1-25");
  const modes = [args.query !== undefined, args.slug !== undefined, args.event !== undefined, args.trending, args.round !== undefined].filter(Boolean).length;
  if (modes > 1) throw badArgs("pass one of --query, --slug, --event, --round or --trending");
  const net = netFrom(null);
  const nowMs = Date.now();
  if (args.round !== undefined) {
    const rounds = roundSlugs(args.round, nowMs);
    const markets = [];
    for (const [i, r] of rounds.entries()) {
      const m = readGammaMarket(await gammaGet(net, `/markets/slug/${encodeURIComponent(r.slug)}`));
      if (!m) continue;
      markets.push({ ...compact({ ...m, startsAt: new Date(r.startsAt * 1000).toISOString().replace(".000Z", "Z") }, nowMs), live: i === 0, secondsLeft: Math.max(0, r.endsAt - Math.floor(nowMs / 1000)) });
    }
    if (markets.length === 0) throw new SkillError("NOT_FOUND", `No live Polymarket round for ${args.round}.`, { hint: "Try again in a minute." });
    return okEnvelope("done", { round: args.round, markets });
  }
  if (args.slug !== undefined) {
    if (!/^[a-z0-9][a-z0-9-]{0,199}$/i.test(args.slug)) throw badArgs("--slug is a market slug");
    const m = readGammaMarket(await gammaGet(net, `/markets/slug/${encodeURIComponent(args.slug)}`));
    if (!m) throw new SkillError("NOT_FOUND", `No Polymarket market ${args.slug}.`, { hint: "Search with --query." });
    return okEnvelope("done", { markets: [compact(m, nowMs)] });
  }
  if (args.event !== undefined) {
    if (!/^[a-z0-9][a-z0-9-]{0,199}$/i.test(args.event)) throw badArgs("--event is an event slug");
    const ev = await gammaGet(net, `/events/slug/${encodeURIComponent(args.event)}`);
    if (!ev) throw new SkillError("NOT_FOUND", `No Polymarket event ${args.event}.`, { hint: "Search with --query." });
    return okEnvelope("done", { event: { slug: ev.slug, title: ev.title ?? null }, markets: fromRows(ev.markets, 25, nowMs) });
  }
  if (args.query !== undefined) {
    const q = args.query.trim();
    if (!q || q.length > 120) throw badArgs("--query is 1-120 characters");
    const res = await gammaGet(net, `/public-search?q=${encodeURIComponent(q)}&limit_per_type=10&events_status=active`);
    const events = Array.isArray(res?.events) ? res.events : [];
    const markets = [];
    for (const ev of events) {
      for (const m of fromRows(ev.markets, 25, nowMs)) {
        if (m.accepting) markets.push({ ...m, event: ev.slug ?? null });
      }
    }
    return okEnvelope("done", { query: q, markets: markets.slice(0, limit) });
  }
  const rows = await gammaGet(net, `/markets?active=true&closed=false&order=volume24hr&ascending=false&limit=${limit}`);
  return okEnvelope("done", { trending: true, markets: fromRows(rows, limit, nowMs) });
});
