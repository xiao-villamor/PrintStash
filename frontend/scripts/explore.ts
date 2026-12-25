import { execFileSync } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { readCommand, untilAsked, Usage } from "../tests/e2e-real/explorer/command.ts";
import { reduceResult, replayCorpus } from "../tests/e2e-real/explorer/confirm.ts";
import { describeLeftover, leftoversOf } from "../tests/e2e-real/explorer/leftovers.ts";
import { machine } from "../tests/e2e-real/explorer/machine.ts";
import { endOf, replayed as answered } from "../tests/e2e-real/explorer/replay.ts";
import { EXIT, summarize } from "../tests/e2e-real/explorer/report.ts";
import { exploreIn } from "../tests/e2e-real/explorer/run.ts";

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
  const command = await readCommand(process.argv.slice(2), tools);
  const source = commit();
  const signal = untilAsked();
  for (const one of leftoversOf(command.out)) console.error(describeLeftover(one));
  if (command.do === "corpus") {
    process.exitCode = await replayCorpus(machine, { out: command.out, signal });
    return;
  }
  if (command.do === "reduce") {
    const { found, budget, out } = command;
    process.exitCode = await reduceResult(machine, found, { out, signal, budget, source });
    return;
  }
  const { plan, name, file, out, replayed } = command;
  const say = (line: string) => console.error(line);
  const { browser, ...did } = await exploreIn(out, { ...plan, signal, say }, machine);
  const { run, known } = replayed ? answered(replayed, did) : { run: did, known: [] };
  const summary = summarize(run);
  const replay = replayed && endOf(replayed, summary);
  const generator = { name, version: plan.generator.version };
  const result = {
    ...source,
    seed: plan.seed,
    generator,
    browser,
    replay,
    replayKnown: known,
    ...summary,
  };
  writeFileSync(file, `${JSON.stringify(result, null, 2)}\n`);
  console.log(`${name} seed ${plan.seed}: ${summary.message}`);
  const as = known.length ? `, which is the known finding ${known.join(", ")}` : "";
  if (replay) console.log(`The stored discrepancy: ${replay}${as}`);
  for (const one of summary.discrepancies) console.log(JSON.stringify(one));
  for (const one of summary.said) console.log(`Heard at ${one}`);
  for (const one of summary.besides) console.log(`In the same step: ${one}`);
  process.exitCode = EXIT[summary.verdict];
}

main().catch((error: Error) => {
  console.error(error instanceof Usage ? error.message : (error.stack ?? error.message));
  process.exitCode = 2;
});
