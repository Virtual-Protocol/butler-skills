import { SkillError, badArgs, fromMicro, readCache, writeCache, round6 } from "./common.mjs";
import {
  MIN_BUY_USD,
  buildOrder,
  findOrder,
  isRegionRejection,
  marketBySlug,
  marketOrderAmounts,
  marketPrice,
  orderBody,
  orderBook,
  orderDomain,
  orderHash,
  orderTypedData,
  pickOutcome,
  postOrder,
  readOrderResponse,
  saltFromKey,
  wrapOrderSignature,
} from "./pm.mjs";

export function sameRequest(a, b) {
  return JSON.stringify(a) === JSON.stringify(b);
}

export function refusalFor(status, message) {
  const text = String(message ?? "");
  if (isRegionRejection(status, text)) {
    return new SkillError("GEOBLOCKED", `Polymarket refused this order from the owner's country (${text.slice(0, 160) || status}). Nothing was traded.`, {
      hint: "Say: Polymarket refused trading this from your country. Do not retry it and offer no other way.",
      status: "geoblocked",
      data: { sent: true, traded: false, httpStatus: status },
    });
  }
  if (status === 401 || /api key|unauthorized|invalid credentials/i.test(text)) {
    return new SkillError("NEEDS_SETUP", `Polymarket refused the trading login (${text.slice(0, 160) || status}). Nothing was traded.`, {
      hint: "Run setup.mjs (no card for this step), then retry once with the SAME key.",
      status: "needs_setup",
      data: { sent: true, traded: false },
    });
  }
  if (/balance|allowance/i.test(text)) {
    return new SkillError("INSUFFICIENT_CASH", `Polymarket says the account cannot pay for this order (${text.slice(0, 160)}). Nothing was traded.`, {
      hint: "Run account.mjs; deposit or sell less.",
      data: { sent: true, traded: false },
    });
  }
  if (/no orders found|FAK orders are partially filled or killed/i.test(text)) {
    return new SkillError("NOT_FILLED", "Nothing matched at that price (the book moved before the order arrived); nothing was traded.", {
      hint: "Tell the owner; ask before trying again with a NEW key.",
      data: { sent: true, traded: false, httpStatus: status },
    });
  }
  return new SkillError("VENUE_REFUSED", `Polymarket refused the order: ${text.slice(0, 200) || status}. Nothing was traded.`, {
    hint: "Tell the owner why; do not change the market or amount on your own.",
    data: { sent: true, traded: false },
  });
}

function fromTrades(trades, side) {
  let shares = 0;
  let usd = 0;
  for (const t of trades) {
    const size = Number(t.size);
    const price = Number(t.price);
    if (Number.isFinite(size) && Number.isFinite(price)) {
      shares += size;
      usd += size * price;
    }
  }
  return {
    filledShares: round6(shares),
    avgPrice: shares > 0 ? round6(usd / shares) : null,
    costUsd: side === "BUY" ? round6(usd) : null,
    proceedsUsd: side === "SELL" ? round6(usd) : null,
  };
}

function result(rec, extra) {
  return { orderHash: rec.hash, side: rec.request.side, tokenId: rec.request.tokenId, limitPrice: rec.price, ...extra };
}

async function lookup(net, creds, rec) {
  const found = await findOrder(net, creds, {
    hash: rec.hash,
    wallet: rec.wallet,
    tokenId: rec.request.tokenId,
    sinceSeconds: Math.floor(Number(rec.order.timestamp) / 1000),
  });
  if (found.trades.length > 0) {
    return { ...fromTrades(found.trades, rec.request.side), orderStatus: "matched", orderId: rec.hash, source: "trades" };
  }
  if (found.order) {
    const matched = Number(found.order.size_matched ?? found.order.sizeMatched ?? 0);
    const price = Number(found.order.price ?? rec.price);
    return {
      filledShares: round6(matched),
      avgPrice: matched > 0 ? price : null,
      costUsd: rec.request.side === "BUY" ? round6(matched * price) : null,
      proceedsUsd: rec.request.side === "SELL" ? round6(matched * price) : null,
      orderStatus: String(found.order.status ?? "found").toLowerCase(),
      orderId: rec.hash,
      source: "order",
    };
  }
  return null;
}

const STILL_OPEN = new Set(["live", "delayed", "found"]);

function notFilledReplay(out) {
  const status = out.orderStatus ? ` (Polymarket shows it ${out.orderStatus})` : "";
  return new SkillError("NOT_FILLED", `This order ended with nothing filled${status}; nothing was traded.`, {
    hint: "Nothing was traded. Tell the owner; a new attempt needs a NEW key.",
    data: { ...out, sent: true, traded: false },
  });
}

function unknownError(rec, why) {
  return new SkillError("ORDER_UNKNOWN", `The order may have reached Polymarket (${why}); no fill is visible yet. Nothing new was sent.`, {
    hint: "Do NOT place it again. Run account.mjs in a minute, or re-run this exact command (same key): it only looks the order up.",
    data: { orderHash: rec.hash, sent: "unknown" },
  });
}

async function send(net, creds, key, rec) {
  writeCache("orders", key, { ...rec, state: "sending" });
  let r;
  try {
    r = await postOrder(net, creds, rec.body);
  } catch (err) {
    if (err?.data?.sent === false) {
      writeCache("orders", key, { ...rec, state: "signed" });
      throw err;
    }
    writeCache("orders", key, { ...rec, state: "unknown" });
    throw unknownError(rec, err?.code ?? "no answer");
  }
  if (r.status >= 500) {
    writeCache("orders", key, { ...rec, state: "unknown" });
    throw unknownError(rec, `HTTP ${r.status}`);
  }
  if (r.status !== 200) {
    const err = refusalFor(r.status, r.json?.error ?? r.json?.errorMsg ?? r.text);
    writeCache("orders", key, { ...rec, state: "refused", refusal: { code: err.code, message: err.message } });
    throw err;
  }
  const answer = readOrderResponse(r.json, rec.request.side);
  if (!answer.ok) {
    const out = result(rec, { filledShares: 0, avgPrice: null, orderStatus: answer.code === "unmatched" ? "not_filled" : "refused", why: answer.message });
    writeCache("orders", key, { ...rec, state: "done", result: out });
    if (answer.code === "unmatched" || /no orders found|not filled|fully filled/i.test(answer.message)) {
      throw new SkillError("NOT_FILLED", "Nothing matched at that price; nothing was traded.", { hint: "Tell the owner; ask before trying again with a NEW key.", data: out });
    }
    throw refusalFor(r.status, answer.message);
  }
  if (answer.orderStatus === "delayed" || (answer.orderStatus === "live" && !(answer.filledShares > 0))) {
    writeCache("orders", key, { ...rec, state: "unknown" });
    throw unknownError(rec, `Polymarket answered ${answer.orderStatus}`);
  }
  const out = result(rec, {
    filledShares: answer.filledShares,
    avgPrice: answer.avgPrice,
    costUsd: answer.costUsd,
    proceedsUsd: answer.proceedsUsd,
    orderStatus: answer.orderStatus,
    orderId: answer.orderId,
    transactionHashes: answer.transactionHashes,
  });
  writeCache("orders", key, { ...rec, state: "done", result: out });
  if (!(answer.filledShares > 0)) throw new SkillError("NOT_FILLED", "The order was accepted but nothing filled.", { hint: "Nothing was traded.", data: out });
  return out;
}

export async function placeMarketOrder({ net, agent, creds, wallet, request, amount, key, now = Date.now() }) {
  const prior = readCache("orders", key);
  if (prior) {
    if (!sameRequest(prior.request, request)) {
      throw new SkillError("KEY_REUSED", "This --idempotency-key already placed a different order; nothing new was sent.", {
        hint: "Run account.mjs to see it. Use a NEW key only for a new order your owner asked for.",
        data: { orderHash: prior.hash },
      });
    }
    if (prior.state === "done") {
      const out = { ...prior.result, replayed: true };
      if (!(out.filledShares > 0)) throw notFilledReplay(out);
      return out;
    }
    if (prior.state === "refused") {
      throw new SkillError(prior.refusal?.code ?? "VENUE_REFUSED", `${prior.refusal?.message ?? "Polymarket refused this order."} (replayed)`, {
        hint: "Nothing was traded. A new attempt needs a NEW key.",
      });
    }
    if (prior.state === "signed") return send(net, creds, key, prior);
    const seen = await lookup(net, creds, prior);
    if (seen && !(seen.filledShares > 0) && STILL_OPEN.has(seen.orderStatus)) throw unknownError(prior, `Polymarket shows it ${seen.orderStatus}`);
    if (seen) {
      const out = result(prior, seen);
      writeCache("orders", key, { ...prior, state: "done", result: out });
      if (!(out.filledShares > 0)) throw notFilledReplay({ ...out, replayed: true });
      return { ...out, replayed: true };
    }
    throw unknownError(prior, "looked up by its hash");
  }
  const book = await orderBook(net, request.tokenId);
  const { price } = marketPrice({ book, side: request.side, amount, limit: request.limit ?? null });
  const tick = String(book.tick_size ?? "0.01");
  const { makerAmount, takerAmount } = marketOrderAmounts({ side: request.side, amount, price, tick });
  if (makerAmount <= 0n || takerAmount <= 0n) throw new SkillError("BAD_ARGS", "The order rounds to zero; use a bigger amount.");
  if (request.side === "BUY" && makerAmount < BigInt(MIN_BUY_USD * 1e6)) {
    throw new SkillError("BAD_ARGS", `Polymarket's smallest buy is $${MIN_BUY_USD}.`, { hint: `Bet at least $${MIN_BUY_USD}.` });
  }
  const domain = orderDomain(request.tokenId, book.neg_risk === true);
  const order = buildOrder({ wallet, tokenId: request.tokenId, side: request.side, makerAmount, takerAmount, salt: saltFromKey(key), timestamp: now });
  const signature = await agent.signTypedData(orderTypedData(order, domain));
  const wrapped = wrapOrderSignature(signature, order, domain, agent.address);
  const rec = {
    request,
    wallet,
    price,
    domain,
    order,
    hash: orderHash(order, domain),
    body: orderBody(order, wrapped, creds.apiKey, "FAK"),
    state: "signed",
  };
  writeCache("orders", key, rec);
  return send(net, creds, key, rec);
}

export function sharesToSell({ heldMicro, shares, percent, all }) {
  const held = fromMicro(heldMicro);
  let want;
  if (all) want = held;
  else if (percent !== null) want = (held * percent) / 100;
  else want = shares;
  const floored = Math.floor(want * 100 + 1e-9) / 100;
  return Math.min(floored, Math.floor(held * 100 + 1e-9) / 100);
}

export const TARGET_FLAGS = {
  market: { type: "string" },
  outcome: { type: "string" },
  token: { type: "string" },
};

export async function resolveTarget(net, args, { needOpen = true } = {}) {
  if (args.token !== undefined) {
    if (!/^\d{1,80}$/.test(args.token)) throw badArgs("--token is an outcome token id (digits) from markets.mjs or account.mjs");
    if (args.market !== undefined || args.outcome !== undefined) throw badArgs("pass --token alone, or --market with --outcome");
    return { tokenId: args.token, market: null, outcome: null };
  }
  if (args.market === undefined || args.outcome === undefined) throw badArgs("pass --market <slug> --outcome <name>, or --token <id>");
  const market = await marketBySlug(net, args.market);
  if (needOpen && !market.accepting) {
    throw new SkillError("MARKET_CLOSED", `${market.question} is not taking orders now.`, {
      hint: "Nothing was sent. If it resolved, claim.mjs collects any winnings.",
      data: { market: market.slug, closed: market.closed },
    });
  }
  const outcome = pickOutcome(market, args.outcome);
  return { tokenId: outcome.tokenId, market, outcome: outcome.name };
}
