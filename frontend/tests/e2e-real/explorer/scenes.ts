import { redact } from "../observer/redact.ts";
import type { StartState } from "./colleague.ts";
import { Found, NotOffered, type Finding, type Journey, type Tally } from "./journey.ts";
import type { Known } from "./known.ts";
import type { Step } from "./offers.ts";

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

type Ready<Scene> = { scene: Scene } | { failed: Error };

/** Where installations are made, and the starts of those that are ordered in turn. */
export type Order = { homes: string[]; starts: StartState[]; signal: AbortSignal };

/**
 * The installations of a run. With two homes, `next` has another one made ready while its own
 * is used. `again` makes one for a given start in the home that was used last.
 */
export function scenesIn<Scene>({ homes, starts, signal }: Order, machine: Machine<Scene>) {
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

/**
 * What came of one journey, and the steps that were done. Without a verdict there are none if
 * doing them again would be no use.
 */
export type Attempt =
  | { end: "agrees"; taken: Step[] }
  | { end: "found"; taken: Step[]; discrepancies: Finding[] }
  | { end: "inconclusive"; taken: Step[]; reason: string };

/** Play one journey to its end, whatever that is, and leave its page. */
export async function played(
  begin: () => Promise<Journey>,
  play: (journey: Journey) => Promise<void>,
): Promise<Attempt> {
  let journey: Journey | null = null;
  try {
    journey = await begin();
    await play(journey);
    return { end: "agrees", taken: [...journey.steps] };
  } catch (error) {
    if (!(error instanceof Error)) throw error;
    const taken = [...(journey?.steps ?? [])];
    if (error instanceof Found) return { end: "found", taken, discrepancies: error.discrepancies };
    const reason = redact(error.message.split("\n")[0]);
    return { end: "inconclusive", taken: error instanceof NotOffered ? [] : taken, reason };
  } finally {
    await journey?.end();
  }
}
