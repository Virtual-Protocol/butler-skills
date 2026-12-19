import { createHash, createHmac } from "node:crypto";
import {
  concatHex,
  decodeFunctionResult,
  encodeAbiParameters,
  encodeFunctionData,
  getAddress,
  getContractAddress,
  hashTypedData,
  keccak256,
  maxUint256,
  pad,
  parseAbi,
  stringToHex,
  toHex,
} from "viem";
import { SkillError, proxySkillError, sleep, stepBudgetMs, fromMicro } from "./common.mjs";

export const CHAIN_ID = 137;
export const BASE_CHAIN_ID = 8453;

export const HOSTS = {
  clob: "https://clob.polymarket.com",
  relayer: "https://relayer-v2.polymarket.com",
  gamma: "https://gamma-api.polymarket.com",
  data: "https://data-api.polymarket.com",
  bridge: "https://bridge.polymarket.com",
  site: "https://polymarket.com",
};

export const POLYGON_RPC = "https://polygon-bor-rpc.publicnode.com";
export const BASE_RPC = "https://mainnet.base.org";

export const WALLET_FACTORY = "0x00000000000Fb5C9ADea0298D729A0CB3823Cc07";
export const WALLET_BEACON = "0x7A18EDfe055488A3128f01F563e5B479D92ffc3a";
export const WALLET_IMPLEMENTATION = "0x58CA52ebe0DadfdF531Cde7062e76746de4Db1eB";

export const CONTRACTS = {
  collateralToken: "0xC011a7E12a19f7B1f670d46F03B03f3342E82DFB",
  conditionalTokens: "0x4D97DCd97eC945f40cF65F87097ACe5EA0476045",
  negRiskAdapter: "0xd91E80cF2E7be2e162c6513ceD06f1dD0dA35296",
  collateralAdapter: "0xAdA100Db00Ca00073811820692005400218FcE1f",
  negRiskCollateralAdapter: "0xadA2005600Dec949baf300f4C6120000bDB6eAab",
  standardExchange: "0xE111180000d2663C0091e4f400237545B87B996B",
  negRiskExchange: "0xe2222d279d744050d28e00520010520000310F59",
  exchangeV3: "0xe3333700cA9d93003F00f0F71f8515005F6c00Aa",
  protocolV2Router: "0x12121212006e4CD160D18e3f00711DA5c3372600",
  binaryModule: "0x1000008dD9001B968442c1000017eaE6E0dA00Ba",
  negRiskModule: "0x200000900045e3B6259600682756002200028933",
  positionManager: "0x006F54F7f9A22e0000CC2AB60031000000ae9fEF",
  autoRedeemOperator: "0xa1200000d0002264C9a1698e001292D00E1b00af",
  perpsDepositContract: "0xDCa4af75705dbB50f62437045afF9921947917d2",
};

export const PUSD = CONTRACTS.collateralToken;
export const USDC = "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359";
export const USDC_E = "0x2791Bca1f2de4661ED88A30C99A7a9449Aa84174";
export const AUTO_REDEEM_OPERATOR = "0xF3cFb6a6eBFeB51876289Eb235719EB1C65252B0";
export const BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";

export const UA = "butler-polymarket/1.0";
export const SITE_HEADERS = {
  "user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
  origin: "https://polymarket.com",
  referer: "https://polymarket.com/",
};

export const SESSION_SCOPES = ["CLOB"];
export const SESSION_LIFETIME_SECONDS = 4_315 * 60 * 60;
export const SESSION_RENEW_DAYS = 14;
export const BATCH_DEADLINE_SECONDS = 55 * 60;
export const MIN_DEPOSIT_USD = 3;
export const MIN_WITHDRAW_USD = 3;
export const MAX_WITHDRAW_USD = 10_000;
export const BRIDGE_SUPPORT = "https://intercom.help/funxyz/en/articles/10732578-contact-us";
export const MIN_BUY_USD = 1;

const BEACON_PREFIX = 0x6100523d8160233d3973n;
const BEACON_CODE =
  "0x60195155f3363d3d373d3d363d602036600436635c60da1b60e01b36527fa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50545afa5036515af43d6000803e604d573d6000fd5b3d6000f3";
const UUPS_PREFIX = 0x61003d3d8160233d3973n;
const UUPS_CODE =
  "0x60095155f3363d3d373d3d363d7f360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc545af43d6000803e6038573d6000fd5b3d6000f3";

function proxyWalletAddress(prefixBase, logic, code, owner) {
  const args = encodeAbiParameters([{ type: "address" }, { type: "bytes32" }], [WALLET_FACTORY, pad(getAddress(owner), { size: 32 })]);
  const prefix = toHex(prefixBase + (BigInt((args.length - 2) / 2) << 56n), { size: 10 });
  return getContractAddress({
    opcode: "CREATE2",
    from: WALLET_FACTORY,
    salt: keccak256(args),
    bytecodeHash: keccak256(concatHex([prefix, logic, code, args])),
  });
}

export function depositWalletOf(owner) {
  return proxyWalletAddress(BEACON_PREFIX, WALLET_BEACON, BEACON_CODE, owner);
}

export function legacyDepositWalletOf(owner) {
  return proxyWalletAddress(UUPS_PREFIX, WALLET_IMPLEMENTATION, UUPS_CODE, owner);
}

const ERC20_ABI = parseAbi([
  "function approve(address spender, uint256 amount)",
  "function transfer(address recipient, uint256 amount)",
  "function allowance(address owner, address spender) view returns (uint256)",
  "function balanceOf(address account) view returns (uint256)",
]);
const ERC1155_ABI = parseAbi([
  "function setApprovalForAll(address operator, bool approved)",
  "function isApprovedForAll(address account, address operator) view returns (bool)",
  "function balanceOf(address account, uint256 id) view returns (uint256)",
]);
const WALLET_ABI = parseAbi([
  "function authorizeSessionSigner(address sessionSigner, uint256 validUntil)",
  "function revokeSessionSigner(address sessionSigner)",
]);
const CTF_ABI = parseAbi([
  "function redeemPositions(address collateralToken, bytes32 parentCollectionId, bytes32 conditionId, uint256[] indexSets)",
]);
const BYTES32_ZERO = `0x${"00".repeat(32)}`;

const call = (target, data) => ({ target, value: "0", data });

export const REQUIRED_ERC20_APPROVALS = [
  { token: CONTRACTS.collateralToken, spender: CONTRACTS.standardExchange },
  { token: CONTRACTS.collateralToken, spender: CONTRACTS.negRiskExchange },
  { token: CONTRACTS.collateralToken, spender: CONTRACTS.collateralAdapter },
  { token: CONTRACTS.collateralToken, spender: CONTRACTS.negRiskCollateralAdapter },
  { token: CONTRACTS.collateralToken, spender: CONTRACTS.protocolV2Router },
  { token: CONTRACTS.collateralToken, spender: CONTRACTS.exchangeV3 },
  { token: CONTRACTS.collateralToken, spender: CONTRACTS.perpsDepositContract },
];

export const REQUIRED_ERC1155_APPROVALS = [
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.standardExchange },
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.negRiskExchange },
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.collateralAdapter },
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.negRiskCollateralAdapter },
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.autoRedeemOperator },
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.binaryModule },
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.negRiskModule },
  { token: CONTRACTS.positionManager, operator: CONTRACTS.protocolV2Router },
  { token: CONTRACTS.positionManager, operator: CONTRACTS.exchangeV3 },
  { token: CONTRACTS.positionManager, operator: CONTRACTS.autoRedeemOperator },
];

export const AUTO_REDEEM_APPROVALS = [
  { token: CONTRACTS.conditionalTokens, operator: AUTO_REDEEM_OPERATOR },
  { token: CONTRACTS.conditionalTokens, operator: CONTRACTS.autoRedeemOperator },
  { token: CONTRACTS.positionManager, operator: CONTRACTS.autoRedeemOperator },
];

export function approvalsCalls(missing = null) {
  const erc20 = missing?.erc20 ?? REQUIRED_ERC20_APPROVALS;
  const erc1155 = missing?.erc1155 ?? REQUIRED_ERC1155_APPROVALS;
  return [
    ...erc20.map((a) => call(a.token, encodeFunctionData({ abi: ERC20_ABI, functionName: "approve", args: [a.spender, maxUint256] }))),
    ...erc1155.map((a) => call(a.token, encodeFunctionData({ abi: ERC1155_ABI, functionName: "setApprovalForAll", args: [a.operator, true] }))),
  ];
}

export function autoRedeemCalls() {
  return AUTO_REDEEM_APPROVALS.map((a) =>
    call(a.token, encodeFunctionData({ abi: ERC1155_ABI, functionName: "setApprovalForAll", args: [a.operator, true] })),
  );
}

const samePair = (a, b) => a.token.toLowerCase() === b.token.toLowerCase() && a.operator.toLowerCase() === b.operator.toLowerCase();

export function setupCalls(missing = null, autoMissing = null) {
  const covered = missing?.erc1155 ?? REQUIRED_ERC1155_APPROVALS;
  const extra = (autoMissing ?? AUTO_REDEEM_APPROVALS).filter((a, i, all) => !covered.some((c) => samePair(c, a)) && all.findIndex((b) => samePair(a, b)) === i);
  return [
    ...approvalsCalls(missing),
    ...extra.map((a) => call(a.token, encodeFunctionData({ abi: ERC1155_ABI, functionName: "setApprovalForAll", args: [a.operator, true] }))),
  ];
}

export function setupPlan(chain, { autoClaim, cardFree }) {
  const wantAuto = Boolean(autoClaim) && !chain.autoClaim;
  if (!chain.approvalsOk) {
    if (wantAuto) return { kind: "setup", calls: setupCalls(chain.missing, chain.autoMissing) };
    return { kind: "approvals", calls: approvalsCalls(chain.missing) };
  }
  if (!wantAuto) return { kind: "skip" };
  if (cardFree) return { kind: "autoRedeem", calls: autoRedeemCalls() };
  return { kind: "note" };
}

export function redeemCalls(conditionId, negRisk = false) {
  if (!/^0x[0-9a-fA-F]{64}$/.test(String(conditionId))) throw new SkillError("BAD_ARGS", "conditionId must be 32 bytes of hex");
  const adapter = negRisk ? CONTRACTS.negRiskCollateralAdapter : CONTRACTS.collateralAdapter;
  return [
    call(
      adapter,
      encodeFunctionData({ abi: CTF_ABI, functionName: "redeemPositions", args: [PUSD, BYTES32_ZERO, conditionId, [1n, 2n]] }),
    ),
  ];
}

export function sessionKeyCalls(wallet, sessionSigner, validUntil) {
  return [call(wallet, encodeFunctionData({ abi: WALLET_ABI, functionName: "authorizeSessionSigner", args: [sessionSigner, BigInt(validUntil)] }))];
}

export function sessionKeyRevokeCalls(wallet, sessionSigner) {
  return [call(wallet, encodeFunctionData({ abi: WALLET_ABI, functionName: "revokeSessionSigner", args: [sessionSigner] }))];
}

export function withdrawToBaseCalls(amountMicro, bridge) {
  const amount = BigInt(amountMicro);
  if (amount <= 0n) throw new SkillError("BAD_ARGS", "a withdrawal must be more than 0");
  if (typeof bridge !== "string" || !/^0x[0-9a-fA-F]{40}$/.test(bridge)) throw new SkillError("BAD_ARGS", "the bridge address is not an address");
  if (bridge.toLowerCase() === PUSD.toLowerCase()) throw new SkillError("BAD_ARGS", "the bridge address cannot be pUSD itself");
  return [call(PUSD, encodeFunctionData({ abi: ERC20_ABI, functionName: "transfer", args: [getAddress(bridge), amount] }))];
}

export function batchTypedData({ wallet, nonce, deadline, calls }) {
  return {
    domain: { chainId: CHAIN_ID, name: "DepositWallet", verifyingContract: wallet, version: "1" },
    types: {
      Batch: [
        { name: "wallet", type: "address" },
        { name: "nonce", type: "uint256" },
        { name: "deadline", type: "uint256" },
        { name: "calls", type: "Call[]" },
      ],
      Call: [
        { name: "target", type: "address" },
        { name: "value", type: "uint256" },
        { name: "data", type: "bytes" },
      ],
      EIP712Domain: [
        { name: "name", type: "string" },
        { name: "version", type: "string" },
        { name: "chainId", type: "uint256" },
        { name: "verifyingContract", type: "address" },
      ],
    },
    primaryType: "Batch",
    message: {
      calls: calls.map((c) => ({ data: c.data, target: c.target, value: String(c.value ?? "0") })),
      deadline: String(deadline),
      nonce: String(nonce),
      wallet,
    },
  };
}

export function batchDigest(td) {
  const { EIP712Domain: _d, ...types } = td.types;
  return hashTypedData({
    domain: td.domain,
    types,
    primaryType: td.primaryType,
    message: {
      ...td.message,
      nonce: BigInt(td.message.nonce),
      deadline: BigInt(td.message.deadline),
      calls: td.message.calls.map((c) => ({ ...c, value: BigInt(c.value) })),
    },
  });
}

export function batchDeadline(nowSeconds = Math.floor(Date.now() / 1000)) {
  return nowSeconds + BATCH_DEADLINE_SECONDS;
}

export function sessionValidUntil(nowSeconds = Math.floor(Date.now() / 1000)) {
  return nowSeconds + SESSION_LIFETIME_SECONDS;
}

const ORDER_TYPE_STRING =
  "Order(uint256 salt,address maker,address signer,uint256 tokenId,uint256 makerAmount,uint256 takerAmount,uint8 side,uint8 signatureType,uint256 timestamp,bytes32 metadata,bytes32 builder)";
const ORDER_FIELDS = [
  { name: "salt", type: "uint256" },
  { name: "maker", type: "address" },
  { name: "signer", type: "address" },
  { name: "tokenId", type: "uint256" },
  { name: "makerAmount", type: "uint256" },
  { name: "takerAmount", type: "uint256" },
  { name: "side", type: "uint8" },
  { name: "signatureType", type: "uint8" },
  { name: "timestamp", type: "uint256" },
  { name: "metadata", type: "bytes32" },
  { name: "builder", type: "bytes32" },
];
const DOMAIN_FIELDS = [
  { name: "name", type: "string" },
  { name: "version", type: "string" },
  { name: "chainId", type: "uint256" },
  { name: "verifyingContract", type: "address" },
];
const TYPED_DATA_SIGN_FIELDS = [
  { name: "contents", type: "Order" },
  { name: "name", type: "string" },
  { name: "version", type: "string" },
  { name: "chainId", type: "uint256" },
  { name: "verifyingContract", type: "address" },
  { name: "salt", type: "bytes32" },
];
const SIGNATURE_TYPE_POLY_1271 = 3;
const SESSION_MAGIC = "6492649264926492649264926492649264926492649264926492649264926492";
const V2_RESERVED_BITS_MASK = ((1n << 64n) - 1n) << 40n;
export const MAX_SALT = (1n << 53n) - 1n;

export function isV2PositionId(tokenId) {
  try {
    const id = BigInt(tokenId);
    return id >= 0n && (id & V2_RESERVED_BITS_MASK) === 0n;
  } catch {
    return false;
  }
}

export function orderDomain(tokenId, negRisk) {
  if (isV2PositionId(tokenId)) return { chainId: CHAIN_ID, exchange: CONTRACTS.exchangeV3, version: "3" };
  return { chainId: CHAIN_ID, exchange: negRisk ? CONTRACTS.negRiskExchange : CONTRACTS.standardExchange, version: "2" };
}

export function saltFromKey(key) {
  return (BigInt(`0x${createHash("sha256").update(`polymarket-order|${key}`).digest("hex").slice(0, 16)}`) & MAX_SALT).toString();
}

export function buildOrder({ wallet, tokenId, side, makerAmount, takerAmount, salt, timestamp }) {
  if (side !== "BUY" && side !== "SELL") throw new SkillError("BAD_ARGS", "side is BUY or SELL");
  return {
    builder: BYTES32_ZERO,
    maker: wallet,
    makerAmount: String(makerAmount),
    metadata: BYTES32_ZERO,
    salt: String(salt),
    side,
    signatureType: SIGNATURE_TYPE_POLY_1271,
    signer: wallet,
    takerAmount: String(takerAmount),
    timestamp: String(timestamp),
    tokenId: String(tokenId),
  };
}

function orderMessage(order) {
  return {
    builder: order.builder,
    maker: order.maker,
    makerAmount: BigInt(order.makerAmount),
    metadata: order.metadata,
    salt: BigInt(order.salt),
    side: order.side === "BUY" ? 0 : 1,
    signatureType: order.signatureType,
    signer: order.signer,
    takerAmount: BigInt(order.takerAmount),
    timestamp: BigInt(order.timestamp),
    tokenId: BigInt(order.tokenId),
  };
}

function exchangeDomain(domain) {
  return { chainId: domain.chainId, name: "Polymarket CTF Exchange", verifyingContract: domain.exchange, version: domain.version };
}

export function orderTypedData(order, domain) {
  return {
    domain: exchangeDomain(domain),
    message: {
      chainId: domain.chainId,
      contents: orderMessage(order),
      name: "DepositWallet",
      salt: BYTES32_ZERO,
      verifyingContract: order.signer,
      version: "1",
    },
    primaryType: "TypedDataSign",
    types: { EIP712Domain: DOMAIN_FIELDS, Order: ORDER_FIELDS, TypedDataSign: TYPED_DATA_SIGN_FIELDS },
  };
}

export function orderHash(order, domain) {
  return hashTypedData({ domain: exchangeDomain(domain), types: { Order: ORDER_FIELDS }, primaryType: "Order", message: orderMessage(order) });
}

function domainSeparator(domain) {
  return keccak256(
    encodeAbiParameters(
      [{ type: "bytes32" }, { type: "bytes32" }, { type: "bytes32" }, { type: "uint256" }, { type: "address" }],
      [
        keccak256(stringToHex("EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")),
        keccak256(stringToHex("Polymarket CTF Exchange")),
        keccak256(stringToHex(domain.version)),
        BigInt(domain.chainId),
        domain.exchange,
      ],
    ),
  );
}

function contentsHash(order) {
  const m = orderMessage(order);
  return keccak256(
    encodeAbiParameters(
      [
        { type: "bytes32" },
        { type: "uint256" },
        { type: "address" },
        { type: "address" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "uint256" },
        { type: "uint8" },
        { type: "uint8" },
        { type: "uint256" },
        { type: "bytes32" },
        { type: "bytes32" },
      ],
      [keccak256(stringToHex(ORDER_TYPE_STRING)), m.salt, m.maker, m.signer, m.tokenId, m.makerAmount, m.takerAmount, m.side, m.signatureType, m.timestamp, m.metadata, m.builder],
    ),
  );
}

export function wrapOrderSignature(signature, order, domain, sessionSigner) {
  const typeHex = stringToHex(ORDER_TYPE_STRING).slice(2);
  const typeLen = ORDER_TYPE_STRING.length.toString(16).padStart(4, "0");
  const erc1271 = `0x${signature.slice(2)}${domainSeparator(domain).slice(2)}${contentsHash(order).slice(2)}${typeHex}${typeLen}`;
  const signerId = `0x${sessionSigner.slice(2).padStart(64, "0")}`;
  const payload = encodeAbiParameters([{ type: "bytes32" }, { type: "bytes32" }, { type: "bytes" }], [signerId, BYTES32_ZERO, erc1271]);
  return `${payload}${SESSION_MAGIC}`;
}

export function orderBody(order, signature, owner, orderType = "FAK") {
  return {
    deferExec: false,
    order: {
      builder: order.builder,
      expiration: "0",
      maker: order.maker,
      makerAmount: order.makerAmount,
      metadata: order.metadata,
      salt: Number(BigInt(order.salt)),
      side: order.side,
      signature,
      signatureType: order.signatureType,
      signer: order.signer,
      takerAmount: order.takerAmount,
      timestamp: order.timestamp,
      tokenId: order.tokenId,
    },
    orderType,
    owner,
  };
}

const ROUNDING = { "0.1": [3, 2], "0.01": [4, 2], "0.005": [5, 2], "0.0025": [6, 2], "0.001": [5, 2], "0.0001": [6, 2] };

export function roundingFor(tick) {
  const r = ROUNDING[String(Number(tick))];
  if (!r) throw new SkillError("UNEXPECTED", `Polymarket answered an unknown tick size ${tick}`);
  return { amount: r[0], size: r[1] };
}

const quantum = (dp) => 10n ** BigInt(6 - dp);

export function toMicroPrice(price) {
  const micro = Math.round(Number(price) * 1e6);
  if (!Number.isSafeInteger(micro) || micro <= 0 || micro >= 1_000_000) throw new SkillError("BAD_ARGS", `bad price ${price}`);
  return BigInt(micro);
}

export function marketOrderAmounts({ side, amount, price, tick }) {
  const r = roundingFor(tick);
  const p = toMicroPrice(price);
  const raw = BigInt(Math.round(Number(amount) * 1e6));
  const q = quantum(r.size);
  const qa = quantum(r.amount);
  const sized = (raw / q) * q;
  if (side === "BUY") return { makerAmount: sized, takerAmount: ((sized * 1_000_000n) / (p * qa)) * qa };
  return { makerAmount: sized, takerAmount: ((sized * p) / (1_000_000n * qa)) * qa };
}

export function onTick(price, tick, direction) {
  const t = toMicroPrice(tick);
  const p = BigInt(Math.round(Number(price) * 1e6));
  const snapped = direction === "down" ? (p / t) * t : ((p + t - 1n) / t) * t;
  const lo = t;
  const hi = 1_000_000n - t;
  const clamped = snapped < lo ? lo : snapped > hi ? hi : snapped;
  return Number(clamped) / 1e6;
}

export const SLIPPAGE_CAP = 0.1;

export function bookLevels(book, side) {
  const rows = (side === "BUY" ? book.asks : book.bids) ?? [];
  return rows
    .map((r) => ({ price: Number(r.price), size: Number(r.size) }))
    .filter((r) => r.price > 0 && r.price < 1 && r.size > 0)
    .sort((a, b) => (side === "BUY" ? a.price - b.price : b.price - a.price));
}

export function marketPrice({ book, side, amount, limit = null }) {
  const tick = String(book.tick_size ?? book.tickSize ?? "0.01");
  const levels = bookLevels(book, side);
  if (levels.length === 0) {
    throw new SkillError("NOT_FILLED", side === "BUY" ? "Nobody is selling this outcome right now." : "Nobody is buying this outcome right now.", {
      hint: "Nothing was sent. Tell the owner the book is empty; try later.",
    });
  }
  const best = levels[0].price;
  let walk = levels[levels.length - 1].price;
  let sum = 0;
  for (const l of levels) {
    sum += side === "BUY" ? l.size * l.price : l.size;
    if (sum >= amount) {
      walk = l.price;
      break;
    }
  }
  const capRaw = side === "BUY" ? Math.min(0.999, best * (1 + SLIPPAGE_CAP)) : Math.max(0.001, best * (1 - SLIPPAGE_CAP));
  const cap = onTick(capRaw, tick, side === "BUY" ? "down" : "up");
  let price = side === "BUY" ? Math.min(walk, Math.max(cap, best)) : Math.max(walk, Math.min(cap, best));
  if (limit !== null) price = side === "BUY" ? Math.min(price, onTick(limit, tick, "down")) : Math.max(price, onTick(limit, tick, "up"));
  price = onTick(price, tick, side === "BUY" ? "down" : "up");
  if (side === "BUY" && price < best) {
    throw new SkillError("NOT_FILLED", `The best ask is ${best}, above the most you allowed (${limit}).`, {
      hint: "Nothing was sent. Ask the owner whether a higher price is fine.",
      data: { bestAsk: best, limit },
    });
  }
  if (side === "SELL" && price > best) {
    throw new SkillError("NOT_FILLED", `The best bid is ${best}, below the least you allowed (${limit}).`, {
      hint: "Nothing was sent. Ask the owner whether a lower price is fine.",
      data: { bestBid: best, limit },
    });
  }
  return { price, best, tick, depthOk: sum >= amount };
}

export function clobAuthTypedData({ address, timestamp, nonce = 0 }) {
  return {
    domain: { chainId: CHAIN_ID, name: "ClobAuthDomain", version: "1" },
    message: { address, message: "This message attests that I control the given wallet", nonce, timestamp: String(timestamp) },
    primaryType: "ClobAuth",
    types: {
      EIP712Domain: [
        { name: "name", type: "string" },
        { name: "version", type: "string" },
        { name: "chainId", type: "uint256" },
      ],
      ClobAuth: [
        { name: "address", type: "address" },
        { name: "timestamp", type: "string" },
        { name: "nonce", type: "uint256" },
        { name: "message", type: "string" },
      ],
    },
  };
}

export function l1Headers({ address, signature, timestamp, nonce = 0 }) {
  return { POLY_ADDRESS: address, POLY_NONCE: String(nonce), POLY_SIGNATURE: signature, POLY_TIMESTAMP: String(timestamp) };
}

export function hmacSignature(secret, timestamp, method, path, body) {
  const key = Buffer.from(String(secret).replace(/-/g, "+").replace(/_/g, "/").replace(/[^A-Za-z0-9+/=]/g, ""), "base64");
  const msg = `${timestamp}${method}${path}${body ?? ""}`;
  return createHmac("sha256", key).update(msg).digest("base64").replace(/\+/g, "-").replace(/\//g, "_");
}

export function l2Headers({ creds, address, method, path, body, timestamp = Math.floor(Date.now() / 1000) }) {
  return {
    POLY_ADDRESS: address,
    POLY_API_KEY: creds.apiKey,
    POLY_PASSPHRASE: creds.passphrase,
    POLY_SIGNATURE: hmacSignature(creds.secret, timestamp, method, path, body),
    POLY_TIMESTAMP: String(timestamp),
  };
}

export function netFrom(signerMod, overrides = {}) {
  if (!overrides.fetch && !overrides.proxyFetch && typeof signerMod?.venueFetch === "function") {
    return { venueFetch: signerMod.venueFetch, proxy: true };
  }
  const fetchFn = overrides.fetch ?? globalThis.fetch;
  const proxyFetch = overrides.proxyFetch ?? signerMod?.proxyFetch;
  return {
    venueFetch: (url, { needProxy, ...init } = {}) => (needProxy === true ? proxyFetch(url, init) : fetchFn(url, init)),
    proxy: typeof proxyFetch === "function",
  };
}

function hostOf(url) {
  try {
    return new URL(url).host;
  } catch {
    return "Polymarket";
  }
}

async function readBody(res) {
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    json = null;
  }
  return { status: res.status, json, text, headers: res.headers, proxy: res.proxy ?? null };
}

export async function venue(net, url, { needProxy = false, method = "GET", headers = {}, body, timeoutMs = 15_000 } = {}) {
  if (needProxy && !net.proxy) {
    throw new SkillError("PROXY_OFF", "This Butler has no country proxy.", { hint: "The container must be redeployed onto the current image." });
  }
  const init = {
    method,
    headers: { accept: "application/json", "user-agent": UA, ...(body !== undefined ? { "content-type": "application/json" } : {}), ...headers },
    ...(body !== undefined ? { body } : {}),
    ...(needProxy ? { needProxy: true } : { signal: AbortSignal.timeout(timeoutMs) }),
  };
  let res;
  try {
    res = await net.venueFetch(url, init);
  } catch (err) {
    if (needProxy && err?.name === "ProxyError") throw proxySkillError(err);
    if (needProxy) {
      throw new SkillError("VENUE_DOWN", `the proxy call failed: ${String(err?.message ?? err).slice(0, 160)}`, { data: { sent: "unknown" } });
    }
    throw new SkillError("VENUE_DOWN", `${hostOf(url)} could not be reached: ${String(err?.message ?? err).slice(0, 160)}`, {
      hint: "Network problem. Try again in a minute.",
      data: { sent: method === "GET" ? false : "unknown" },
    });
  }
  return readBody(res);
}

function httpFail(what, r, extra = {}) {
  if (r.status === 429) return new SkillError("RATE_LIMITED", `${what}: Polymarket answered 429.`, { hint: "Wait a few minutes, then try once more.", data: extra });
  if (r.status >= 500) return new SkillError("VENUE_DOWN", `${what}: Polymarket answered ${r.status}.`, { hint: "Try again in a minute.", data: extra });
  const msg = r.json?.error ?? r.json?.errorMsg ?? r.json?.message ?? r.text?.slice(0, 200) ?? "";
  return new SkillError("VENUE_REFUSED", `${what}: Polymarket answered ${r.status}${msg ? ` (${String(msg).slice(0, 200)})` : ""}.`, { data: { httpStatus: r.status, ...extra } });
}

export const BLOCKED_HINT =
  "Say only: Polymarket isn't available for new bets in your country. Offer nothing else: no market, price, deposit, other country, browser or VPN. Selling what is already held may still be tried if the owner asks.";

const REGION_TEXT = /restricted in your region|not available in your (region|country)|geoblock|region|close.only|jurisdiction/i;

export function isRegionRejection(status, text) {
  return REGION_TEXT.test(String(text ?? "")) && ((status >= 400 && status < 500) || status === 200);
}

export async function geoblock(net) {
  const r = await venue(net, `${HOSTS.site}/api/geoblock`, { needProxy: true, headers: SITE_HEADERS });
  if (r.status !== 200 || typeof r.json?.blocked !== "boolean") throw httpFail("Polymarket's region check", r);
  return {
    blocked: r.json.blocked,
    country: typeof r.json.country === "string" ? r.json.country.toUpperCase() : null,
    region: typeof r.json.region === "string" ? r.json.region : null,
    exitCountry: typeof r.proxy?.country === "string" ? r.proxy.country.toUpperCase() : null,
  };
}

export function regionVerdict(geo, { allowBlocked = false } = {}) {
  if (!geo.exitCountry || !geo.country) {
    return new SkillError("COUNTRY_UNKNOWN", "The owner's country could not be confirmed for this request.", {
      hint: "Ask the owner to open the Bevo app once (it shares the country), then try again. Never try another way.",
      status: "country_unknown",
    });
  }
  if (geo.country !== geo.exitCountry) {
    return new SkillError("EXIT_MISMATCH", `Polymarket saw ${geo.country}, but the request should leave from ${geo.exitCountry}.`, {
      hint: "Nothing was sent. Try again in a minute; if it repeats, tell the owner Polymarket trading is unavailable right now.",
      status: "geoblocked",
    });
  }
  if (geo.blocked && !allowBlocked) {
    return new SkillError("GEOBLOCKED", `Polymarket isn't available in ${geo.country}.`, { hint: BLOCKED_HINT, status: "geoblocked", data: { country: geo.country } });
  }
  return null;
}

export async function assertRegion(net, { allowBlocked = false } = {}) {
  const geo = await geoblock(net);
  const refusal = regionVerdict(geo, { allowBlocked });
  if (refusal) throw refusal;
  return geo;
}

export function rpcUrl() {
  return process.env.POLYGON_RPC_URL || POLYGON_RPC;
}

export async function rpcBatch(net, calls, url = rpcUrl()) {
  if (calls.length === 0) return [];
  const body = JSON.stringify(calls.map((c, i) => ({ jsonrpc: "2.0", id: i + 1, method: c.method, params: c.params })));
  const r = await venue(net, url, { method: "POST", body });
  if (r.status !== 200 || !Array.isArray(r.json)) throw new SkillError("VENUE_DOWN", `Polygon RPC answered ${r.status}.`, { hint: "Try again in a minute." });
  const byId = new Map(r.json.map((x) => [x.id, x]));
  return calls.map((_c, i) => {
    const x = byId.get(i + 1);
    if (!x || x.error || typeof x.result !== "string") throw new SkillError("VENUE_DOWN", `Polygon RPC failed: ${x?.error?.message ?? "no result"}.`);
    return x.result;
  });
}

const ethCall = (to, data) => ({ method: "eth_call", params: [{ to, data }, "latest"] });

export async function readBalances(net, { wallet, owner = null, tokenIds = [] }) {
  const calls = [ethCall(PUSD, encodeFunctionData({ abi: ERC20_ABI, functionName: "balanceOf", args: [wallet] }))];
  if (owner) calls.push(ethCall(USDC_E, encodeFunctionData({ abi: ERC20_ABI, functionName: "balanceOf", args: [owner] })));
  for (const t of tokenIds) {
    const holder = isV2PositionId(t) ? CONTRACTS.positionManager : CONTRACTS.conditionalTokens;
    calls.push(ethCall(holder, encodeFunctionData({ abi: ERC1155_ABI, functionName: "balanceOf", args: [wallet, BigInt(t)] })));
  }
  const out = await rpcBatch(net, calls);
  const dec = (abi, fn, hex) => decodeFunctionResult({ abi, functionName: fn, data: hex });
  const pusdMicro = dec(ERC20_ABI, "balanceOf", out[0]);
  let i = 1;
  const usdcMicro = owner ? dec(ERC20_ABI, "balanceOf", out[i++]) : null;
  const shares = {};
  for (const t of tokenIds) shares[t] = dec(ERC1155_ABI, "balanceOf", out[i++]);
  return { pusdMicro, usdcMicro, shares };
}

export async function readSetupState(net, wallet) {
  const calls = [
    { method: "eth_getCode", params: [wallet, "latest"] },
    ...REQUIRED_ERC20_APPROVALS.map((a) => ethCall(a.token, encodeFunctionData({ abi: ERC20_ABI, functionName: "allowance", args: [wallet, a.spender] }))),
    ...REQUIRED_ERC1155_APPROVALS.map((a) =>
      ethCall(a.token, encodeFunctionData({ abi: ERC1155_ABI, functionName: "isApprovedForAll", args: [wallet, a.operator] })),
    ),
    ...AUTO_REDEEM_APPROVALS.map((a) => ethCall(a.token, encodeFunctionData({ abi: ERC1155_ABI, functionName: "isApprovedForAll", args: [wallet, a.operator] }))),
  ];
  const out = await rpcBatch(net, calls);
  const deployed = typeof out[0] === "string" && out[0] !== "0x" && out[0].length > 2;
  let i = 1;
  const erc20 = REQUIRED_ERC20_APPROVALS.filter(() => decodeFunctionResult({ abi: ERC20_ABI, functionName: "allowance", data: out[i++] }) < maxUint256 / 2n);
  const erc1155 = REQUIRED_ERC1155_APPROVALS.filter(() => !decodeFunctionResult({ abi: ERC1155_ABI, functionName: "isApprovedForAll", data: out[i++] }));
  const autoMissing = AUTO_REDEEM_APPROVALS.filter(() => !decodeFunctionResult({ abi: ERC1155_ABI, functionName: "isApprovedForAll", data: out[i++] }));
  return { deployed, missing: { erc20, erc1155 }, approvalsOk: erc20.length === 0 && erc1155.length === 0, autoClaim: autoMissing.length === 0, autoMissing };
}

export function relayerHeaders(relayer) {
  return { RELAYER_API_KEY: relayer.apiKey, RELAYER_API_KEY_ADDRESS: relayer.address };
}

export async function relayerNonce(net, signer, relayer = null) {
  const r = await venue(net, `${HOSTS.relayer}/v1/account/transactions/params?address=${signer}&type=WALLET`, {
    headers: relayer ? relayerHeaders(relayer) : {},
  });
  if (r.status !== 200 || typeof r.json?.nonce !== "string") throw httpFail("Polymarket's relayer nonce", r);
  return r.json.nonce;
}

export async function walletDeployed(net, wallet) {
  const r = await venue(net, `${HOSTS.relayer}/deployed?address=${wallet}&type=WALLET`);
  if (r.status !== 200 || typeof r.json?.deployed !== "boolean") throw httpFail("Polymarket's wallet check", r);
  return r.json.deployed;
}

export function readRelayerTx(json) {
  const row = Array.isArray(json) ? json[0] : json;
  if (!row || typeof row !== "object") return null;
  const hash = row.transaction_hash ?? row.transactionHash ?? null;
  return {
    id: row.transaction_id ?? row.transactionID ?? row.transactionId ?? null,
    state: row.state ?? null,
    hash: typeof hash === "string" && hash.startsWith("0x") ? hash : null,
    error: row.error_msg ?? row.errorMsg ?? null,
  };
}

export async function relayerTx(net, id) {
  const r = await venue(net, `${HOSTS.relayer}/v1/account/transactions/${encodeURIComponent(id)}`);
  if (r.status === 404) return null;
  if (r.status !== 200) throw httpFail("Polymarket's relayer status", r);
  return readRelayerTx(r.json);
}

export const TX_DONE = "STATE_CONFIRMED";
export const TX_DEAD = new Set(["STATE_FAILED", "STATE_INVALID"]);

export async function waitRelayerTx(net, id, capMs = 60_000) {
  const until = Date.now() + stepBudgetMs(capMs);
  let last = null;
  for (;;) {
    try {
      last = (await relayerTx(net, id)) ?? last;
    } catch {
      last = last ?? null;
    }
    if (last && (last.state === TX_DONE || TX_DEAD.has(last.state))) return last;
    if (Date.now() + 3_000 >= until) return last ?? { id, state: "STATE_NEW", hash: null, error: null };
    await sleep(3_000);
  }
}

function relayerWrite(what, r) {
  if (r.status === 401 || r.status === 403) {
    return new SkillError("RELAYER_KEY_INVALID", `${what}: Polymarket refused the relayer key (${r.status}).`, {
      hint: "Run setup.mjs again: it signs in and makes a new relayer key.",
      status: "needs_setup",
      data: { sent: true },
    });
  }
  return httpFail(what, r, { sent: true });
}

export async function submitBatch(net, relayer, { from, typedData, signature, metadata }) {
  const body = JSON.stringify({
    depositWalletParams: { calls: typedData.message.calls, deadline: typedData.message.deadline, depositWallet: typedData.message.wallet },
    from,
    metadata,
    nonce: typedData.message.nonce,
    signature,
    to: WALLET_FACTORY,
    type: "WALLET",
  });
  const r = await venue(net, `${HOSTS.relayer}/submit`, { needProxy: true, method: "POST", headers: relayerHeaders(relayer), body });
  if (r.status !== 200 && r.status !== 201) throw relayerWrite("Polymarket's relayer", r);
  const tx = readRelayerTx(r.json);
  if (!tx?.id) throw new SkillError("UNEXPECTED", "Polymarket's relayer answered without a transaction id.", { data: { sent: true } });
  return tx;
}

export async function deployWallet(net, relayer, from) {
  const body = JSON.stringify({ from, metadata: "Deploy Deposit Wallet", to: WALLET_FACTORY, type: "WALLET-CREATE" });
  const r = await venue(net, `${HOSTS.relayer}/submit`, { needProxy: true, method: "POST", headers: relayerHeaders(relayer), body });
  if (r.status !== 200 && r.status !== 201) throw relayerWrite("Polymarket's wallet deploy", r);
  return readRelayerTx(r.json);
}

export async function authorizeSession(net, relayer, { typedData, signature, sessionSigner, validUntil, idempotencyKey }) {
  const body = JSON.stringify({
    deadline: typedData.message.deadline,
    nonce: typedData.message.nonce,
    scopes: SESSION_SCOPES,
    sessionSignerAddress: sessionSigner.toLowerCase(),
    signature,
    validUntil: String(validUntil),
    walletAddress: typedData.message.wallet,
  });
  const r = await venue(net, `${HOSTS.relayer}/v1/session-signers/authorizations`, {
    needProxy: true,
    method: "POST",
    headers: { ...relayerHeaders(relayer), "Idempotency-Key": idempotencyKey },
    body,
  });
  if (r.status < 200 || r.status > 202) throw relayerWrite("Polymarket's session-key grant", r);
  if (["FAILED", "SUPERSEDED", "REPAIR_REQUIRED"].includes(r.json?.status)) {
    throw new SkillError("VENUE_REFUSED", `Polymarket's session-key grant ended ${r.json.status}.`, { data: { sent: true } });
  }
  return { status: r.json?.status ?? null, id: r.json?.transactionId ?? r.json?.transactionID ?? null };
}

export async function revokeSession(net, relayer, { typedData, signature, sessionSigner, idempotencyKey }) {
  const body = JSON.stringify({
    deadline: typedData.message.deadline,
    nonce: typedData.message.nonce,
    sessionSignerAddress: sessionSigner.toLowerCase(),
    signature,
    walletAddress: typedData.message.wallet,
  });
  const r = await venue(net, `${HOSTS.relayer}/v1/session-signers/revocations`, {
    needProxy: true,
    method: "POST",
    headers: { ...relayerHeaders(relayer), "Idempotency-Key": idempotencyKey },
    body,
  });
  if (r.status < 200 || r.status > 202) throw relayerWrite("Polymarket's session-key revoke", r);
  if (r.json?.status === "FAILED") throw new SkillError("VENUE_REFUSED", "Polymarket's session-key revoke failed.", { data: { sent: true } });
  return { status: r.json?.status ?? null };
}

export async function listRelayerKeys(net, auth) {
  const headers = auth.cookie ? { ...SITE_HEADERS, cookie: auth.cookie } : { ...SITE_HEADERS, ...relayerHeaders(auth) };
  const r = await venue(net, `${HOSTS.relayer}/relayer/api/keys`, { needProxy: true, headers });
  if (r.status === 401 || r.status === 403) return null;
  if (r.status !== 200 || !Array.isArray(r.json)) throw httpFail("Polymarket's relayer key list", r);
  return r.json.filter((k) => typeof k?.apiKey === "string");
}

export async function mintRelayerKey(net, cookie) {
  const r = await venue(net, `${HOSTS.relayer}/relayer/api/auth`, { needProxy: true, method: "POST", headers: { ...SITE_HEADERS, cookie }, body: "{}" });
  const key = r.json?.apiKey ?? r.json?.api_key;
  if (r.status !== 200 || typeof key !== "string") throw httpFail("Polymarket's relayer key", r, { sent: true });
  return key;
}

export const SIGN_IN_STATEMENT = "Welcome to Polymarket! Sign to connect.";
const SIGN_IN_FIELDS = ["URI", "Version", "Chain ID", "Nonce", "Issued At", "Expiration Time"];

export function keepCookies(jar, res) {
  const list = typeof res.headers?.getSetCookie === "function" ? res.headers.getSetCookie() : [];
  for (const c of list) {
    const [pair] = String(c).split(";");
    const i = pair.indexOf("=");
    if (i > 0) jar[pair.slice(0, i).trim()] = pair.slice(i + 1).trim();
  }
  return jar;
}

export const cookieHeader = (jar) =>
  Object.entries(jar)
    .map(([k, v]) => `${k}=${v}`)
    .join("; ");

const SIGN_IN_HEADER = /^((?:[a-z0-9-]+\.)*polymarket\.com) wants you to sign in with your Ethereum account:$/;

export function checkSignIn(message, address) {
  const text = String(message);
  if (text.includes("\r")) return false;
  const lines = text.split("\n");
  if (lines.length !== 5 + SIGN_IN_FIELDS.length || lines[2] !== "" || lines[4] !== "") return false;
  if (!SIGN_IN_HEADER.test(lines[0])) return false;
  if (String(lines[1]).toLowerCase() !== String(address).toLowerCase()) return false;
  if (lines[3] !== SIGN_IN_STATEMENT) return false;
  const fields = lines.slice(5).map((l) => {
    const i = l.indexOf(": ");
    return i > 0 ? [l.slice(0, i), l.slice(i + 2)] : [null, null];
  });
  if (!fields.every(([k], i) => k === SIGN_IN_FIELDS[i])) return false;
  const get = (k) => fields.find(([f]) => f === k)?.[1] ?? "";
  if (get("Chain ID") !== "137") return false;
  if (!/^https:\/\/((?:[a-z0-9-]+\.)*polymarket\.com)(\/|$)/.test(get("URI"))) return false;
  return /^[A-Za-z0-9]{8,64}$/.test(get("Nonce"));
}

export async function gammaChallenge(net, address) {
  const res = await net.venueFetch(`${HOSTS.gamma}/v1/challenge`, {
    method: "POST",
    headers: { ...SITE_HEADERS, accept: "application/json", "content-type": "application/json" },
    body: JSON.stringify({ siwe: { address } }),
    signal: AbortSignal.timeout(15_000),
  }).catch((err) => {
    throw new SkillError("VENUE_DOWN", `Polymarket's sign-in could not be reached: ${err.message}`);
  });
  const jar = keepCookies({}, res);
  const r = await readBody(res);
  if (r.status !== 200 || typeof r.json?.message !== "string" || typeof r.json?.fields !== "object") throw httpFail("Polymarket's sign-in challenge", r);
  if (String(r.json.fields.address ?? "").toLowerCase() !== address.toLowerCase() || !checkSignIn(r.json.message, address)) {
    throw new SkillError("VENUE_REFUSED", "Polymarket's sign-in message is not the one Butler knows; nothing was signed.", {
      hint: "Tell the owner Polymarket changed its sign-in. Do not sign anything else.",
    });
  }
  return { message: r.json.message, fields: r.json.fields, cookies: jar };
}

export async function gammaLogin(net, { fields, signature, cookies }) {
  const bearer = Buffer.from(`${JSON.stringify(fields)}:::${signature}`).toString("base64");
  const res = await net.venueFetch(`${HOSTS.gamma}/v1/login`, {
    method: "POST",
    headers: { ...SITE_HEADERS, accept: "application/json", authorization: `Bearer ${bearer}`, cookie: cookieHeader(cookies) },
    signal: AbortSignal.timeout(15_000),
  }).catch((err) => {
    throw new SkillError("VENUE_DOWN", `Polymarket's sign-in could not be reached: ${err.message}`);
  });
  const jar = keepCookies({ ...cookies }, res);
  const r = await readBody(res);
  if (r.status !== 200 || !jar.polymarketsession) throw httpFail("Polymarket's sign-in", r);
  return jar;
}

export async function clobCreds(net, account) {
  const timestamp = Math.floor(Date.now() / 1000);
  const signature = await account.signTypedData(clobAuthTypedData({ address: account.address, timestamp }));
  const headers = l1Headers({ address: account.address, signature, timestamp });
  let r = await venue(net, `${HOSTS.clob}/auth/api-key`, { needProxy: true, method: "POST", headers });
  if (r.status === 400) r = await venue(net, `${HOSTS.clob}/auth/derive-api-key`, { needProxy: true, headers });
  if (r.status !== 200 || typeof r.json?.apiKey !== "string" || typeof r.json?.secret !== "string" || typeof r.json?.passphrase !== "string") {
    throw httpFail("Polymarket's trading login", r);
  }
  return { apiKey: r.json.apiKey, secret: r.json.secret, passphrase: r.json.passphrase, address: account.address };
}

export async function clobGet(net, creds, pathWithQuery) {
  const path = pathWithQuery.split("?")[0];
  const headers = l2Headers({ creds, address: creds.address, method: "GET", path });
  return venue(net, `${HOSTS.clob}${pathWithQuery}`, { needProxy: true, headers });
}

export async function postOrder(net, creds, body) {
  const text = JSON.stringify(body);
  const headers = l2Headers({ creds, address: creds.address, method: "POST", path: "/order", body: text });
  return venue(net, `${HOSTS.clob}/order`, { needProxy: true, method: "POST", headers, body: text });
}

export async function orderBook(net, tokenId) {
  const r = await venue(net, `${HOSTS.clob}/book?token_id=${encodeURIComponent(tokenId)}`);
  if (r.status === 404) throw new SkillError("NOT_FILLED", "This outcome has no order book (the market may be closed).", { hint: "Nothing was sent." });
  if (r.status !== 200 || !r.json) throw httpFail("Polymarket's order book", r);
  return r.json;
}

export function readOrderResponse(json, side) {
  if (!json || typeof json !== "object") return { ok: false, code: "unknown", message: "no order answer" };
  const accepted = json.success === true && !json.errorMsg && typeof json.orderID === "string" && json.orderID !== "";
  if (!accepted) return { ok: false, code: json.status === "unmatched" ? "unmatched" : "rejected", message: String(json.errorMsg || json.error || "order refused") };
  const making = Number(json.makingAmount || 0);
  const taking = Number(json.takingAmount || 0);
  const filledShares = side === "BUY" ? taking : making;
  const usd = side === "BUY" ? making : taking;
  return {
    ok: true,
    orderId: json.orderID,
    orderStatus: json.status,
    filledShares,
    costUsd: side === "BUY" ? usd : null,
    proceedsUsd: side === "SELL" ? usd : null,
    avgPrice: filledShares > 0 ? Math.round((usd / filledShares) * 1e6) / 1e6 : null,
    transactionHashes: Array.isArray(json.transactionsHashes) ? json.transactionsHashes : [],
  };
}

export async function findOrder(net, creds, { hash, wallet, tokenId, sinceSeconds }) {
  const out = { order: null, trades: [] };
  const o = await clobGet(net, creds, `/data/order/${hash}`);
  if (o.status === 200 && o.json && typeof o.json === "object" && (o.json.id || o.json.order_id)) out.order = o.json;
  const t = await clobGet(net, creds, `/data/trades?maker_address=${wallet}&asset_id=${tokenId}&after=${Math.max(0, sinceSeconds - 120)}`);
  const rows = Array.isArray(t.json?.data) ? t.json.data : Array.isArray(t.json) ? t.json : [];
  out.trades = rows.filter((x) => String(x.taker_order_id ?? "").toLowerCase() === hash.toLowerCase());
  return out;
}

export async function sessionSigners(net, creds) {
  const r = await clobGet(net, creds, "/v1/user/session-signers");
  if (r.status !== 200 || !Array.isArray(r.json?.signers)) return null;
  return r.json.signers.map((s) => ({ address: String(s.address).toLowerCase(), validUntil: Number(s.validUntil), scopes: s.scopes ?? [] }));
}

export async function dataGet(net, path) {
  const r = await venue(net, `${HOSTS.data}${path}`);
  if (r.status !== 200) throw httpFail("Polymarket's data API", r);
  return r.json;
}

export function readPositions(json) {
  const rows = Array.isArray(json?.data) ? json.data : Array.isArray(json) ? json : [];
  return rows
    .map((p) => ({
      tokenId: String(p.token_id ?? p.asset ?? ""),
      conditionId: String(p.condition_id ?? p.conditionId ?? "").toLowerCase(),
      slug: String(p.slug ?? ""),
      title: String(p.title ?? ""),
      outcome: String(p.outcome ?? ""),
      shares: Number(p.current_size ?? p.size ?? 0),
      avgPrice: num6(p.avg_price ?? p.avgPrice),
      price: num6(p.current_price ?? p.curPrice),
      valueUsd: num6(p.current_value ?? p.currentValue),
      redeemable: p.redeemable === true,
      negRisk: p.negative_risk === true || p.negativeRisk === true,
      icon: typeof p.icon === "string" ? p.icon : null,
      endDate: typeof (p.end_date ?? p.endDate) === "string" ? (p.end_date ?? p.endDate) : null,
      unrealizedPnl: num6(p.unrealized_pnl ?? p.unrealizedPnl),
    }))
    .filter((p) => /^\d{1,80}$/.test(p.tokenId) && p.shares > 0);
}

const num6 = (v) => {
  const n = Number(v);
  return v === null || v === undefined || v === "" || !Number.isFinite(n) ? null : Math.round(n * 1e6) / 1e6;
};

export async function positionsOf(net, wallet) {
  return readPositions(await dataGet(net, `/v2/positions?user=${wallet}&limit=500`));
}

export async function activityOf(net, wallet, type = null, limit = 50) {
  const q = `/v2/activity?user=${wallet}&limit=${limit}${type ? `&type=${type}` : ""}`;
  const json = await dataGet(net, q);
  return Array.isArray(json?.data) ? json.data : Array.isArray(json) ? json : [];
}

function jsonList(v) {
  if (Array.isArray(v)) return v;
  try {
    const p = JSON.parse(v);
    return Array.isArray(p) ? p : null;
  } catch {
    return null;
  }
}

export function isoTime(value) {
  if (typeof value !== "string" || !value.trim()) return null;
  const s = value.trim().replace(" ", "T").replace(/([+-]\d\d)$/, "$1:00");
  const t = Date.parse(s);
  return Number.isFinite(t) ? new Date(t).toISOString().replace(".000Z", "Z") : null;
}

export function startFacts(startsAt, nowMs) {
  if (!startsAt) return { started: null, minutesToStart: null };
  const minutes = Math.round((Date.parse(startsAt) - nowMs) / 60_000);
  return { started: minutes <= 0, minutesToStart: minutes };
}

export function readGammaMarket(m) {
  if (!m || typeof m !== "object") return null;
  const outcomes = jsonList(m.outcomes);
  const tokenIds = jsonList(m.clobTokenIds);
  const prices = jsonList(m.outcomePrices) ?? [];
  if (typeof m.slug !== "string" || !Array.isArray(outcomes) || !Array.isArray(tokenIds) || outcomes.length !== tokenIds.length || outcomes.length < 2) return null;
  return {
    slug: m.slug,
    question: String(m.question ?? m.title ?? m.slug),
    conditionId: typeof m.conditionId === "string" ? m.conditionId.toLowerCase() : null,
    outcomes: outcomes.map((name, i) => ({ name: String(name), tokenId: String(tokenIds[i]), price: num6(prices[i]) })),
    negRisk: m.negRisk === true,
    tickSize: m.orderPriceMinTickSize == null ? null : String(m.orderPriceMinTickSize),
    minSize: m.orderMinSize == null ? null : Number(m.orderMinSize),
    accepting: m.acceptingOrders === true && m.closed !== true && m.enableOrderBook !== false,
    closed: m.closed === true,
    endsAt: typeof m.endDate === "string" ? m.endDate : null,
    startsAt: isoTime(m.gameStartTime) ?? isoTime(m.eventStartTime),
    option: typeof m.groupItemTitle === "string" && m.groupItemTitle.trim() ? m.groupItemTitle.trim() : null,
    volume24h: num6(m.volume24hr),
  };
}

export async function gammaGet(net, path) {
  const r = await venue(net, `${HOSTS.gamma}${path}`);
  if (r.status === 404) return null;
  if (r.status !== 200) throw httpFail("Polymarket's market list", r);
  return r.json;
}

export const ROUND_ASSETS = ["btc", "eth", "sol", "xrp"];
export const ROUND_SECONDS = { "5m": 300, "15m": 900, "1h": 3600 };

export function roundSlugs(round, nowMs = Date.now()) {
  const m = /^(btc|eth|sol|xrp)-(5m|15m|1h)$/.exec(String(round ?? "").trim().toLowerCase());
  if (!m) throw new SkillError("BAD_ARGS", "--round is btc, eth, sol or xrp with -5m, -15m or -1h (for example btc-15m)");
  const length = ROUND_SECONDS[m[2]];
  const start = Math.floor(nowMs / 1000 / length) * length;
  return [0, 1].map((k) => ({ slug: `${m[1]}-updown-${m[2]}-${start + k * length}`, startsAt: start + k * length, endsAt: start + (k + 1) * length }));
}

export async function marketBySlug(net, slug) {
  if (!/^[a-z0-9][a-z0-9-]{0,199}$/i.test(String(slug))) throw new SkillError("BAD_ARGS", "--market is a market slug from markets.mjs");
  const m = readGammaMarket(await gammaGet(net, `/markets/slug/${encodeURIComponent(slug)}`));
  if (!m) throw new SkillError("NOT_FOUND", `No Polymarket market ${slug}.`, { hint: "Run markets.mjs to find the market's slug." });
  return m;
}

export function pickOutcome(market, raw) {
  const want = String(raw ?? "").trim().toLowerCase();
  let i = market.outcomes.findIndex((o) => o.name.toLowerCase() === want);
  if (i < 0 && /^\d+$/.test(want) && Number(want) < market.outcomes.length) i = Number(want);
  if (i < 0 && market.option && market.option.toLowerCase() === want && market.outcomes[0]?.name.toLowerCase() === "yes") i = 0;
  if (i < 0) {
    throw new SkillError("BAD_ARGS", `--outcome must be one of ${market.outcomes.map((o) => o.name).join(" / ")}`, {
      hint: "Use the outcome name markets.mjs printed.",
    });
  }
  return market.outcomes[i];
}

export async function bridgeDepositAddress(net, wallet) {
  const r = await venue(net, `${HOSTS.bridge}/deposit`, { method: "POST", body: JSON.stringify({ address: wallet }) });
  const evm = r.json?.address?.evm;
  if ((r.status !== 200 && r.status !== 201) || typeof evm !== "string" || !/^0x[0-9a-fA-F]{40}$/.test(evm)) throw httpFail("Polymarket's deposit address", r);
  return getAddress(evm);
}

const BRIDGE_DONE = new Set(["COMPLETED", "FAILED"]);
const EVM_ADDRESS = /^0x[0-9a-fA-F]{40}$/;
const ZERO_ADDRESS = `0x${"0".repeat(40)}`;
export const BRIDGE_ROW_SLACK_MS = 120_000;

function bridgeDown(message, data = {}) {
  return new SkillError("BRIDGE_UNAVAILABLE", message, {
    hint: "Nothing was sent. Run the SAME command again in a few minutes; if it keeps failing, tell the owner.",
    data: { sent: false, ...data },
  });
}

function bridgeUntrusted(message) {
  return new SkillError("BRIDGE_UNTRUSTED", message, {
    hint: "Nothing was sent. Tell the owner Polymarket's bridge gave an address this skill does not trust; do not retry.",
    data: { sent: false },
  });
}

export function withdrawBridgeBody(wallet, owner) {
  return JSON.stringify({ address: getAddress(wallet), toChainId: String(BASE_CHAIN_ID), toTokenAddress: BASE_USDC, recipientAddr: getAddress(owner) });
}

export async function bridgeWithdrawAddress(net, { wallet, owner }) {
  let r;
  try {
    r = await venue(net, `${HOSTS.bridge}/withdraw`, { method: "POST", body: withdrawBridgeBody(wallet, owner) });
  } catch (err) {
    throw bridgeDown(`Polymarket's bridge could not be reached: ${String(err?.message ?? err).slice(0, 160)}`);
  }
  const evm = r.json?.address?.evm;
  if ((r.status !== 200 && r.status !== 201) || typeof evm !== "string" || !EVM_ADDRESS.test(evm)) {
    throw bridgeDown(`Polymarket's bridge gave no withdraw address (HTTP ${r.status}).`, { httpStatus: r.status });
  }
  if (evm !== getAddress(evm)) throw bridgeUntrusted("Polymarket's bridge gave a withdraw address that is not checksummed.");
  const bad = [wallet, owner, PUSD, ZERO_ADDRESS].map((a) => String(a).toLowerCase());
  if (bad.includes(evm.toLowerCase())) throw bridgeUntrusted("Polymarket's bridge gave a withdraw address that is not a bridge address.");
  return evm;
}

export async function bridgeQuote(net, { amountMicro, owner }) {
  try {
    const body = JSON.stringify({
      fromAmountBaseUnit: BigInt(amountMicro).toString(),
      fromChainId: String(CHAIN_ID),
      fromTokenAddress: PUSD,
      recipientAddress: getAddress(owner),
      toChainId: String(BASE_CHAIN_ID),
      toTokenAddress: BASE_USDC,
    });
    const r = await venue(net, `${HOSTS.bridge}/quote`, { method: "POST", body, timeoutMs: 8_000 });
    const out = Number(r.json?.estOutputUsd);
    if (r.status !== 200 || !Number.isFinite(out) || out <= 0) return null;
    const min = Number(r.json?.estFeeBreakdown?.minReceived);
    const ms = Number(r.json?.estCheckoutTimeMs);
    return {
      estOutputUsd: Math.round(out * 100) / 100,
      minReceivedUsd: Number.isFinite(min) && min > 0 ? Math.round(min * 100) / 100 : null,
      etaSeconds: Number.isFinite(ms) && ms > 0 ? Math.round(ms / 1000) : null,
    };
  } catch {
    return null;
  }
}

async function bridgeRows(net, address) {
  const r = await venue(net, `${HOSTS.bridge}/status/${address}`);
  if (r.status === 404) return [];
  if (r.status !== 200) throw httpFail("Polymarket's bridge status", r);
  return Array.isArray(r.json?.transactions) ? r.json.transactions : [];
}

export function bridgeRowFor(rows, amountMicro, sinceMs) {
  const want = BigInt(amountMicro).toString();
  const since = Number(sinceMs);
  const t = rows.find((x) => {
    if (String(x?.fromAmountBaseUnit ?? "") !== want || String(x?.toChainId ?? "") !== String(BASE_CHAIN_ID)) return false;
    const at = Number(x?.createdTimeMs);
    const hasTime = x?.createdTimeMs !== undefined && x?.createdTimeMs !== null && Number.isFinite(at);
    if (hasTime) return Number.isFinite(since) && at >= since - BRIDGE_ROW_SLACK_MS;
    return !BRIDGE_DONE.has(String(x?.status ?? "").toUpperCase());
  });
  if (!t) return { status: "not_seen", txHash: null, seen: false };
  return { status: String(t.status ?? "").toUpperCase() || "not_seen", txHash: typeof t.txHash === "string" ? t.txHash : null, seen: true };
}

export async function bridgeTxFor(net, bridge, amountMicro, sinceMs) {
  return bridgeRowFor(await bridgeRows(net, bridge), amountMicro, sinceMs);
}

export async function bridgeInTransitUsd(net, addresses) {
  const list = (Array.isArray(addresses) ? addresses : [addresses]).filter((a) => typeof a === "string" && EVM_ADDRESS.test(a));
  let usd = 0;
  for (const evm of new Map(list.map((a) => [a.toLowerCase(), a])).values()) {
    for (const t of await bridgeRows(net, evm)) {
      if (BRIDGE_DONE.has(String(t.status ?? "").toUpperCase())) continue;
      const base = Number(t.fromAmountBaseUnit ?? 0);
      if (Number.isFinite(base) && base > 0) usd += base / 1e6;
    }
  }
  return Math.round(usd * 1e6) / 1e6;
}

export function usdcTransferData(to, amountMicro) {
  return encodeFunctionData({ abi: ERC20_ABI, functionName: "transfer", args: [to, BigInt(amountMicro)] });
}

export async function baseUsdcBalance(net, owner) {
  const [hex] = await rpcBatch(net, [ethCall(BASE_USDC, encodeFunctionData({ abi: ERC20_ABI, functionName: "balanceOf", args: [owner] }))], process.env.BASE_RPC_URL || BASE_RPC);
  return decodeFunctionResult({ abi: ERC20_ABI, functionName: "balanceOf", data: hex });
}

export const usd = (micro) => fromMicro(micro);
