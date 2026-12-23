import { redact } from "../observer/redact.ts";
import type { StartState } from "./colleague.ts";
import type { Generator, Host } from "./generator.ts";
import { createGuide } from "./guide.ts";
import { Found, newTally, NotOffered, type Journey, type Tally } from "./journey.ts";
import { knownFindings, type Known } from "./known.ts";
import { pick, WEIGHTS } from "./offers.ts";
import type { Discovery, Run } from "./report.ts";

/** A browser, and the journeys of its users. */
export type Player<Scene> = {
  version: string;
  isAlive(): boolean;
  begin(scene: Scene, notes: { known: Known[]; tally: Tally }): Promise<Journey>;
  close(): Promise<void>;
};

/**
 * What a run needs of the computer. `prepare` makes a stocked installation in a home, which may
 * be `used` by an earlier one, and `clean` leaves nothing of it.
 */
export type Machine<Scene> = {
  prepare(
    home: string,
    start: StartState,
    options: { used: boolean; signal: AbortSignal },
  ): Promise<Scene>;
  clean(home: string): Promise<void>;
  launch(): Promise<Player<Scene>>;
};

/**
 * What to explore and for how long. The journeys begin from the `starts` in turn and `most` is
 * how many of them there may be. Each of the `homes` is a directory for an installation: with
 * two, one is made ready while the user works in the other.
 */
export type Plan = {
  generator: Generator;
  seed: number;
  budget: number;
  most: number;
  length: number;
  starts: StartState[];
  homes: string[];
  tools: string;
  signal: AbortSignal;
  say: (line: string) => void;
};

type Ready<Scene> = { scene: Scene } | { failed: Error };

function scenesIn<Scene>({ homes, starts, signal }: Plan, machine: Machine<Scene>) {
  const made = new Set<string>();
  const waiting: { home: string; ready: Promise<Ready<Scene>> }[] = [];
  let count = 0;
  let current = homes[0];
  const prepare = async (home: string, from: StartState): Promise<Ready<Scene>> => {
    try {
      const used = made.has(home);
      made.add(home);
      return { scene: await machine.prepare(home, from, { used, signal }) };
    } catch (error) {
      return { failed: error instanceof Error ? error : new Error(String(error)) };
    }
  };
  const sceneOf = (ready: Ready<Scene>): Scene => {
    if ("failed" in ready) throw ready.failed;
    return ready.scene;
  };
  const order = () => {
    const home = homes[count % homes.length];
    waiting.push({ home, ready: prepare(home, starts[count % starts.length]) });
    count += 1;
  };
  return {
    first: async () => {
      order();
      sceneOf(await waiting[0].ready);
    },
    next: async (more: boolean): Promise<Scene> => {
      if (!waiting.length) order();
      const [{ home, ready }] = waiting.splice(0, 1);
      current = home;
      const scene = sceneOf(await ready);
      if (homes.length > 1 && more) order();
      return scene;
    },
    again: async (from: StartState): Promise<Scene> => sceneOf(await prepare(current, from)),
    close: async () => {
      await Promise.all(waiting.map(({ ready }) => ready));
      const cleaned = await Promise.allSettled([...made].map((home) => machine.clean(home)));
      for (const one of cleaned) if (one.status === "rejected") throw one.reason;
    },
  };
}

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
  const { generator, seed, budget, most, length, homes, tools, signal, say } = plan;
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
    let journey: Journey | null = null;
    try {
      const scene = await nextScene();
      if (!player?.isAlive()) player = await machine.launch();
      const playing = await player.begin(scene, { known, tally });
      journey = playing;
      guide.begin();
      await play({
        offers: () => guide.weigh(playing.offers(), playing.situation(), playing.start),
        take: async (step) => {
          const before = playing.situation();
          await playing.take(step);
          guide.took(step, before, playing.situation(), playing.start);
        },
      });
      return null;
    } catch (error) {
      if (!(error instanceof Error)) throw error;
      const { steps = [], start: startState } = journey ?? {};
      if (!(error instanceof Found) || !startState)
        return {
          reason: redact(error.message.split("\n")[0]),
          replay: error instanceof NotOffered ? [] : [...steps],
          startState,
        };
      const { discrepancies } = error;
      const ms = Math.round(performance.now() - begun);
      if (generator.counts?.(discrepancies) ?? true)
        discoveries.push({ sequence: [...steps], startState, discrepancies, ms });
      throw error;
    } finally {
      await journey?.end();
    }
  };
  const journey: Host["journey"] = async (play) => {
    try {
      let silent = await attempt(play, () => scenes.next(journeys + 1 < most));
      if (silent?.startState && silent.replay.length && goesOn()) {
        const { replay, startState, reason } = silent;
        say(`played again, because of ${reason}`);
        const repeat: Play = async ({ take }) => {
          for (const step of replay) await take(step);
        };
        silent = await attempt(repeat, () => scenes.again(startState));
      }
      if (silent) inconclusive.push(silent.reason);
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
