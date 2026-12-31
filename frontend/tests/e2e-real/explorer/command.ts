import { mkdirSync, readFileSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { parseSeed } from "../../../scripts/library-journey.ts";
import type { StartState } from "./act.ts";
import { STARTS } from "./colleague.ts";
import { failureIn } from "./confirm.ts";
import { corpus, type Origin } from "./corpus.ts";
import { FOCUSES, type Focus } from "./domains.ts";
import type { Generator } from "./generator.ts";
import type { Failure } from "./reduce.ts";
import { replayOf } from "./replay.ts";
import type { Replay } from "./report.ts";
import type { Plan } from "./run.ts";
import { generator as seeded } from "./seeded.ts";

const USAGE = `Usage: node scripts/explore.ts --generator seeded|fast-check|bombadil --seed N --budget 10m --out DIR
  [--domain library|printing|all] [--journeys N] [--length N]
  [--start lived-in|stocked|empty|workshop|busy|all]
       node scripts/explore.ts --replay result.json --out DIR
       node scripts/explore.ts --reduce result.json --budget 10m --out DIR
       node scripts/explore.ts --corpus --out DIR`;
const ROUNDS = {
  library: ["lived-in", "stocked", "lived-in", "empty"],
  printing: ["busy", "workshop"],
  all: ["busy", "lived-in", "workshop", "stocked"],
} satisfies Record<Focus, StartState[]>;
const OPTIONAL = new Set(["fast-check", "bombadil"]);

/** The command was not understood. The message says how to use it. */
export class Usage extends Error {
  constructor(reason = USAGE) {
    super(reason);
  }
}

function budgetOf(text: string): number {
  const [, amount, unit] = /^(\d+)(s|m|h)$/.exec(text) ?? [];
  if (!amount) throw new Usage();
  return Number(amount) * (unit === "h" ? 3_600_000 : unit === "m" ? 60_000 : 1_000);
}

function count(text: string, fallback: number): number {
  if (!text) return fallback;
  if (!/^[1-9]\d*$/.test(text)) throw new Usage();
  return Number(text);
}

async function generatorOf(name: string, tools: string): Promise<Generator> {
  if (name === "seeded") return seeded;
  if (!OPTIONAL.has(name)) throw new Usage();
  return (await import(pathToFileURL(join(tools, `${name}.ts`)).href)).generator;
}

const ENDING = ["SIGINT", "SIGTERM", "SIGHUP"] as const;

/**
 * Tell a run to end by the first of the signals that ask for it, such as a terminal that is
 * closed. Another one does not cut short what the run does to leave nothing behind.
 */
export function untilAsked(
  from: { on(name: NodeJS.Signals, heard: () => void): void } = process,
): AbortSignal {
  const cancelled = new AbortController();
  for (const name of ENDING)
    from.on(name, () => cancelled.abort(new Error(`Cancelled by ${name}`)));
  return cancelled.signal;
}

/**
 * What to do, with everything that was read from files. `file` is where the result goes. The
 * homes of the plan are only names, for directories somewhere in `out`.
 */
export type Command =
  | {
      do: "explore";
      plan: Omit<Plan, "signal" | "say">;
      name: string;
      file: string;
      out: string;
      replayed: Replay | null;
    }
  | { do: "reduce"; found: Origin & Failure; budget: number; out: string }
  | { do: "corpus"; out: string };

/**
 * Read a command, make its directory and take away the results of an earlier run there.
 * `--replay` with `--shorten` is another way to say `--reduce`.
 */
export async function readCommand(args: string[], tools: string): Promise<Command> {
  const { values } = parseArgs({
    args,
    options: {
      generator: { type: "string", default: "seeded" },
      seed: { type: "string", default: "1" },
      budget: { type: "string", default: "10m" },
      out: { type: "string" },
      replay: { type: "string" },
      reduce: { type: "string" },
      shorten: { type: "boolean", default: false },
      corpus: { type: "boolean", default: false },
      journeys: { type: "string", default: "" },
      length: { type: "string", default: "" },
      start: { type: "string", default: "all" },
      domain: { type: "string", default: "library" },
    },
  });
  if (!values.out || (values.shorten && !values.replay)) throw new Usage();
  const out = resolve(values.out);
  const reduced = values.shorten ? values.replay : values.reduce;
  const found = reduced ? failureIn(readFileSync(reduced, "utf8")) : null;
  if (reduced && !found) throw new Usage(`${reduced} holds no discrepancy to reduce`);
  const replayed: Replay | null =
    values.replay && !found ? JSON.parse(readFileSync(values.replay, "utf8")) : null;
  const budget = budgetOf(values.budget);
  mkdirSync(out, { recursive: true });
  const kind = values.corpus ? "corpus" : found ? "reduction" : "result";
  const file = join(out, `${kind}.json`);
  rmSync(file, { force: true });
  if (values.corpus) return { do: "corpus", out };
  if (found) return { do: "reduce", found, budget, out };

  const wanted = replayed?.startState ?? values.start;
  const focus = FOCUSES.find((one) => one === (replayed ? "all" : values.domain));
  if (!focus) throw new Usage();
  const starts = wanted === "all" ? ROUNDS[focus] : STARTS.filter((one) => one === wanted);
  if (!starts.length) throw new Usage();
  const most = count(values.journeys, replayed ? 1 : Infinity);
  const plan = {
    generator: replayed ? replayOf(replayed) : await generatorOf(values.generator, tools),
    seed: replayed?.seed ?? parseSeed(values.seed),
    budget,
    most,
    length: count(values.length, 8),
    starts,
    focus,
    shows: replayed ? 0 : 2,
    homes: most === 1 ? ["one"] : ["one", "two"],
    tools,
    cases: replayed ? [] : corpus(),
  };
  const name = replayed ? "replay" : values.generator;
  return { do: "explore", plan, name, file, out, replayed };
}
