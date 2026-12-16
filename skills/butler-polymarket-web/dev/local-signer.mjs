import { createHash } from "node:crypto";
import { chmodSync, existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath, pathToFileURL } from "node:url";

const requireFromRoot = createRequire(new URL("../package.json", import.meta.url));
const load = (spec) => import(pathToFileURL(requireFromRoot.resolve(spec)).href);
const { privateKeyToAccount } = await load("viem/accounts");
const { createWalletClient, decodeFunctionData, getAddress, hashTypedData, http, parseAbi } = await load("viem");
const { base } = await load("viem/chains");
const pm = await import(new URL("../scripts/lib/pm.mjs", import.meta.url).href);

export const isDev = true;
export const AGENT_KEY_STORE = "vault";
export const SESSION_WALLET_DEFAULT = true;

const LEDGER_FILE = process.env.DEV_SIGNER_LEDGER || fileURLToPath(new URL("./.ledger.json", import.meta.url));
const VAULT_FILE = process.env.DEV_SIGNER_VAULT || fileURLToPath(new URL("./.vault.json", import.meta.url));
const DEV_MAX_MICRO = BigInt(Math.round(Number(process.env.DEV_MAX_USD || "10") * 1e6));

function signerError(code, message, hint = null) {
  const err = new Error(message);
  err.name = "SignerError";
  err.code = code;
  err.hint = hint;
  return err;
}

function readJson(path) {
  return existsSync(path) ? JSON.parse(readFileSync(path, "utf8")) : null;
}

function writeJson(path, obj) {
  const tmp = `${path}.tmp`;
  writeFileSync(tmp, JSON.stringify(obj, null, 2) + "\n", { mode: 0o600 });
  chmodSync(tmp, 0o600);
  renameSync(tmp, path);
}

function mainAddress() {
  const raw = process.env.POLYMARKET_MAIN_WALLET;
  if (!raw) throw signerError("main_wallet_unset", "POLYMARKET_MAIN_WALLET is not set.", "See dev/README.md.");
  return getAddress(raw.trim());
}

function mainAccount() {
  const pk = process.env.DEV_MAIN_PRIVATE_KEY;
  if (!pk) throw signerError("main_signer_unavailable", "Set DEV_MAIN_PRIVATE_KEY to sign locally.", "See dev/README.md.");
  const account = privateKeyToAccount(pk.trim().startsWith("0x") ? pk.trim() : `0x${pk.trim()}`);
  if (account.address.toLowerCase() !== mainAddress().toLowerCase()) {
    throw signerError("main_signer_mismatch", "DEV_MAIN_PRIVATE_KEY does not belong to POLYMARKET_MAIN_WALLET.");
  }
  return account;
}

function rootType(types) {
  const names = Object.keys(types).filter((n) => n !== "EIP712Domain");
  const referenced = new Set();
  for (const n of names) for (const f of types[n]) referenced.add(String(f.type).replace(/(\[\d*\])+$/, ""));
  const roots = names.filter((n) => !referenced.has(n));
  if (roots.length !== 1) throw signerError("typed_data_invalid", "typed data needs exactly one root type");
  return roots[0];
}

function strip(types, type, value) {
  const baseType = type.replace(/(\[\d*\])+$/, "");
  if (type !== baseType) return Array.isArray(value) ? value.map((v) => strip(types, type.replace(/\[\d*\]$/, ""), v)) : value;
  const fields = types[baseType];
  if (!Array.isArray(fields) || !value || typeof value !== "object") return value;
  return Object.fromEntries(fields.filter((f) => Object.hasOwn(value, f.name)).map((f) => [f.name, strip(types, f.type, value[f.name])]));
}

function localTypedData(a, b, c) {
  const td = b === undefined && c === undefined ? { ...a } : { domain: a, types: b, message: c };
  const { EIP712Domain: _d, ...types } = td.types ?? {};
  const primaryType = td.primaryType && td.primaryType !== "EIP712Domain" ? td.primaryType : rootType(types);
  return { domain: td.domain, types, primaryType, message: strip(types, primaryType, td.message) };
}

function signable(td) {
  if (td.primaryType !== "Batch") return td;
  return {
    ...td,
    message: {
      ...td.message,
      nonce: BigInt(td.message.nonce),
      deadline: BigInt(td.message.deadline),
      calls: td.message.calls.map((x) => ({ ...x, value: BigInt(x.value) })),
    },
  };
}

const OFFRAMP_ABI = parseAbi(["function unwrap(address _asset, address _to, uint256 _amount)"]);

function assertMainMaySign(td, owner) {
  if (td.primaryType !== "Batch" || td.domain?.name !== "DepositWallet") {
    throw signerError("SIGN_TYPE_REFUSED", `The dev signer signs only DepositWallet Batches, not ${td.primaryType}.`);
  }
  if (String(td.domain.verifyingContract).toLowerCase() !== pm.depositWalletOf(owner).toLowerCase()) {
    throw signerError("SIGN_TYPE_REFUSED", "The Batch is not for this wallet's own Deposit Wallet.");
  }
  for (const x of td.message.calls) {
    if (String(x.target).toLowerCase() === pm.COLLATERAL_OFFRAMP.toLowerCase()) {
      const { args } = decodeFunctionData({ abi: OFFRAMP_ABI, data: x.data });
      if (String(args[1]).toLowerCase() !== owner.toLowerCase()) throw signerError("SIGN_TYPE_REFUSED", "A withdrawal goes only to the signing wallet.");
    }
  }
}

const keyReused = (k) => signerError("IDEMPOTENCY_KEY_REUSED", `Idempotency key ${k} was already used for a different request.`);

export async function keyStatus(key) {
  const ledger = readJson(LEDGER_FILE) ?? {};
  return { state: ledger[key] ? "executed" : "not_found" };
}

export async function resumeSignature(key) {
  const ledger = readJson(LEDGER_FILE) ?? {};
  if (ledger[key]?.signature) return ledger[key].signature;
  throw signerError("no_signature", `no signature recorded under key ${key}`);
}

export async function devSignMessage(message, { idempotencyKey } = {}) {
  const ledger = readJson(LEDGER_FILE) ?? {};
  const digest = createHash("sha256").update(message).digest("hex");
  if (idempotencyKey && ledger[idempotencyKey]) {
    if (ledger[idempotencyKey].digest !== digest) throw keyReused(idempotencyKey);
    return ledger[idempotencyKey].signature;
  }
  const signature = await mainAccount().signMessage({ message });
  if (idempotencyKey) writeJson(LEDGER_FILE, { ...ledger, [idempotencyKey]: { digest, signature, at: new Date().toISOString() } });
  return signature;
}

export function pinnedWallet() {
  return null;
}

export async function mainSigner({ idempotencyKey } = {}) {
  const address = mainAddress();
  let n = 0;
  const nextKey = () => (idempotencyKey ? `${idempotencyKey}:${++n}` : null);
  return {
    address,
    walletScope: "main",
    approval: "auto",
    getAddress: async () => address,
    async signTypedData(a, b, c) {
      const td = localTypedData(a, b, c);
      assertMainMaySign(td, address);
      const key = nextKey();
      const digest = hashTypedData(signable(td));
      const ledger = readJson(LEDGER_FILE) ?? {};
      if (key && ledger[key]) {
        if (ledger[key].digest !== digest) throw keyReused(key);
        return ledger[key].signature;
      }
      const signature = await mainAccount().signTypedData(signable(td));
      if (key) writeJson(LEDGER_FILE, { ...ledger, [key]: { digest, signature, at: new Date().toISOString() } });
      return signature;
    },
    async sendTransaction({ chainId, to, data, value = 0n }) {
      const key = nextKey();
      if (Number(chainId) !== 8453) throw signerError("unsupported_chain", `The dev signer sends only on Base, got ${chainId}.`);
      if (String(to).toLowerCase() !== pm.BASE_USDC.toLowerCase() || BigInt(value) !== 0n) throw signerError("SIGN_TYPE_REFUSED", "The dev signer sends only Base USDC transfers.");
      const amount = BigInt(`0x${String(data).slice(74, 138)}`);
      if (amount > DEV_MAX_MICRO) throw signerError("dev_cap", `Dev cap: refusing a send above $${Number(DEV_MAX_MICRO) / 1e6}.`);
      const ledger = readJson(LEDGER_FILE) ?? {};
      if (key && ledger[key]) {
        if (ledger[key].data !== data) throw keyReused(key);
        return { hash: ledger[key].hash, status: "executed", approvalId: null, idempotencyKey: key };
      }
      const wallet = createWalletClient({ account: mainAccount(), chain: base, transport: http(process.env.BASE_RPC_URL || pm.BASE_RPC) });
      const hash = await wallet.sendTransaction({ to, data, value: 0n });
      if (key) writeJson(LEDGER_FILE, { ...ledger, [key]: { data, hash, at: new Date().toISOString() } });
      return { hash, status: "executed", approvalId: null, idempotencyKey: key };
    },
  };
}

export class VaultError extends Error {
  constructor(code, message) {
    super(message);
    this.name = "VaultError";
    this.code = code;
  }
}

export function venueCredentialName(label, wallet) {
  if (!/^[a-z0-9_-]{1,40}$/.test(String(label))) return null;
  const part = /^0x[0-9a-fA-F]{40}$/.test(String(wallet)) ? String(wallet).toLowerCase() : String(wallet);
  return /^[A-Za-z0-9]{1,64}$/.test(part) ? `${label}.${part}` : null;
}

const etagOf = (item) => createHash("sha256").update(JSON.stringify([item.label, item.kind, item.value])).digest("hex");
const readVault = () => readJson(VAULT_FILE)?.items ?? {};
const writeVault = (items) => writeJson(VAULT_FILE, { items });

export async function getSecret(name) {
  const item = readVault()[name];
  if (!item) return { status: "not_found" };
  return { status: "ok", value: item.value, label: item.label, kind: item.kind, updatedAt: item.updatedAt, etag: etagOf(item) };
}

export async function saveSecret(name, value, { label = "", kind = "venue_credentials", ifMatch } = {}) {
  if (Buffer.byteLength(value) > 4096) throw new VaultError("invalid", "a vault value is at most 4096 bytes");
  const items = readVault();
  const prev = items[name];
  if (ifMatch === null && prev) throw new VaultError("conflict", "the item exists");
  if (typeof ifMatch === "string" && (!prev || etagOf(prev) !== ifMatch)) throw new VaultError("conflict", "the item changed");
  const item = { label, kind, value, updatedAt: new Date().toISOString() };
  writeVault({ ...items, [name]: item });
  return { etag: etagOf(item) };
}

export async function deleteSecret(name) {
  const items = readVault();
  if (!items[name]) throw new VaultError("not_found", "no such item");
  delete items[name];
  writeVault(items);
  return {};
}

export async function updateSecret(name, fn, { label, kind } = {}) {
  const got = await getSecret(name);
  const prev = got.status === "ok" ? got : null;
  const next = await fn(prev?.value ?? null);
  if (next === undefined) return { status: "unchanged" };
  if (next === null) {
    if (prev) await deleteSecret(name);
    return { status: "deleted" };
  }
  return { status: "saved", ...(await saveSecret(name, next, { label: label ?? prev?.label ?? "", kind: kind ?? prev?.kind, ifMatch: prev?.etag ?? null })) };
}

export async function agentKey({ label, accounts, create = true, rotate = false } = {}) {
  if (typeof accounts?.generatePrivateKey !== "function") throw signerError("accounts_required", "agentKey needs viem/accounts");
  const signerWallet = mainAddress();
  const name = venueCredentialName(label, signerWallet);
  const read = async () => {
    const got = await getSecret(name);
    let parsed = {};
    try {
      parsed = got.status === "ok" ? JSON.parse(got.value) : {};
    } catch {
      parsed = {};
    }
    return { got, parsed };
  };
  let { got, parsed } = await read();
  const build = (record) => {
    const account = accounts.privateKeyToAccount(record.secret);
    const key = {
      id: name,
      label,
      address: account.address,
      signerWallet,
      walletScope: "main",
      approval: "auto",
      agentName: record.agentName ?? null,
      createdAt: record.createdAt ?? null,
      approvedAt: record.approvedAt ?? null,
      validUntil: record.validUntil ?? null,
      approved: Boolean(record.approvedAt),
      generated: false,
      pending: null,
      getAddress: async () => account.address,
      signTypedData: (a, b, c) => account.signTypedData(localTypedData(a, b, c)),
      async markApproved({ validUntil } = {}) {
        await updateSecret(name, (prev) => {
          const v = JSON.parse(prev ?? "{}");
          if (v.agent_key?.address !== account.address) return undefined;
          v.agent_key = { ...v.agent_key, approvedAt: new Date().toISOString(), validUntil: validUntil ?? null };
          return JSON.stringify(v);
        });
        return key;
      },
      async forget() {
        await updateSecret(name, (prev) => {
          if (prev === null) return undefined;
          const v = JSON.parse(prev);
          delete v.agent_key;
          return Object.keys(v).length > 0 ? JSON.stringify(v) : null;
        });
      },
    };
    return key;
  };
  if (parsed.agent_key && !rotate) return build(parsed.agent_key);
  if (!create) return null;
  const secret = accounts.generatePrivateKey();
  const record = { secret, address: accounts.privateKeyToAccount(secret).address, agentName: null, createdAt: new Date().toISOString(), approvedAt: null, validUntil: null };
  await saveSecret(name, JSON.stringify({ ...parsed, agent_key: record }), {
    label: `Polymarket · ${signerWallet.slice(0, 6)}…${signerWallet.slice(-4)}`,
    kind: "venue_credentials",
    ifMatch: got.status === "ok" ? got.etag : null,
  });
  return { ...build(record), generated: true };
}

export class ProxyError extends Error {
  constructor(message, { code = null, sent = "unknown", httpStatus = null } = {}) {
    super(message);
    this.name = "ProxyError";
    this.code = code;
    this.sent = sent;
    this.httpStatus = httpStatus;
  }
}

export async function proxyFetch(url, { method = "GET", headers, body } = {}) {
  const country = process.env.DEV_PROXY_COUNTRY;
  if (!country) throw new ProxyError("DEV_PROXY_COUNTRY is not set: the dev proxy is a direct call from this laptop", { code: "proxy_disabled", sent: false });
  if (new URL(url).protocol !== "https:") throw new ProxyError("the proxy takes https only", { code: "proxy_host_not_allowed", sent: false });
  let res;
  try {
    res = await fetch(url, { method, headers, body, signal: AbortSignal.timeout(60_000) });
  } catch (err) {
    throw new ProxyError(`direct call failed: ${err.message}`, { code: "proxy_upstream_failed", sent: method === "GET" ? false : "unknown" });
  }
  res.proxy = { attempts: 1, bytes: null, country: country.toUpperCase(), usage: null };
  return res;
}

export async function venueFetch(url, { needProxy, bodyEncoding, timeoutMs, ...init } = {}) {
  if (needProxy === true) return proxyFetch(url, init);
  if (timeoutMs !== undefined) init.signal = init.signal ? AbortSignal.any([init.signal, AbortSignal.timeout(timeoutMs)]) : AbortSignal.timeout(timeoutMs);
  return fetch(url, init);
}
