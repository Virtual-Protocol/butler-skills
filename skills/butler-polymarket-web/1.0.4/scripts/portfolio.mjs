import { okEnvelope, parseArgs, runScript } from "./lib/common.mjs";
import { netFrom } from "./lib/pm.mjs";
import { assertAddress, mapReadError, readPortfolio } from "./lib/portfolio.mjs";

await runScript(
  async () => {
    try {
      const args = parseArgs(process.argv.slice(2), { address: { type: "string" }, walletid: { type: "string" } });
      const address = assertAddress(args.address);
      const { status, data, notices, awakeUntil } = await readPortfolio(address, netFrom(null));
      return status === "done" ? { ...okEnvelope(status, data), notices, awakeUntil } : okEnvelope(status, data);
    } catch (err) {
      const e = mapReadError(err);
      return { ok: false, status: "error", data: null, error: { code: e.code, message: e.message, ...(e.hint ? { hint: e.hint } : {}) } };
    }
  },
  { bare: true },
);
process.exitCode = 0;
