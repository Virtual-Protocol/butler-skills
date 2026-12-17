import { appendFileSync, readFileSync } from "node:fs";
import { privateKeyToAccount } from "viem/accounts";

const state = JSON.parse(readFileSync(process.env.PM_FAKE_STATE, "utf8"));
const log = (entry) => appendFileSync(process.env.PM_FAKE_LOG, `${JSON.stringify(entry)}\n`);

if (state.fastClock) {
  let skew = Number(state.skewMs ?? 0);
  const realNow = Date.now;
  const realSetTimeout = globalThis.setTimeout;
  Date.now = () => realNow() + skew;
  globalThis.setTimeout = (fn, ms, ...rest) => {
    skew += Number(ms) || 0;
    return realSetTimeout(fn, 0, ...rest);
  };
}

export const AGENT_KEY_STORE = "vault";
export const SESSION_WALLET_DEFAULT = true;

const reply = (r) => new Response(JSON.stringify(r.json ?? null), { status: r.status ?? 200, headers: { "content-type": "application/json" } });

let baseReads = 0;
function nextBaseWord() {
  const seq = state.baseWords;
  if (!Array.isArray(seq) || seq.length === 0) return state.baseWord ?? 0;
  return seq[Math.min(baseReads++, seq.length - 1)];
}

function route(kind, url, init) {
  const u = new URL(url);
  log({ kind, method: init?.method ?? "GET", host: u.host, path: u.pathname });
  if (u.host.includes("rpc") || u.host === "mainnet.base.org") {
    const batch = JSON.parse(init.body);
    const word = u.host === "mainnet.base.org" ? nextBaseWord() : (state.rpcWord ?? 0);
    return new Response(
      JSON.stringify(
        batch.map((c, idx) => {
          if (c.method === "eth_getCode") return { jsonrpc: "2.0", id: c.id, result: "0x6001" };
          const data = String(c.params?.[0]?.data ?? "");
          const approved = state.approvalsDone && !(state.autoMissing && idx >= 18) && (data.startsWith("0xdd62ed3e") || data.startsWith("0xe985e9c5"));
          const w = approved ? (data.startsWith("0xdd62ed3e") ? (1n << 256n) - 1n : 1n) : BigInt(word);
          return { jsonrpc: "2.0", id: c.id, result: `0x${w.toString(16).padStart(64, "0")}` };
        }),
      ),
      { headers: { "content-type": "application/json" } },
    );
  }
  const hit = (state.routes ?? []).find((r) => r.kind === kind && u.pathname.startsWith(r.path));
  return reply(hit ?? { status: 404, json: { error: "no route" } });
}

globalThis.fetch = async (url, init) => route("direct", String(url), init);

export async function proxyFetch(url, init = {}) {
  const u = new URL(url);
  const hit = (state.routes ?? []).find((r) => r.kind === "proxy" && r.proxyError && u.pathname.startsWith(r.path));
  if (hit) {
    log({ kind: "proxy", method: init?.method ?? "GET", host: u.host, path: u.pathname });
    throw Object.assign(new Error("blocked"), { name: "ProxyError", code: hit.proxyError.code, details: hit.proxyError.details, sent: false, httpStatus: 502 });
  }
  const res = route("proxy", url, init);
  res.proxy = { attempts: 1, bytes: 1, country: state.exitCountry ?? "MY", usage: null };
  return res;
}

export async function venueFetch(url, { needProxy, ...init } = {}) {
  return needProxy === true ? proxyFetch(url, init) : globalThis.fetch(url, init);
}

export class ProxyError extends Error {}
export class VaultError extends Error {}

export function venueCredentialName(label, wallet) {
  return `${label}.${String(wallet).toLowerCase()}`;
}

export async function getSecret(name) {
  const value = state.vault?.[name];
  return value ? { status: "ok", value: JSON.stringify(value), etag: "e1" } : { status: "not_found" };
}

export async function updateSecret() {
  log({ kind: "vault-write" });
  return { status: "saved" };
}

export async function mainSigner() {
  const signTypedData = async (td) => {
    log({ kind: "sign", mode: state.signMode ?? "none" });
    if (state.signMode === "card") throw Object.assign(new Error("card"), { name: "PendingOwnerAction", resumable: true, approvalId: "ap-1", key: "k" });
    if (state.signMode === "refuse") throw Object.assign(new Error("bridge down"), { code: state.refuseCode });
    if (state.signMode !== "sign") return "0x";
    const { EIP712Domain: _d, ...types } = td.types;
    const message = { ...td.message, nonce: BigInt(td.message.nonce), deadline: BigInt(td.message.deadline), calls: td.message.calls.map((c) => ({ ...c, value: BigInt(c.value) })) };
    return privateKeyToAccount(state.ownerKey).signTypedData({ domain: td.domain, types, primaryType: td.primaryType, message });
  };
  return { address: state.owner, walletScope: state.walletScope ?? "main", approval: "card", signTypedData, sendTransaction: async (tx) => (log({ kind: "send", to: tx.to, purpose: tx.purpose ?? null }), { hash: null, status: "manual_signing_required", approvalId: "ap-dep" }) };
}

export async function agentKey({ label }) {
  const item = state.vault?.[venueCredentialName(label, state.owner)];
  if (!item?.agent_key) return null;
  const account = privateKeyToAccount(item.agent_key.secret);
  return {
    address: account.address,
    signerWallet: state.owner,
    walletScope: "main",
    markApproved: async () => null,
    signTypedData: (td) => account.signTypedData({ domain: td.domain, types: Object.fromEntries(Object.entries(td.types).filter(([k]) => k !== "EIP712Domain")), primaryType: td.primaryType, message: td.message }),
  };
}
