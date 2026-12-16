export const OWNER = "0x80e15626c4419eF0c49c273549729e039E4116aF";
export const WALLET = "0x9e7b5b7bf979467f931cdbdbd0b3b29c5591464c";
export const SESSION_KEY = `0x${"11".repeat(32)}`;
export const OWNER_KEY = `0x${"22".repeat(32)}`;
export const TOKEN = "71321045679252212594626385532706912750332728571942532289631379312455583992563";
export const SECRETS = {
  clobSecret: Buffer.from("s".repeat(32)).toString("base64"),
  clobPassphrase: "passphrase-should-never-print",
  relayerKey: "01967c03-b8c8-7000-8f68-relayersecret",
};

export const jsonResponse = (obj, status = 200, headers = {}) =>
  new Response(JSON.stringify(obj), { status, headers: { "content-type": "application/json", ...headers } });

export function fakeNet(route, { country = "MY" } = {}) {
  const calls = [];
  const handle = async (kind, url, init = {}) => {
    const u = new URL(url);
    const body = init.body === undefined || init.body === null ? null : String(init.body);
    const call = { kind, method: init.method ?? "GET", host: u.host, path: u.pathname, search: u.search, headers: { ...(init.headers ?? {}) }, body };
    calls.push(call);
    const out = await route(call);
    if (out instanceof Error) throw out;
    return out ?? jsonResponse({ error: "no route" }, 404);
  };
  return {
    calls,
    proxy: true,
    venueFetch: async (url, { needProxy, ...init } = {}) => {
      if (needProxy !== true) return handle("direct", url, init);
      const res = await handle("proxy", url, init);
      res.proxy = { attempts: 1, bytes: 100, country, usage: null };
      return res;
    },
  };
}

export function rpcResult(call, results) {
  const batch = JSON.parse(call.body);
  return jsonResponse(batch.map((c, i) => ({ jsonrpc: "2.0", id: c.id, result: results(c, i) })));
}

export const word = (n) => `0x${BigInt(n).toString(16).padStart(64, "0")}`;
