import type { Finding } from "./journey.ts";
import type { Step } from "./offers.ts";

const nameOf = ({ kind, subject }: Finding) => `${kind} ${subject.replaceAll(/\d+/g, "#")}`;

/** Whether two journeys ended in the same way. Ids differ, because each has new ones. */
export const sameEnd = (one: Finding[], other: Finding[]) => {
  const names = new Set(one.map(nameOf));
  return other.length > 0 && other.every((finding) => names.has(nameOf(finding)));
};

/**
 * The steps that are still needed for a failure.
 *
 * The last one always is, because a journey ends where it fails. It leaves out half of the
 * others, then a quarter, down to one, and keeps what still `fails`. Every attempt is a
 * journey of its own, so it stops with the shortest so far when `open` says no.
 */
export async function shorten(
  steps: Step[],
  { fails, open }: { fails: (steps: Step[]) => Promise<boolean>; open: () => boolean },
): Promise<Step[]> {
  const last = steps.slice(-1);
  let kept = steps.slice(0, -1);
  for (let size = Math.ceil(kept.length / 2); size >= 1; size = Math.floor(size / 2))
    for (let from = kept.length - size; from >= 0; from -= size) {
      if (!open()) return [...kept, ...last];
      const rest = kept.toSpliced(from, size);
      if (await fails([...rest, ...last])) kept = rest;
    }
  return [...kept, ...last];
}
