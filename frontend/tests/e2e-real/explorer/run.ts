import type { StartState } from "./colleague.ts";
import type { Generator, Host } from "./generator.ts";
import { createGuide } from "./guide.ts";
import { Found, newTally } from "./journey.ts";
import { knownFindings } from "./known.ts";
import { pick, WEIGHTS } from "./offers.ts";
import type { Discovery, Run } from "./report.ts";
import { played, scenesIn, type Attempt, type Machine, type Order, type Player } from "./scenes.ts";

/**
 * What to explore and for how long. The journeys begin from the `starts` in turn and `most` is
 * how many of them there may be. Each of the `homes` is a directory for an installation: with
 * two, one is made ready while the user works in the other.
 */
export type Plan = Order & {
  generator: Generator;
  seed: number;
  budget: number;
  most: number;
  length: number;
  tools: string;
  say: (line: string) => void;
};

type Play = Parameters<Host["journey"]>[0];

/**
 * Let a generator explore until its time is over, its journeys are done, it is told to stop or
 * it found something.
 *
 * A journey without a verdict is played once more, because a busy machine explains one and
 * rarely two in a row. Nothing is left running, whatever fails.
 */
export async function explore<Scene>(
  plan: Plan,
  machine: Machine<Scene>,
): Promise<Run & { browser: string }> {
  const { generator, seed, budget, most, length, tools, starts, signal, say } = plan;
  const known = knownFindings();
  const tally = newTally();
  const guide = createGuide();
  const inconclusive: string[] = [];
  const discoveries: Discovery[] = [];
  const scenes = scenesIn(plan, machine);
  let player: Player<Scene> | null = null;
  let journeys = 0;
  let begun = performance.now();
  const msLeft = () => budget - (performance.now() - begun);
  const goesOn = () => !signal.aborted && msLeft() > 0;

  const attempt = async (play: Play, nextScene: () => Promise<Scene>) => {
    signal.throwIfAborted();
    let start = starts[0];
    const result = await played(
      async () => {
        const scene = await nextScene();
        if (!player?.isAlive()) player = await machine.launch();
        const journey = await player.begin(scene, { known, tally });
        ({ start } = journey);
        guide.begin();
        return journey;
      },
      (journey) =>
        play({
          offers: () => guide.weigh(journey.offers(), journey.situation(), start),
          take: async (step) => {
            const before = journey.situation();
            await journey.take(step);
            guide.took(step, before, journey.situation(), start);
          },
        }),
    );
    return { ...result, start };
  };
  const journey: Host["journey"] = async (play) => {
    try {
      let result: Attempt & { start: StartState } = await attempt(play, () =>
        scenes.next(journeys + 1 < most),
      );
      if (result.end === "inconclusive" && result.taken.length && goesOn()) {
        const { taken, start, reason } = result;
        say(`played again, because of ${reason}`);
        const repeat: Play = async ({ take }) => {
          for (const step of taken) await take(step);
        };
        result = await attempt(repeat, () => scenes.again(start));
      }
      if (result.end === "inconclusive") inconclusive.push(result.reason);
      if (result.end !== "found") return;
      const { taken: sequence, start: startState, discrepancies } = result;
      const ms = Math.round(performance.now() - begun);
      discoveries.push({ sequence, startState, discrepancies, ms });
      throw new Found(discrepancies);
    } finally {
      journeys += 1;
      const seconds = Math.round((performance.now() - begun) / 1000);
      say(
        `${seconds} s: journey ${journeys}, ${tally.actions} actions, ${inconclusive.length} without a verdict`,
      );
    }
  };

  try {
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
    return { discoveries, inconclusive, journeys, ms, tally, stopped, browser: version };
  } finally {
    await player?.close();
    await scenes.close();
  }
}
