import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { parseSeed } from "../../../scripts/library-journey.ts";
import { STARTS, type StartState } from "./colleague.ts";
import type { Generator } from "./generator.ts";
import { replayOf } from "./replay.ts";
import type { Replay } from "./report.ts";
import type { Plan } from "./run.ts";
import { generator as seeded } from "./seeded.ts";

const USAGE = `Usage: node scripts/explore.ts --generator seeded|fast-check|bombadil --seed N --budget 10m --out DIR
  [--journeys N] [--length N] [--start lived-in|stocked|empty|all]
       node scripts/explore.ts --replay result.json --out DIR [--shorten] [--budget 10m]`;
const ROUND: StartState[] = ["lived-in", "stocked", "lived-in", "empty"];
const OPTIONAL = new Set(["fast-check", "bombadil"]);

/** The command was not understood. The message says how to use it. */
export class Usage extends Error {
  constructor() {
    super(USAGE);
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

/**
 * Read a command, make its directory and take away the result of an earlier run there.
 *
 * `file` is where the new result goes. `ended` compares a replay with what was stored, and is
 * null for a run that is not one.
 */
export async function readCommand(args: string[], tools: string) {
  const { values } = parseArgs({
    args,
    options: {
      generator: { type: "string", default: "seeded" },
      seed: { type: "string", default: "1" },
      budget: { type: "string", default: "10m" },
      out: { type: "string" },
      replay: { type: "string" },
      shorten: { type: "boolean", default: false },
      journeys: { type: "string", default: "" },
      length: { type: "string", default: "" },
      start: { type: "string", default: "all" },
    },
  });
  if (!values.out) throw new Usage();
  const replayed: Replay | null = values.replay
    ? JSON.parse(readFileSync(values.replay, "utf8"))
    : null;
  const wanted = replayed?.startState ?? values.start;
  const starts = wanted === "all" ? ROUND : STARTS.filter((one) => one === wanted);
  if (!starts.length) throw new Usage();
  const seed = replayed?.seed ?? parseSeed(values.seed);
  const budget = budgetOf(values.budget);
  const most = count(values.journeys, replayed && !values.shorten ? 1 : Infinity);
  const length = count(values.length, 8);

  const out = resolve(values.out);
  const file = join(out, "result.json");
  mkdirSync(out, { recursive: true });
  rmSync(file, { force: true });
  const replay = replayed && replayOf(replayed, values.shorten);
  const generator = replay?.generator ?? (await generatorOf(values.generator, tools));
  const place = mkdtempSync(join(out, "installation-"));
  const homes = (most === 1 ? ["one"] : ["one", "two"]).map((name) => join(place, name));
  const plan = { generator, seed, budget, most, length, starts, homes, tools } satisfies Omit<
    Plan,
    "signal" | "say"
  >;
  const name = replayed ? "replay" : values.generator;
  return { plan, name, file, ended: replay?.ended ?? null };
}
