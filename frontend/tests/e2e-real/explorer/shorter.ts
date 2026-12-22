import { isDeepStrictEqual } from "node:util";
import type { Journey } from "./journey.ts";
import { doneBy, type Bare, type Offer, type Step } from "./offers.ts";

const TABS = new Set<Step["act"]>(["open-tab", "switch-tab"]);
const parentOf = (path: string) => path.slice(0, Math.max(path.lastIndexOf("/"), 0));

function adapted(offer: Step, wanted: Step): Step | null {
  if (offer.act === "colleague" && wanted.act === "colleague") {
    const step = adaptedBare(offer.step, wanted.step);
    return step && { ...wanted, step };
  }
  if (offer.act === "repeat" && wanted.act === "repeat")
    return offer.step.act === wanted.step.act ? offer : null;
  if ("step" in offer || "step" in wanted) return null;
  const { trouble, ...bare } = wanted;
  const step = adaptedBare(offer, bare);
  return step && (trouble ? { ...step, trouble } : step);
}

function adaptedBare(offer: Bare, wanted: Bare): Bare | null {
  if (offer.act === "upload" && wanted.act === "upload")
    return { ...wanted, collection: offer.collection };
  if (offer.act === "create-collection" && wanted.act === "create-collection") {
    if (offer.taken !== wanted.taken) return null;
    if (offer.taken) return { ...wanted, collection: offer.collection };
    return parentOf(offer.collection) === parentOf(wanted.collection) ? wanted : null;
  }
  if (offer.act === "tag" && wanted.act === "tag") {
    const possible = offer.model === wanted.model && !offer.tags.includes(wanted.tag);
    return possible ? { ...wanted, tags: offer.tags } : null;
  }
  if (offer.act === "move" && wanted.act === "move") {
    const possible = offer.model === wanted.model && offer.to === wanted.to;
    return possible ? { ...wanted, from: offer.from } : null;
  }
  if (
    (offer.act === "rename" && wanted.act === "rename") ||
    (offer.act === "describe" && wanted.act === "describe")
  )
    return offer.model === wanted.model ? wanted : null;
  if (offer.act === "rename-collection" && wanted.act === "rename-collection")
    return offer.collection === wanted.collection ? wanted : null;
  if (wanted.act === "search" || wanted.act === "find")
    return wanted.act === offer.act ? wanted : null;
  return isDeepStrictEqual(offer, wanted) ? wanted : null;
}

/**
 * The step as the user can do it now, or null when what it needs is not there.
 *
 * After other steps are removed, a Model may be in another collection or have other tags. The
 * step keeps its own choices, such as a new name, and takes the rest from what is offered.
 */
export function fitted(offers: Offer[], wanted: Step): Step | null {
  for (const { step } of offers) {
    if (step.act !== wanted.act || step.trouble) continue;
    const possible = adapted(step, wanted);
    if (possible) return possible;
  }
  return null;
}

/**
 * Do the steps that are possible, in order, and leave out the others. Trying one that is not
 * offered would fail in a healthy product too, and say nothing about the failure.
 */
export async function walk(
  { offers, take }: Pick<Journey, "offers" | "take">,
  sequence: Step[],
): Promise<void> {
  for (const step of sequence) {
    const possible = fitted(offers(), step);
    if (possible) await take(possible);
  }
}

function called(steps: Step[], keys: Set<string>, name: (text: string) => string): Step[] {
  return JSON.parse(JSON.stringify(steps), (key, value) =>
    keys.has(key) && String(value) === value ? name(value) : value,
  );
}

/**
 * The journey without the steps from `from` up to `to`.
 *
 * Without a rename the thing keeps its old name, so the steps that follow use that one.
 */
export function without(steps: Step[], from: number, to = from + 1): Step[] {
  let after = steps.slice(to);
  for (const removed of steps.slice(from, to).toReversed().map(doneBy)) {
    if (removed.act === "rename")
      after = called(after, new Set(["model"]), (text) =>
        text === removed.to ? removed.model : text,
      );
    if (removed.act === "rename-collection") {
      const parent = parentOf(removed.collection);
      const target = parent ? `${parent}/${removed.to}` : removed.to;
      after = called(after, new Set(["collection", "from", "to"]), (text) =>
        text === target || text.startsWith(`${target}/`)
          ? removed.collection + text.slice(target.length)
          : text,
      );
    }
  }
  return [...steps.slice(0, from), ...after];
}

/** The same journey with one option less: a trouble, a file or the second tab. */
export function simplified(steps: Step[]): Step[][] {
  const oneTab = steps.filter(({ act }) => !TABS.has(act));
  const eased = steps.flatMap((step, at): Step[][] => {
    const { trouble, ...bare } = step;
    const easier: Step[] = trouble ? [bare] : [];
    if (step.act === "upload" && step.files.length > 1)
      for (const file of step.files)
        easier.push({ ...step, files: step.files.filter((other) => other !== file) });
    return easier.map((one) => steps.with(at, one));
  });
  return [...(oneTab.length < steps.length ? [oneTab] : []), ...eased];
}
