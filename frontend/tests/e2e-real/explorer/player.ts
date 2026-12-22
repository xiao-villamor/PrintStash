import { chromium } from "@playwright/test";
import { mkdtempSync } from "node:fs";
import { join } from "node:path";
import { clean, reset, start, type Installation } from "../harness/installation.ts";
import { redact } from "../observer/redact.ts";
import { publishableFindings } from "./corpus.ts";
import { beginJourney, Found, newTally, type Journey, type StartState } from "./journey.ts";
import type { Known } from "./known.ts";
import type { Step } from "./offers.ts";
import type { Attempt } from "./reduce.ts";
import { follow } from "./shorter.ts";

/** Leave signals to whoever launches the browser, so that a stopped journey ends its step. */
export const LAUNCH = { handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false };

export type Performance = { sequence: Step[]; startState: StartState; known: Known[] };

/**
 * Do given journeys, each from the start state, and leave out the steps that are not possible.
 *
 * `play` resets one installation before each journey. `playNew` uses a new one, with its own
 * processes and directory, and removes it. `close` ends everything that was started in `out`.
 */
export async function openPlayer(out: string, signal: AbortSignal) {
  const newHome = () => mkdtempSync(join(out, "installation-"));
  const home = newHome();
  let installation = await start(home, { signal });
  let browser = await chromium.launch(LAUNCH).catch(async (error: Error) => {
    await clean(home);
    throw error;
  });
  let used = false;

  const perform = async (
    prepare: () => Promise<Installation>,
    { sequence, startState, known }: Performance,
  ): Promise<Attempt> => {
    let journey: Journey | null = null;
    try {
      const where = await prepare();
      if (!browser.isConnected()) browser = await chromium.launch(LAUNCH);
      journey = await beginJourney(browser, where, { start: startState, known, tally: newTally() });
      const { offers, take } = journey;
      await follow(
        {
          offers,
          take: async (step) => {
            signal.throwIfAborted();
            await take(step);
          },
        },
        sequence,
      );
      return { end: "agrees", taken: [...journey.steps] };
    } catch (error) {
      signal.throwIfAborted();
      if (!(error instanceof Error)) throw error;
      if (error instanceof Found && journey)
        return {
          end: "found",
          taken: [...journey.steps],
          discrepancies: publishableFindings(error.discrepancies),
        };
      return { end: "inconclusive", reason: redact(error.message.split("\n")[0]) };
    } finally {
      await journey?.end();
    }
  };

  return {
    play: async (performance: Performance): Promise<Attempt> => {
      signal.throwIfAborted();
      const prepare = async () => {
        if (used) installation = await reset(home, { signal });
        used = true;
        return installation;
      };
      return perform(prepare, performance);
    },
    playNew: async (performance: Performance): Promise<Attempt> => {
      const other = newHome();
      try {
        return await perform(() => start(other, { signal }), performance);
      } finally {
        await clean(other);
      }
    },
    close: async () => {
      await browser.close();
      await clean(home);
    },
  };
}
