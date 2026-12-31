import type { StartState } from "./act.ts";
import { actOf, isWithin, type Focus, type Place, type Situation, type Step } from "./domains.ts";
import {
  destinationOf,
  doneBy,
  isLook,
  offersFor,
  trialOf,
  weightOf,
  type Offer,
} from "./offers.ts";

const PLAIN = 2;
const TRIED_BEFORE = 0.1;
const NEW_ACT = 3;
const ROAD = 0.12;
const CHANGED = 0.4;
const nameOf = (place: Place): string => JSON.stringify({ ...place, filtered: undefined });

function changedBy(step: Step, { world }: Pick<Situation, "world">): Place[] {
  const done = doneBy(step);
  const act = actOf(done);
  return act.does === "change" ? act.changes(done, world) : [];
}

/**
 * Leads a run to what it has not tried yet, for any generator.
 *
 * `weigh` changes the weights of the offers of a journey. A trial counts little once it was
 * made from the same start, and an act counts more until its first time. A step that only leads
 * somewhere counts for what is left to try there, and for whether something has changed that
 * page since the user last saw it. Only what is within the `focus` can be tried there. `begin`
 * is told of every journey and `took` of every step.
 */
export function createGuide(focus: Focus = "all") {
  const tried = new Map<string, number>();
  const acts = new Set<Step["act"]>();
  let waiting = new Set<string>();

  const newness = (start: StartState, step: Step) => {
    const times = tried.get(`${start} ${trialOf(step)}`) ?? 0;
    const usual = (step.trouble ? 1 : PLAIN) * (acts.has(step.act) ? 1 : NEW_ACT);
    return usual * (times ? TRIED_BEFORE / times : 1);
  };
  const worthOf = (start: StartState, offers: Offer[]) => {
    const own = offers.filter(({ step }) => !isLook(step) && step.act !== "colleague");
    const trials = new Map(own.map(({ step }) => [trialOf(step), step]));
    return [...trials.values()].reduce(
      (sum, step) => sum + weightOf(step) * newness(start, step),
      0,
    );
  };

  return {
    begin: () => void (waiting = new Set()),
    weigh: (offers: Offer[], situation: Situation, start: StartState): Offer[] => {
      const alike = Map.groupBy(offers, ({ step }) => trialOf(step));
      const here = worthOf(start, offers);
      const roads = offers.filter(({ step }) => destinationOf(step)).length || 1;
      return offers.map(({ step }) => {
        const own =
          (weightOf(step) * newness(start, step)) / (alike.get(trialOf(step)) ?? [0]).length;
        const place = destinationOf(step);
        if (!place) return { step, weight: own };
        const offered = offersFor({ ...situation, place });
        const there = worthOf(
          start,
          offered.filter((one) => isWithin(focus, one.step)),
        );
        const changed = waiting.has(nameOf(place)) ? CHANGED * Math.max(here, there) : 0;
        return { step, weight: own + (ROAD * there + changed) / Math.sqrt(roads) };
      });
    },
    took: (step: Step, before: Situation, after: Situation, start: StartState) => {
      const trial = `${start} ${trialOf(step)}`;
      tried.set(trial, (tried.get(trial) ?? 0) + 1);
      acts.add(step.act);
      for (const place of changedBy(step, before)) waiting.add(nameOf(place));
      waiting.delete(nameOf(after.place));
    },
  };
}
