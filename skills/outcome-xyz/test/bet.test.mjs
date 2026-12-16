import { test } from "node:test";
import assert from "node:assert/strict";
import { placeBet, parseBetArgs, depositAmount, sizeFor, limitFor } from "../scripts/bet.mjs";

const OPTS = { market: "50611", outcome: "YES", usd: 3, maxPrice: null, key: "k1", noDeposit: false, resume: "node bet.mjs" };
const plenty = { budgetLeft: () => 100_000, now: () => 0 };

function fake(script, { deposit = { fate: "placed" } } = {}) {
  const calls = [];
  return {
    calls,
    async script(name, args) {
      calls.push([name, ...args]);
      const out = script(name, args, calls);
      return { ok: true, status: null, data: {}, code: null, message: null, ...out };
    },
    async deposit(amount, key) {
      calls.push(["acp", amount, key]);
      return deposit;
    },
  };
}

const market = { data: { market: { sides: [{ outcome: "YES", bestAsk: 0.53 }, { outcome: "NO", bestAsk: 0.48 }] } } };
const ready = { status: "ready", data: { next: { status: "ready" }, walletScope: "duty" } };

async function caught(p) {
  try {
    await p;
  } catch (err) {
    return err;
  }
  assert.fail("expected a throw");
}

test("ready: one FAK under <key>:bet, capped at best ask + 2% and sized so it never spends past the budget", async () => {
  const steps = fake((name) => {
    if (name === "status.mjs") return ready;
    if (name === "markets.mjs") return market;
    if (name === "place_bet.mjs") return { status: "done", data: { orderStatus: "filled", filledShares: 5, avgPrice: 0.53 } };
  });
  const out = await placeBet(OPTS, steps, plenty);
  assert.equal(out.status, "done");
  assert.deepEqual(out.data.filledShares, 5);
  assert.equal(out.data.partial, false);
  assert.equal(out.data.costUsd, 2.65);
  const bet = steps.calls.find((c) => c[0] === "place_bet.mjs");
  assert.deepEqual(bet.slice(1), ["--market", "50611", "--outcome", "YES", "--side", "buy", "--size", "5", "--price", "0.5406", "--tif", "FAK", "--idempotency-key", "k1:bet"]);
  assert.ok(5 * 0.5406 <= OPTS.usd);
});

test("a partial fill says so", async () => {
  const steps = fake((name) => {
    if (name === "status.mjs") return ready;
    if (name === "markets.mjs") return market;
    if (name === "place_bet.mjs") return { status: "done", data: { orderStatus: "filled", filledShares: 2, avgPrice: 0.53 } };
  });
  const out = await placeBet(OPTS, steps, plenty);
  assert.equal(out.data.partial, true);
  assert.equal(out.data.orderedShares, 5);
});

test("the limit never goes past --max-price", () => {
  assert.equal(limitFor(0.53), 0.5406);
  assert.equal(limitFor(0.53, 0.535), 0.535);
});

test("needs_deposit: one acp move under <key>:dep, sized by status, then it waits", async () => {
  const steps = fake((name) => {
    if (name === "status.mjs") return { status: "needs_deposit", data: { next: { status: "needs_deposit", acpSendUsdc: 6.2 } } };
  });
  const out = await placeBet(OPTS, steps, plenty);
  assert.equal(out.status, "depositing");
  assert.deepEqual(steps.calls.filter((c) => c[0] === "acp"), [["acp", 6.2, "k1:dep"]]);
  assert.ok(!steps.calls.some((c) => c[0] === "place_bet.mjs"));
});

test("a short wallet is INSUFFICIENT_FUNDS; a refused deposit is DEPOSIT_REFUSED; --no-deposit never deposits", async () => {
  const status = () => ({ status: "needs_deposit", data: { next: { status: "needs_deposit" } } });
  assert.equal((await caught(placeBet(OPTS, fake(status, { deposit: { fate: "short", why: "wallet_short" } }), plenty))).code, "INSUFFICIENT_FUNDS");
  assert.equal((await caught(placeBet(OPTS, fake(status, { deposit: { fate: "refused", why: "no route" } }), plenty))).code, "DEPOSIT_REFUSED");
  const steps = fake(status);
  const out = await placeBet({ ...OPTS, noDeposit: true }, steps, plenty);
  assert.equal(out.status, "needs_deposit");
  assert.ok(!steps.calls.some((c) => c[0] === "acp"));
});

test("needs_agent then needs_spot then ready: sets up, moves spot, bets, in one run", async () => {
  let n = 0;
  const steps = fake((name) => {
    if (name === "status.mjs") {
      n++;
      if (n === 1) return { status: "needs_agent", data: { next: { status: "needs_agent" } } };
      if (n === 2) return { status: "needs_spot", data: { next: { status: "needs_spot" } } };
      return ready;
    }
    if (name === "markets.mjs") return market;
    if (name === "place_bet.mjs") return { status: "done", data: { orderStatus: "filled", filledShares: 5, price: 0.53 } };
    return { status: "done" };
  });
  const out = await placeBet(OPTS, steps, plenty);
  assert.equal(out.status, "done");
  assert.deepEqual(steps.calls.find((c) => c[0] === "setup_agent.mjs").slice(1), ["--idempotency-key", "k1:key"]);
  assert.deepEqual(steps.calls.find((c) => c[0] === "ensure_spot.mjs").slice(1, 3), ["--amount", "3.00"]);
});

test("a trading-key card stops the run as pending_owner_signature; a cut-short step is in_progress", async () => {
  const agent = { status: "needs_agent", data: { next: { status: "needs_agent" } } };
  const card = fake((name) => (name === "status.mjs" ? agent : { status: "pending_owner_signature" }));
  assert.equal((await placeBet(OPTS, card, plenty)).status, "pending_owner_signature");
  const cut = fake((name) => (name === "status.mjs" ? agent : { ok: null, code: "TIMEOUT" }));
  assert.equal((await placeBet(OPTS, cut, plenty)).status, "in_progress");
  const late = fake(() => ready);
  assert.equal((await placeBet(OPTS, late, { budgetLeft: () => 1000, now: () => 0 })).status, "in_progress");
  assert.equal(late.calls.length, 0);
});

test("nothing matched is NOT_FILLED; a reused key reads the account instead of betting again", async () => {
  const nomatch = fake((name) => (name === "status.mjs" ? ready : name === "markets.mjs" ? market : { ok: false, code: "EXCHANGE_ERROR" }));
  assert.equal((await caught(placeBet(OPTS, nomatch, plenty))).code, "NOT_FILLED");
  const reused = fake((name) => {
    if (name === "status.mjs") return ready;
    if (name === "markets.mjs") return market;
    if (name === "place_bet.mjs") return { ok: false, code: "KEY_REUSED" };
    if (name === "account.mjs") return { data: { positions: [{ marketId: "50611", outcome: "YES", shares: 5 }] } };
  });
  const out = await placeBet(OPTS, reused, plenty);
  assert.equal(out.status, "already_placed");
  assert.equal(out.data.heldShares, 5);
  assert.equal(reused.calls.filter((c) => c[0] === "place_bet.mjs").length, 1);
});

test("a lost answer is ORDER_UNKNOWN; no ask, over max and under $2 never bet", async () => {
  const lost = fake((name) => (name === "status.mjs" ? ready : name === "markets.mjs" ? market : { ok: null, code: "NO_JSON" }));
  assert.equal((await caught(placeBet(OPTS, lost, plenty))).code, "ORDER_UNKNOWN");
  const noAsk = fake((name) => (name === "status.mjs" ? ready : { data: { market: { sides: [{ outcome: "YES", bestAsk: null }] } } }));
  assert.equal((await caught(placeBet(OPTS, noAsk, plenty))).code, "NO_ASK");
  const over = fake((name) => (name === "status.mjs" ? ready : market));
  assert.equal((await caught(placeBet({ ...OPTS, maxPrice: 0.5 }, over, plenty))).code, "ABOVE_MAX_PRICE");
  const small = fake((name) => (name === "status.mjs" ? ready : { data: { market: { sides: [{ outcome: "YES", bestAsk: 0.9 }] } } }));
  assert.equal((await caught(placeBet({ ...OPTS, usd: 2 }, small, plenty))).code, "TOO_SMALL");
  for (const s of [noAsk, over, small]) assert.ok(!s.calls.some((c) => c[0] === "place_bet.mjs"));
});

test("arguments, deposit size and share size", () => {
  assert.throws(() => parseBetArgs(["--market", "1", "--outcome", "MAYBE", "--usd", "3", "--idempotency-key", "k"]), { code: "BAD_ARGS" });
  assert.throws(() => parseBetArgs(["--market", "1", "--outcome", "YES", "--usd", "1.5", "--idempotency-key", "k"]), { code: "BAD_ARGS" });
  assert.throws(() => parseBetArgs(["--market", "abc", "--outcome", "YES", "--usd", "3", "--idempotency-key", "k"]), { code: "BAD_ARGS" });
  const ok = parseBetArgs(["--market", "50611", "--outcome", "no", "--usd", "3", "--idempotency-key", "k"]);
  assert.equal(ok.outcome, "NO");
  assert.equal(ok.usd, 3);
  assert.equal(depositAmount({ acpSendUsdc: 4 }, 3), 5.5);
  assert.equal(depositAmount({}, 6), 7.5);
  assert.equal(sizeFor(3, 0.53), 5);
  assert.equal(sizeFor(2.65, 0.53), 5);
});

test("a fill or partial fill remembers where it was placed from; an unfilled bet does not", async () => {
  const run = async (data) => {
    const remembered = [];
    const steps = fake((name) => {
      if (name === "status.mjs") return ready;
      if (name === "markets.mjs") return market;
      if (name === "place_bet.mjs") return { status: "done", data: { wallet: "0xabc", coin: "#506110", avgPrice: 0.53, ...data } };
    });
    await placeBet(OPTS, steps, { ...plenty, remember: (...a) => remembered.push(a) });
    return remembered;
  };
  assert.deepEqual(await run({ orderStatus: "filled", filledShares: 5 }), [["0xabc", "#506110", null]]);
  assert.equal((await run({ orderStatus: "filled", filledShares: 2 })).length, 1);
  assert.deepEqual(await run({ orderStatus: "resting", filledShares: 0 }), []);
});
