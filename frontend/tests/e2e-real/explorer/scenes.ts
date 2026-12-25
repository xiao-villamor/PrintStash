import { isDeepStrictEqual } from "node:util";
import { redact } from "../observer/redact.ts";
import { failuresAmong, thenClose } from "./closing.ts";
import type { StartState } from "./act.ts";
import {
  Found,
  NotOffered,
  Recognised,
  Unsettled,
  type Finding,
  type Journey,
  type Notes,
} from "./journey.ts";
import type { Step } from "./domains.ts";
import { failureOf } from "./same.ts";

/** A browser, and the journeys of its users. */
export type Player<Scene> = {
  version: string;
  isAlive(): boolean;
  begin(scene: Scene, notes: Notes): Promise<Journey>;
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

/** An installation that is ready, and the start that it was stocked with. */
export type Begun<Scene> = { scene: Scene; start: StartState };

/** Where installations are made, and the starts of those that are ordered in turn. */
export type Order = { homes: string[]; starts: StartState[]; signal: AbortSignal };

/**
 * The installations of a run. With two homes, `next` has another one made ready while its own
 * is used. `again` makes one for a given start in the home that was used last.
 */
export function scenesIn<Scene>({ homes, starts, signal }: Order, machine: Machine<Scene>) {
  const made = new Set<string>();
  const waiting: { home: string; start: StartState; ready: Promise<Ready<Scene>> }[] = [];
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
    const start = starts[count % starts.length];
    waiting.push({ home, start, ready: prepare(home, start) });
    count += 1;
  };
  return {
    first: async () => {
      order();
      sceneOf(await waiting[0].ready);
    },
    next: async (more: boolean): Promise<Begun<Scene>> => {
      if (!waiting.length) order();
      const [{ home, start, ready }] = waiting.splice(0, 1);
      current = home;
      const scene = sceneOf(await ready);
      if (homes.length > 1 && more) order();
      return { scene, start };
    },
    again: async (start: StartState): Promise<Begun<Scene>> => ({
      scene: sceneOf(await prepare(current, start)),
      start,
    }),
    close: async () => {
      await Promise.all(waiting.map(({ ready }) => ready));
      const unclean = await Promise.all(
        [...made].map((home) => failuresAmong([() => machine.clean(home)])),
      );
      if (unclean.some((reasons) => reasons.length)) throw new Error(unclean.flat().join("; "));
    },
  };
}

/**
 * What came of one journey, and the steps that were done. Without a verdict there are none if
 * doing them again would be no use. A finding without steps was met while the start was
 * prepared. `besides` says what else went wrong at the end of a journey that found something, and
 * `unsettled` is what a page did that never settled.
 */
export type Attempt =
  | { end: "agrees"; taken: Step[] }
  | { end: "found"; taken: Step[]; discrepancies: Finding[]; besides: string[]; said: string[] }
  | { end: "inconclusive"; taken: Step[]; reason: string; unsettled?: Finding };

/**
 * What a journey without a verdict and its repetition say together. A page that did not settle
 * after the same steps, for the same reason, both times is a finding.
 */
export function together(first: Attempt, again: Attempt): Attempt {
  if (first.end !== "inconclusive" || again.end !== "inconclusive") return again;
  const { taken, unsettled } = again;
  if (!first.unsettled || !unsettled || !isDeepStrictEqual(first.taken, taken)) return again;
  if (failureOf(first.unsettled, taken) !== failureOf(unsettled, taken)) return again;
  return { end: "found", taken, discrepancies: [unsettled], besides: [], said: [] };
}

const brief = (reason: string) => redact(reason.split("\n")[0]);

/**
 * Play one journey to its end, whatever that is, and leave its page. One that an open case ended
 * agrees as far as it went.
 */
export async function played(
  begin: () => Promise<Journey>,
  play: (journey: Journey) => Promise<void>,
): Promise<Attempt> {
  let journey: Journey | null = null;
  const playing = async (): Promise<Attempt> => {
    try {
      journey = await begin();
      await play(journey);
      await journey.finish();
      return { end: "agrees", taken: [...journey.steps] };
    } catch (error) {
      if (!(error instanceof Error)) throw error;
      const taken = [...(journey?.steps ?? [])];
      if (error instanceof Recognised) return { end: "agrees", taken };
      if (error instanceof Found) {
        const { discrepancies, besides, said } = error;
        return { end: "found", taken, discrepancies, besides: besides.map(brief), said };
      }
      const reason = brief(error.message);
      const unsettled = error instanceof Unsettled ? error.finding : undefined;
      const done = error instanceof NotOffered ? [] : taken;
      return { end: "inconclusive", taken: done, reason, unsettled };
    }
  };
  const { result, unclosed } = await thenClose(playing, [async () => journey?.end()]);
  if (!unclosed.length) return result;
  if (result.end !== "found") throw new Error(unclosed.join("; "));
  return { ...result, besides: [...result.besides, ...unclosed.map(brief)] };
}
