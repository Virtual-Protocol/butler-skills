import { pathToFileURL } from "node:url";
import { toJson } from "./lib/common.mjs";
import { netFrom } from "./lib/pm.mjs";
import { emptyWithdraw, parseVenueArgs, precheck, unreadable, withdraw } from "./lib/venue.mjs";

const write = process.stdout.write.bind(process.stdout);
console.log = (...a) => console.error(...a);
console.info = (...a) => console.error(...a);

async function optionalSigner() {
  const path = process.env.BEVO_SIGNER;
  if (!path) return null;
  try {
    return await import(pathToFileURL(path).href);
  } catch {
    return null;
  }
}

async function main(argv) {
  const cmd = argv[0] ?? "";
  try {
    const { address, everything } = parseVenueArgs(argv);
    const signerMod = await optionalSigner();
    const net = netFrom(signerMod);
    if (cmd === "precheck") {
      write(toJson(await precheck({ address, net, signerMod })) + "\n");
      return 0;
    }
    if (!/^0x[0-9a-fA-F]{40}$/.test(address)) {
      write(toJson(emptyWithdraw(everything ? "all" : "cash")) + "\n");
      return 0;
    }
    if (!signerMod) throw new Error("BEVO_SIGNER is not available");
    write(toJson(await withdraw({ address, everything, net, signerMod })) + "\n");
    return 0;
  } catch (err) {
    if (cmd === "precheck") {
      write(toJson(unreadable(`${err?.code ?? "error"}: ${err?.message ?? err}`)) + "\n");
      return 0;
    }
    process.stderr.write(`error: ${String(err?.message ?? err).slice(0, 300)}\n`);
    return 1;
  }
}

process.exitCode = await main(process.argv.slice(2));
