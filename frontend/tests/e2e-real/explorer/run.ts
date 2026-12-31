import { join } from "node:path";
import { isDeepStrictEqual } from "node:util";
import { thenClose } from "./closing.ts";
import type { StartState } from "./act.ts";
import { recogniserOf, type Case } from "./corpus.ts";
import { isWithin, type Focus } from "./domains.ts";
import type { Generator, Host } from "./generator.ts";
import type { Step } from "./domains.ts";
import { createGuide } from "./guide.ts";
import { Found, newTally } from "./journey.ts";
import { knownFindings } from "./known.ts";
import { claimPlace, releasePlace } from "./leftovers.ts";
import { pick, WEIGHTS } from "./offers.ts";
import type { Discovery, Repeat, Run, Shown, Unjudged } from "./report.ts";
import { failuresOf } from "./same.ts";
import {
  played,
  scenesIn,
  together,
  type Attempt,
  type Begun,
  type Machine,
  type Order,
  type Player,
} from "./scenes.ts";

/**
 * What to explore and for how long. The journeys begin from the `starts` in turn and `most` is
 * how many of them there may be. Each of the `homes` is a directory for an installation: with
 * two, one is made ready while the user works in the other. A finding is shown `shows` times
 * more. The run goes on after a failure of the `cases` that are open.
 */
export type Plan = Order & {
  generator: Generator;
  focus: Focus;
  seed: number;
  budget: number;
  most: number;
  length: number;
  shows: number;
  tools: string;
  cases: Case[];
  say: (line: string) => void;
};

type Finds = Pick<Discovery, "sequence" | "startState" | "discrepancies">;
type Play = Parameters<Host["journey"]>[0];
type Attempted = Attempt & { start: StartState; owed: string[] };

const MOST_WAITS = 10;

/**
 * Let a generator explore until its time is over, its journeys are done, it is told to stop or
 * it found something.
 *
 * A journey without a verdict is played once more, because a busy machine explains one and
 * rarely two in a row. The run keeps why. Each journey ends once the product did what it still
 * owed, or the run says that nobody waited for it. If its page never settles again, that is found. What
 * was found is shown up to `shows` more times in the time that is left. Nothing is left running,
 * whatever fails, and what could not be ended is told beside what was found.
 */
export async function explore<Scene>(
  plan: Plan,
  machine: Machine<Scene>,
): Promise<Run & { browser: string }> {
  const { generator, focus, seed, budget, most, length, shows, tools, starts, signal, say } = plan;
  const recognise = recogniserOf(plan.cases);
  const known = knownFindings();
  const tally = newTally();
  const guide = createGuide(focus);
  const inconclusive: string[] = [];
  const repeated: Repeat[] = [];
  const unjudged: Unjudged[] = [];
  const discoveries: Discovery[] = [];
  const scenes = scenesIn(plan, machine);
  let player: Player<Scene> | null = null;
  let journeys = 0;
  let begun = performance.now();
  const msLeft = () => budget - (performance.now() - begun);
  const goesOn = () => !signal.aborted && msLeft() > 0;

  const doing =
    (steps: Step[]): Play =>
    async ({ take }) => {
      for (const step of steps) await take(step);
    };

  const showAgain = async ({ sequence, startState, discrepancies }: Finds): Promise<Shown> => {
    const [gravest] = failuresOf(discrepancies, sequence);
    const shown = { times: 0, of: 0 };
    while (sequence.length && shown.of < shows && goesOn()) {
      const { taken, ...again } = await played(async () => {
        const { scene } = await scenes.again(startState);
        if (!player?.isAlive()) player = await machine.launch();
        return player.begin(scene, { known, recognise, tally: newTally() });
      }, doing(sequence));
      if (signal.aborted) break;
      shown.of += 1;
      if (again.end === "found" && isDeepStrictEqual(taken, sequence))
        shown.times += Number(failuresOf(again.discrepancies, taken).includes(gravest));
    }
    return shown;
  };

  const attempt = async (play: Play, nextScene: () => Promise<Begun<Scene>>) => {
    signal.throwIfAborted();
    let start = starts[0];
    let owed: () => string[] = () => [];
    const result = await played(
      async () => {
        const next = await nextScene();
        ({ start } = next);
        if (!player?.isAlive()) player = await machine.launch();
        const journey = await player.begin(next.scene, { known, recognise, tally });
        guide.begin();
        owed = () => journey.owed().map(({ what }) => what);
        return journey;
      },
      async (journey) => {
        await play({
          offers: () => {
            const offers = journey.offers().filter(({ step }) => isWithin(focus, step));
            return guide.weigh(offers, journey.situation(), start);
          },
          take: async (step) => {
            const before = journey.situation();
            await journey.take(step);
            guide.took(step, before, journey.situation(), start);
          },
        });
        for (let waits = 0; waits < MOST_WAITS && goesOn(); waits += 1) {
          const [first] = journey.owed();
          if (!first) return;
          await journey.take(first.step);
        }
      },
    );
    return { ...result, start, owed: result.end === "agrees" ? owed() : [] };
  };
  const journey: Host["journey"] = async (play) => {
    try {
      let result: Attempted = await attempt(play, () => scenes.next(journeys + 1 < most));
      if (result.end === "inconclusive" && result.taken.length && goesOn()) {
        const { taken, start, reason } = result;
        say(`played again, because of ${reason}`);
        const first = result;
        const again = await attempt(doing(taken), () => scenes.again(start));
        result = { ...together(first, again), start, owed: again.owed };
        const { end: ended } = result;
        repeated.push({ journey: journeys + 1, startState: start, sequence: taken, reason, ended });
      }
      unjudged.push(...result.owed.map((what) => ({ journey: journeys + 1, what })));
      if (result.end === "inconclusive") inconclusive.push(result.reason);
      if (result.end !== "found") return;
      const { taken: sequence, start: startState, discrepancies, besides, said } = result;
      const ms = Math.round(performance.now() - begun);
      const discovery = { sequence, startState, discrepancies, besides, said, ms };
      discoveries.push({ ...discovery, shown: { times: 0, of: 0 } });
      discoveries.splice(-1, 1, { ...discovery, shown: await showAgain(discovery) });
      throw new Found(discrepancies, besides, said);
    } finally {
      journeys += 1;
      const seconds = Math.round((performance.now() - begun) / 1000);
      say(
        `${seconds} s: journey ${journeys}, ${tally.actions} actions, ${inconclusive.length} without a verdict`,
      );
    }
  };

  const work = async () => {
    await scenes.first();
    player = await machine.launch();
    const { version } = player;
    begun = performance.now();
    const open = () => goesOn() && journeys < most && !discoveries.length;
    const host: Host = { seed, length, tools, pick, weights: WEIGHTS, msLeft, open, journey };
    await generator.explore(host).catch((error) => {
      if (!discoveries.length && !signal.aborted) throw error;
    });
    const ms = performance.now() - begun;
    const stopped = signal.aborted;
    const did = { discoveries, inconclusive, repeated, unjudged, journeys, ms, tally, stopped };
    return { ...did, browser: version };
  };
  const { result, unclosed } = await thenClose(work, [
    async () => player?.close(),
    () => scenes.close(),
  ]);
  return { ...result, unclosed };
}

/** Explore with the installations in a directory of their own in `out`, which is then removed. */
export async function exploreIn<Scene>(out: string, plan: Plan, machine: Machine<Scene>) {
  const place = claimPlace(out);
  const homes = plan.homes.map((name) => join(place, name));
  const { result, unclosed } = await thenClose(
    () => explore({ ...plan, homes }, machine),
    [async () => releasePlace(place)],
  );
  return { ...result, unclosed: [...result.unclosed, ...unclosed] };
}
