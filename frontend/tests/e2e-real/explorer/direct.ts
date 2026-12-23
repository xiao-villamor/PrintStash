import type { Before } from "./act.ts";
import { actOf, DOMAINS, type Bare, type Place, type Step } from "./domains.ts";
import { destinationOf, doneBy } from "./offers.ts";
import { isChange, thingOf, wordsOf } from "./same.ts";

const MOST_THINGS = 3;

type Visit = { step: Step; listOpen: string };

function visitsIn(steps: Step[]): Visit[] {
  let listOpen = "";
  return steps.map((step) => {
    const visit = { step, listOpen };
    const place = destinationOf(step);
    if (place?.page === "library") listOpen = place.collection ?? "";
    return visit;
  });
}

function beforeOf(steps: Step[], at: number): Before {
  const visits = visitsIn(steps).slice(0, at + 1);
  return {
    listOpen: visits[at].listOpen,
    homeOf: (name) =>
      visits.findLast(
        ({ step }) =>
          (step.act === "open-model" && step.model === name) ||
          (step.act === "open-set" && step.set === name),
      )?.listOpen ?? "",
  };
}

const wayTo = (place: Place, before: Before): Bare[] =>
  DOMAINS.flatMap((domain) => domain.wayTo(place, before) ?? []);

const pageOf = (place: Place | null) => JSON.stringify(place);

/**
 * Journeys that do only what was done to one thing and then the last step, by the shortest way.
 *
 * The thing is what the last step names. If nothing was done to that, the things that were
 * changed last are tried one by one. Such a journey is a guess: it may not fail, and then costs
 * one attempt.
 */
export function direct(steps: Step[]): Step[][] {
  const last = steps.at(-1);
  if (!last) return [];
  const before = steps.slice(0, -1);
  const words = wordsOf([last]);
  const changed = [...new Set(before.filter(isChange).toReversed().flatMap(thingOf))];
  const names = (step: Step, some: string[]) =>
    isChange(step) && wordsOf([step]).some((word) => some.includes(word));
  const groups =
    isChange(last) || before.some((step) => names(step, words))
      ? [words]
      : changed.slice(0, MOST_THINGS).map((thing) => [thing]);
  return groups.map((group) => {
    const chosen = steps
      .map((step, at) => ({ step, at }))
      .filter(({ step, at }) => at === before.length || names(step, group));
    let open: Place | null = { page: "library", collection: null, filtered: false };
    return chosen.flatMap(({ step, at }): Step[] => {
      const done = doneBy(step);
      const act = actOf(done);
      const before = beforeOf(steps, at);
      const needed = "step" in step ? null : (act.where?.(done, before) ?? null);
      const there = !needed || pageOf(needed) === pageOf(open);
      const way = there ? [] : wayTo(needed, before);
      const isAtDoor = open !== null && pageOf(open) === pageOf(way[0] && destinationOf(way[0]));
      const left = act.does === "change" && !("step" in step) ? act.leaves?.(done) : undefined;
      open = left === undefined ? (needed ?? open) : left;
      return [...way.slice(isAtDoor ? 1 : 0), step];
    });
  });
}
