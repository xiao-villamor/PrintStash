import { mkdtempSync } from "node:fs";
import { join } from "node:path";
import type { StartState } from "./colleague.ts";
import { publishableFindings } from "./corpus.ts";
import { newTally } from "./journey.ts";
import type { Known } from "./known.ts";
import type { Step } from "./offers.ts";
import { played, scenesIn, type Attempt, type Machine } from "./scenes.ts";
import { walk } from "./shorter.ts";

type Performance = { sequence: Step[]; startState: StartState; known: Known[] };

/**
 * Do given journeys, each from its start, and leave out the steps that are not possible.
 *
 * `play` uses an installation that was reset. If all journeys begin from `always`, the next one
 * is made ready meanwhile. `playNew` uses a new one, with its own processes and directory, and
 * removes it. `close` ends everything that was started in `out`.
 */
export async function openPlayer<Scene>(
  machine: Machine<Scene>,
  { out, always, signal }: { out: string; always: StartState | null; signal: AbortSignal },
) {
  const place = mkdtempSync(join(out, "installation-"));
  const homes = (always ? ["one", "two"] : ["one"]).map((name) => join(place, name));
  const scenes = scenesIn({ homes, starts: always ? [always] : [], signal }, machine);
  let browser = await machine.launch();
  let news = 0;
  const close = async () => {
    await browser.close();
    await scenes.close();
  };
  if (always)
    await scenes.first().catch(async (error: Error) => {
      await close();
      throw error;
    });

  const perform = async (
    prepare: () => Promise<Scene>,
    { sequence, known }: Performance,
  ): Promise<Attempt> => {
    signal.throwIfAborted();
    const attempt = await played(
      async () => {
        const scene = await prepare();
        if (!browser.isAlive()) browser = await machine.launch();
        return browser.begin(scene, { known, tally: newTally() });
      },
      ({ offers, take }) =>
        walk(
          {
            offers,
            take: async (step) => {
              signal.throwIfAborted();
              await take(step);
            },
          },
          sequence,
        ),
    );
    signal.throwIfAborted();
    if (attempt.end !== "found") return attempt;
    return { ...attempt, discrepancies: publishableFindings(attempt.discrepancies) };
  };

  return {
    play: (performance: Performance): Promise<Attempt> =>
      perform(
        () => (always ? scenes.next(true) : scenes.again(performance.startState)),
        performance,
      ),
    playNew: async (performance: Performance): Promise<Attempt> => {
      news += 1;
      const home = join(place, `new-${news}`);
      const prepare = () => machine.prepare(home, performance.startState, { used: false, signal });
      try {
        return await perform(prepare, performance);
      } finally {
        await machine.clean(home);
      }
    },
    close,
  };
}
