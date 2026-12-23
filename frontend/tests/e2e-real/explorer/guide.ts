import type { StartState } from "./colleague.ts";
import {
  destinationOf,
  LOOKS,
  offersFor,
  trialOf,
  WEIGHTS,
  type Act,
  type Offer,
  type Place,
  type Situation,
  type Step,
} from "./offers.ts";

const PLAIN = 2;
const TRIED_BEFORE = 0.1;
const NEW_ACT = 3;
const ROAD = 0.12;
const CHANGED = 0.4;
const parentOf = (path: string) =>
  path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : null;
const nameOf = (place: Place): string =>
  JSON.stringify(
    place.page === "library"
      ? [place.page, place.collection]
      : [place.page, place.page === "model" && place.model],
  );

/** The pages that must look different after a step, in the Library as it was before it. */
export function changedBy(step: Step, { world }: Pick<Situation, "world">): Place[] {
  const library = (collection: string | null): Place => ({
    page: "library",
    collection,
    filtered: false,
  });
  const home = (name: string) =>
    library(
      [...world.models, ...world.trash.flatMap(({ contents }) => contents ?? [])].find(
        (model) => model.name === name,
      )?.collection ?? null,
    );
  switch (step.act) {
    case "repeat":
    case "colleague":
      return changedBy(step.step, { world });
    case "create-collection":
      return [library(parentOf(step.collection))];
    case "rename-collection":
      return [
        library(parentOf(step.collection)),
        ...world.models
          .filter(({ collection }) => collection === step.collection)
          .map(({ name }): Place => ({ page: "model", model: name })),
      ];
    case "delete-collection":
      return [library(null), { page: "trash" }];
    case "restore-collection":
      return [library(null), library(step.collection)];
    case "upload":
      return [library(step.collection), { page: "model", model: step.model }];
    case "rename":
      return [home(step.model), { page: "model", model: step.to }];
    case "describe":
    case "tag":
    case "favorite":
      return [{ page: "model", model: step.model }];
    case "move":
      return [library(step.from), library(step.to)];
    case "delete":
      return [home(step.model), { page: "trash" }];
    case "restore":
      return [home(step.model), { page: "model", model: step.model }];
    default:
      return [];
  }
}

/**
 * Leads a run to what it has not tried yet, for any generator.
 *
 * `weigh` changes the weights of the offers of a journey. A trial counts little once it was
 * made from the same start, and an act counts more until its first time. A step that only leads
 * somewhere counts for what is left to try there, and for whether something has changed that
 * page since the user last saw it. `begin` is told of every journey and `took` of every step.
 */
export function createGuide() {
  const tried = new Map<string, number>();
  const acts = new Set<Act>();
  let waiting = new Set<string>();

  const newness = (start: StartState, step: Step) => {
    const times = tried.get(`${start} ${trialOf(step)}`) ?? 0;
    const usual = (step.trouble ? 1 : PLAIN) * (acts.has(step.act) ? 1 : NEW_ACT);
    return usual * (times ? TRIED_BEFORE / times : 1);
  };
  const worthOf = (start: StartState, offers: Offer[]) => {
    const own = offers.filter(({ step }) => !LOOKS.has(step.act) && step.act !== "colleague");
    const trials = new Map(own.map(({ step }) => [trialOf(step), step]));
    return [...trials.values()].reduce(
      (sum, step) => sum + WEIGHTS[step.act] * newness(start, step),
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
          (WEIGHTS[step.act] * newness(start, step)) / (alike.get(trialOf(step)) ?? [0]).length;
        const place = destinationOf(step);
        if (!place) return { step, weight: own };
        const there = worthOf(start, offersFor({ ...situation, place }));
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
