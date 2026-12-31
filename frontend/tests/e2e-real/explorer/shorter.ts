import { isDeepStrictEqual } from "node:util";
import type { Journey } from "./journey.ts";
import { actOf, type Bare, type Step } from "./domains.ts";
import { renamedBy, type Offer } from "./offers.ts";

const NAMED = {
  model: new Set(["model", "models"]),
  collection: new Set(["collection", "collections", "from", "to"]),
  document: new Set(["document"]),
  "multipart set": new Set(["set"]),
};
const TABS = new Set<Step["act"]>(["open-tab", "switch-tab"]);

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
  if (offer.act !== wanted.act) return null;
  const { fit } = actOf(wanted);
  if (fit) return fit(offer, wanted);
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
  let list = "";
  const renamed = JSON.stringify(steps, (key, value) => {
    const isEntry = /^\d+$/.test(key);
    if (!isEntry) list = key;
    return keys.has(isEntry ? list : key) && String(value) === value ? name(value) : value;
  });
  return JSON.parse(renamed);
}

/**
 * The journey without the steps from `from` up to `to`.
 *
 * Without a rename the thing keeps its old name, so the steps that follow use that one.
 */
export function without(steps: Step[], from: number, to = from + 1): Step[] {
  let after = steps.slice(to);
  for (const removed of steps.slice(from, to).toReversed()) {
    const renamed = renamedBy(removed);
    if (!renamed) continue;
    const { what, from: old, to: now } = renamed;
    after = called(after, NAMED[what], (text) => {
      if (text === now) return old;
      const isInside = what === "collection" && text.startsWith(`${now}/`);
      return isInside ? old + text.slice(now.length) : text;
    });
  }
  return [...steps.slice(0, from), ...after];
}

/** The same journey with one option less: a trouble, a file or the second tab. */
export function simplified(steps: Step[]): Step[][] {
  const oneTab = steps.filter(({ act }) => !TABS.has(act));
  const eased = steps.flatMap((step, at): Step[][] => {
    const { trouble, ...bare } = step;
    const easier: Step[] = trouble ? [bare] : [];
    if (!("step" in step)) {
      const act = actOf(step);
      const less = act.does === "change" ? (act.simpler?.(step) ?? []) : [];
      easier.push(...less.map((one) => (trouble ? { ...one, trouble } : one)));
    }
    return easier.map((one) => steps.with(at, one));
  });
  return [...(oneTab.length < steps.length ? [oneTab] : []), ...eased];
}
