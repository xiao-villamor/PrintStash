import { join } from "node:path";
import { failuresAmong, thenClose } from "./closing.ts";
import type { StartState } from "./act.ts";
import { publishableFindings } from "./corpus.ts";
import { newTally } from "./journey.ts";
import type { Known } from "./known.ts";
import { claimPlace, releasePlace } from "./leftovers.ts";
import type { Step } from "./domains.ts";
import { played, scenesIn, together, type Attempt, type Machine } from "./scenes.ts";
import { walk } from "./shorter.ts";

type Performance = { sequence: Step[]; startState: StartState; known: Known[] };

/**
 * Do given journeys, each from its start, and leave out the steps that are not possible.
 *
 * `play` uses an installation that was reset. If all journeys begin from `always`, the next one
 * is made ready meanwhile. `playNew` uses a new one, with its own processes and directory, and
 * removes it. `close` ends everything that was started in `out`, and only then says what could
 * not be ended or removed. A journey whose page did not settle is done twice. No open case of
 * the corpus is recognised, so each failure is given.
 */
export async function openPlayer<Scene>(
  machine: Machine<Scene>,
  { out, always, signal }: { out: string; always: StartState | null; signal: AbortSignal },
) {
  const place = claimPlace(out);
  const homes = (always ? ["one", "two"] : ["one"]).map((name) => join(place, name));
  const scenes = scenesIn({ homes, starts: always ? [always] : [], signal }, machine);
  const release = async () => releasePlace(place);
  let browser = await machine.launch().catch(async (error: Error) => {
    await release();
    throw error;
  });
  let news = 0;
  const unclean = new Set<string>();
  const close = async () => {
    const unclosed = await failuresAmong([
      () => browser.close(),
      () => scenes.close(),
      ...[...unclean].map((home) => () => machine.clean(home)),
      release,
    ]);
    if (unclosed.length) throw new Error(`Not everything could be ended: ${unclosed.join("; ")}`);
  };
  if (always)
    await scenes.first().catch(async (error: Error) => {
      await close();
      throw error;
    });

  const performOnce = async (
    prepare: () => Promise<Scene>,
    { sequence, known }: Performance,
  ): Promise<Attempt> => {
    signal.throwIfAborted();
    const attempt = await played(
      async () => {
        const scene = await prepare();
        if (!browser.isAlive()) browser = await machine.launch();
        return browser.begin(scene, { known, recognise: () => [], tally: newTally() });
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
    return attempt;
  };

  const perform = async (
    prepare: () => Promise<Scene>,
    prepareAgain: () => Promise<Scene>,
    wanted: Performance,
  ): Promise<Attempt> => {
    const first = await performOnce(prepare, wanted);
    const attempt =
      first.end === "inconclusive" && first.unsettled
        ? together(first, await performOnce(prepareAgain, wanted))
        : first;
    if (attempt.end !== "found") return attempt;
    return { ...attempt, discrepancies: publishableFindings(attempt.discrepancies) };
  };

  return {
    play: (performance: Performance): Promise<Attempt> => {
      const prepare = async () =>
        (await (always ? scenes.next(true) : scenes.again(performance.startState))).scene;
      return perform(prepare, prepare, performance);
    },
    playNew: async (performance: Performance): Promise<Attempt> => {
      news += 1;
      const home = join(place, `new-${news}`);
      const prepare = (used: boolean) => () =>
        machine.prepare(home, performance.startState, { used, signal });
      const { result, unclosed } = await thenClose(
        () => perform(prepare(false), prepare(true), performance),
        [() => machine.clean(home)],
      );
      if (unclosed.length) unclean.add(home);
      return result;
    },
    close,
  };
}
