import { execFileSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { readCommand, Usage } from "../tests/e2e-real/explorer/command.ts";
import { machine } from "../tests/e2e-real/explorer/machine.ts";
import { EXIT, summarize } from "../tests/e2e-real/explorer/report.ts";
import { explore } from "../tests/e2e-real/explorer/run.ts";

const root = resolve(import.meta.dirname, "../..");

function commit() {
  const git = (...args: string[]) =>
    execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();
  return {
    commit: git("rev-parse", "HEAD"),
    changed: git("status", "--porcelain", "--", "frontend", "backend") !== "",
  };
}

async function main() {
  const tools = process.env.EXPLORER_TOOLS ?? join(root, "reports", "explorer-tools");
  const { plan, name, file, ended } = await readCommand(process.argv.slice(2), tools);
  const source = commit();
  const cancelled = new AbortController();
  for (const signal of ["SIGINT", "SIGTERM"] as const)
    process.once(signal, () => cancelled.abort(new Error(`Cancelled by ${signal}`)));
  const { browser, ...run } = await explore(
    { ...plan, signal: cancelled.signal, say: (line) => console.error(line) },
    machine,
  );
  const summary = summarize(run);
  const replay = ended?.() ?? null;
  const generator = { name, version: plan.generator.version };
  const result = { ...source, seed: plan.seed, generator, browser, replay, ...summary };
  writeFileSync(file, `${JSON.stringify(result, null, 2)}\n`);
  console.log(`${name} seed ${plan.seed}: ${summary.message}`);
  if (replay) console.log(`The stored discrepancy: ${replay}`);
  for (const one of summary.discrepancies) console.log(JSON.stringify(one));
  process.exitCode = EXIT[summary.verdict];
}

main().catch((error: Error) => {
  console.error(error instanceof Usage ? error.message : (error.stack ?? error.message));
  process.exitCode = 2;
});
