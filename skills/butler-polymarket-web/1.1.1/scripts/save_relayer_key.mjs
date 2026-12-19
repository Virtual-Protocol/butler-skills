import { SkillError, badArgs, loadSigner, okEnvelope, parseArgs, runScript, setWalletScope } from "./lib/common.mjs";
import { listRelayerKeys, netFrom } from "./lib/pm.mjs";
import { patchItem } from "./lib/vault.mjs";

async function readStdin() {
  const chunks = [];
  let size = 0;
  for await (const chunk of process.stdin) {
    size += chunk.length;
    if (size > 4096) throw badArgs("stdin is larger than 4 KB");
    chunks.push(chunk);
  }
  return Buffer.concat(chunks).toString("utf8");
}

await runScript(async () => {
  parseArgs(process.argv.slice(2), {});
  if (process.stdin.isTTY) throw badArgs('pipe {"apiKey":"...","address":"0x..."} on stdin; never pass the key as an argument');
  let input;
  try {
    input = JSON.parse(await readStdin());
  } catch {
    throw badArgs('stdin must be one JSON object {"apiKey","address"}');
  }
  const apiKey = typeof input?.apiKey === "string" ? input.apiKey.trim() : "";
  const address = typeof input?.address === "string" ? input.address.trim() : "";
  if (!/^[A-Za-z0-9-]{8,80}$/.test(apiKey) || !/^0x[0-9a-fA-F]{40}$/.test(address)) throw badArgs("stdin needs apiKey and a 0x address");
  const signerMod = await loadSigner();
  const net = netFrom(signerMod);
  const probe = await signerMod.mainSigner({});
  setWalletScope(probe.walletScope);
  const owner = probe.address;
  if (address.toLowerCase() !== owner.toLowerCase()) {
    throw new SkillError("RELAYER_KEY_INVALID", "That relayer key belongs to another address than this wallet; nothing was saved.", {
      hint: "Create the key while signed in to polymarket.com with this Butler wallet.",
    });
  }
  const keys = await listRelayerKeys(net, { apiKey, address: owner });
  if (!keys || !keys.some((k) => k.apiKey === apiKey)) {
    throw new SkillError("RELAYER_KEY_INVALID", "Polymarket does not accept that relayer key for this wallet; nothing was saved.", {
      hint: "Create a new key under Settings → API Keys → Relayer API Keys, then try again.",
    });
  }
  await patchItem(signerMod, owner, { relayer: { apiKey, address: owner } });
  return okEnvelope("done", { saved: true, wallet: owner, next: "Run setup.mjs to finish (trading key and login)." });
});
