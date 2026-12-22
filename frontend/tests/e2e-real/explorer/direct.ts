import { intentOf, type Bare, type Step } from "./offers.ts";
import { thingOf, wordsOf } from "./same.ts";

const MOST_THINGS = 3;

type Spot =
  | { page: "library" }
  | { page: "trash" }
  | { page: "collection"; name: string }
  | { page: "model"; name: string };
const library: Spot = { page: "library" };

const isChange = (step: Step) => intentOf(step).do !== "look";
const inside = (collection: string): Spot =>
  collection ? { page: "collection", name: collection } : library;

function spotOf(step: Step, before: Step[]): Spot | null {
  switch (step.act) {
    case "restore":
    case "purge":
    case "restore-collection":
    case "purge-collection":
      return { page: "trash" };
    case "delete-collection":
      return inside(listOpenAfter(before));
    case "open-model":
      return inside(homeOf(step.model, [...before, step]));
    case "create-collection":
      return inside(step.collection.slice(0, Math.max(step.collection.lastIndexOf("/"), 0)));
    case "rename-collection":
      return inside(step.collection);
    case "upload":
      return inside(step.collection ?? "");
    case "rename":
    case "describe":
    case "tag":
    case "favorite":
    case "move":
    case "delete":
    case "abandon-edit":
      return { page: "model", name: step.model };
    default:
      return null;
  }
}

function listOpenAfter(steps: Step[]): string {
  const list = steps.findLast(({ act }) => act === "open-library" || act === "open-collection");
  return list?.act === "open-collection" ? list.collection : "";
}

function homeOf(model: string, before: Step[]): string {
  const opened = before.findLastIndex((step) => step.act === "open-model" && step.model === model);
  return listOpenAfter(before.slice(0, Math.max(opened, 0)));
}

function wayTo(spot: Spot, before: Step[]): Bare[] {
  if (spot.page === "trash") return [{ act: "open-trash" }];
  if (spot.page === "library") return [{ act: "open-library" }];
  if (spot.page === "model")
    return [
      ...wayTo(inside(homeOf(spot.name, before)), before),
      { act: "open-model", model: spot.name },
    ];
  const names = spot.name.split("/");
  return [
    { act: "open-library" },
    ...names.map((_name, at) => ({
      act: "open-collection" as const,
      collection: names.slice(0, at + 1).join("/"),
    })),
  ];
}

function spotAfter(step: Step, spot: Spot | null): Spot | null {
  if (step.act === "rename") return { page: "model", name: step.to };
  return step.act === "delete" || step.act === "rename-collection" ? null : spot;
}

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
    let spot: Spot | null = library;
    return chosen.flatMap(({ step, at }): Step[] => {
      const done = steps.slice(0, at);
      const needed = spotOf(step, done);
      const there = !needed || JSON.stringify(needed) === JSON.stringify(spot);
      const way = there ? [] : wayTo(needed, done);
      const begun = spot?.page === "library" && way[0]?.act === "open-library";
      spot = spotAfter(step, needed ?? spot);
      return [...way.slice(begun ? 1 : 0), step];
    });
  });
}
