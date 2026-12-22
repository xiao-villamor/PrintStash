import { chromium } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import type { Generator, Host } from "../tests/e2e-real/explorer/generator.ts";
import {
  beginJourney,
  Found,
  newTally,
  type Finding,
  type Journey,
  type StartState,
} from "../tests/e2e-real/explorer/journey.ts";
import { knownFindings } from "../tests/e2e-real/explorer/known.ts";
import { pick, WEIGHTS, type Step } from "../tests/e2e-real/explorer/offers.ts";
import { EXIT, summarize, type Discovery, type Replay } from "../tests/e2e-real/explorer/report.ts";
import { sameEnd, shorten } from "../tests/e2e-real/explorer/shorten.ts";
import { clean, reset, start } from "../tests/e2e-real/harness/installation.ts";
import { redact } from "../tests/e2e-real/observer/redact.ts";
import { parseSeed } from "./library-journey.ts";

const USAGE = `Usage: node scripts/explore.ts --generator seeded|fast-check|bombadil --seed N --budget 10m --out DIR
  [--journeys N] [--length N] [--start empty|stocked]
       node scripts/explore.ts --replay result.json --out DIR [--shorten] [--budget 10m]`;
const GENERATORS = ["seeded", "fast-check", "bombadil"] as const;
const STARTS: StartState[] = ["stocked", "empty"];
const root = resolve(import.meta.dirname, "../..");

const LAUNCH = { handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false };

class Usage extends Error {}

function budgetOf(text: string): number {
  const [, amount, unit] = /^(\d+)(s|m|h)$/.exec(text) ?? [];
  if (!amount) throw new Usage(USAGE);
  return Number(amount) * (unit === "h" ? 3_600_000 : unit === "m" ? 60_000 : 1_000);
}

function count(text: string, fallback: number): number {
  if (!text) return fallback;
  if (!/^[1-9]\d*$/.test(text)) throw new Usage(USAGE);
  return Number(text);
}

function commit() {
  const git = (...args: string[]) =>
    execFileSync("git", args, { cwd: root, encoding: "utf8" }).trim();
  return {
    commit: git("rev-parse", "HEAD"),
    changed: git("status", "--porcelain", "--", "frontend", "backend") !== "",
  };
}

function replayOf({ sequence }: Replay, shorter: boolean): Generator {
  let end: Finding[] | null = null;
  return {
    version: "replay",
    counts: (found) => end === null || sameEnd(end, found),
    explore: async ({ journey, msLeft }) => {
      const play = (steps: Step[]) =>
        journey(async ({ take }) => {
          for (const step of steps) await take(step);
        });
      const failure = async (steps: Step[]) => {
        try {
          await play(steps);
        } catch (error) {
          if (error instanceof Found) return error.discrepancies;
          throw error;
        }
        return null;
      };
      end = await failure(sequence);
      const wanted = end;
      if (!wanted || !shorter) return;
      const fails = async (steps: Step[]) => {
        const found = await failure(steps);
        return found !== null && sameEnd(wanted, found);
      };
      await shorten(sequence, { fails, open: () => msLeft() > 0 });
    },
  };
}

async function generatorOf(name: string, tools: string): Promise<Generator> {
  if (name === "seeded") return (await import("../tests/e2e-real/explorer/seeded.ts")).generator;
  if (!GENERATORS.some((known) => known === name)) throw new Usage(USAGE);
  return (await import(pathToFileURL(join(tools, `${name}.ts`)).href)).generator;
}

async function main() {
  const { values } = parseArgs({
    options: {
      generator: { type: "string", default: "seeded" },
      seed: { type: "string", default: "1" },
      budget: { type: "string", default: "10m" },
      out: { type: "string" },
      replay: { type: "string" },
      shorten: { type: "boolean", default: false },
      journeys: { type: "string", default: "" },
      length: { type: "string", default: "" },
      start: { type: "string", default: "stocked" },
    },
  });
  if (!values.out) throw new Usage(USAGE);
  const replayed: Replay | null = values.replay
    ? JSON.parse(readFileSync(values.replay, "utf8"))
    : null;
  const startState = STARTS.find((one) => one === (replayed?.startState ?? values.start));
  if (!startState) throw new Usage(USAGE);
  const seed = replayed?.seed ?? parseSeed(values.seed);
  const budget = budgetOf(values.budget);
  const most = count(values.journeys, replayed ? 1 : Infinity);
  const length = count(values.length, 12);
  const tools = process.env.EXPLORER_TOOLS ?? join(root, "reports", "explorer-tools");
  const generator = replayed
    ? replayOf(replayed, values.shorten)
    : await generatorOf(values.generator, tools);
  const out = resolve(values.out);
  mkdirSync(out, { recursive: true });
  const home = join(mkdtempSync(join(out, "installation-")), "home");

  const source = commit();
  const known = knownFindings();
  const tally = newTally();
  const inconclusive: string[] = [];
  const discoveries: Discovery[] = [];
  let journeys = 0;
  let used = false;
  let ms = 0;
  let begun = performance.now();
  const msLeft = () => budget - (performance.now() - begun);
  const cancelled = new AbortController();
  for (const name of ["SIGINT", "SIGTERM"] as const)
    process.once(name, () => cancelled.abort(new Error(`Cancelled by ${name}`)));

  const { signal } = cancelled;
  let installation = await start(home, { signal });
  let browser = await chromium.launch(LAUNCH);
  const version = browser.version();
  try {
    begun = performance.now();
    const host: Host = {
      seed,
      length,
      tools,
      pick,
      weights: WEIGHTS,
      msLeft,
      open: () => !signal.aborted && msLeft() > 0 && journeys < most && !discoveries.length,
      journey: async (play) => {
        signal.throwIfAborted();
        let journey: Journey | null = null;
        journeys += 1;
        try {
          if (used) installation = await reset(home, { signal });
          used = true;
          if (!browser.isConnected()) browser = await chromium.launch(LAUNCH);
          const options = { start: startState, known, tally };
          journey = await beginJourney(browser, installation, options);
          await play(journey);
        } catch (error) {
          if (!(error instanceof Error)) throw error;
          if (!(error instanceof Found) || !journey) {
            inconclusive.push(redact(error.message.split("\n")[0]));
            return;
          }
          const ms = Math.round(performance.now() - begun);
          const { discrepancies } = error;
          if (generator.counts?.(discrepancies) ?? true)
            discoveries.push({ sequence: [...journey.steps], discrepancies, ms });
          throw error;
        } finally {
          await journey?.end();
          const seconds = Math.round((performance.now() - begun) / 1000);
          const { length: silent } = inconclusive;
          const steps = journey?.steps.length ?? 0;
          console.error(
            `${seconds} s: journey ${journeys}, ${steps} steps, ${silent} without a verdict`,
          );
        }
      },
    };
    await generator.explore(host).catch((error) => {
      if (!discoveries.length) throw error;
    });
    ms = performance.now() - begun;
  } finally {
    await browser.close();
    await clean(home);
  }
  const summary = summarize({ discoveries, inconclusive, journeys, ms, tally });
  const result = {
    ...source,
    seed,
    generator: { name: replayed ? "replay" : values.generator, version: generator.version },
    browser: version,
    startState,
    ...summary,
  };
  writeFileSync(join(out, "result.json"), `${JSON.stringify(result, null, 2)}\n`);
  console.log(`${result.generator.name} seed ${seed}: ${summary.message}`);
  for (const one of summary.discrepancies) console.log(JSON.stringify(one));
  process.exitCode = EXIT[summary.verdict];
}

main().catch((error: Error) => {
  console.error(error instanceof Usage ? error.message : (error.stack ?? error.message));
  process.exitCode = 2;
});
