import { parseArgs } from "node:util";
import { act, WORKFLOWS } from "./act.ts";
import {
  clean,
  diagnose,
  observe,
  report,
  reset,
  start,
  type Installation,
  type Observation,
} from "./installation.ts";

const USAGE = `Usage: pnpm harness <command> <directory>
  start [--unconfigured]
  diagnose
  reset [--isolated]
  observe
  act <workflow> <evidence>
  clean

Workflows: ${WORKFLOWS.join(", ")}`;

async function main() {
  const { positionals, values } = parseArgs({
    allowPositionals: true,
    options: { unconfigured: { type: "boolean" }, isolated: { type: "boolean" } },
  });
  const [command, home, ...rest] = positionals;
  const [workflow, evidence, ...extra] = command === "act" ? rest : ["", "", ...rest];
  const flags = Object.keys(values);
  const accepted = { start: "unconfigured", reset: "isolated" }[command ?? ""];
  if (!home || extra.length || flags.some((flag) => flag !== accepted)) throw new Error(USAGE);

  const cancelled = new AbortController();
  const { signal } = cancelled;
  for (const name of ["SIGINT", "SIGTERM"] as const)
    process.once(name, () => cancelled.abort(new Error(`Cancelled by ${name}`)));
  const print = (value: Installation | Observation) => console.log(JSON.stringify(value, null, 2));

  if (command === "start")
    print(await start(home, values.unconfigured ? { admin: null, signal } : { signal }));
  else if (command === "reset")
    print(await reset(home, { mode: values.isolated ? "isolated" : "fork", signal }));
  else if (command === "observe") print(await observe(home));
  else if (command === "clean") await clean(home);
  else if (command === "act") process.exitCode = await act(home, { workflow, evidence, signal });
  else if (command === "diagnose") {
    const diagnosis = await diagnose(home);
    console.log(report(diagnosis));
    if (diagnosis.failing.length) process.exitCode = 1;
  } else throw new Error(USAGE);
}

main().catch((error: Error) => {
  console.error(error.message);
  process.exitCode = 1;
});
