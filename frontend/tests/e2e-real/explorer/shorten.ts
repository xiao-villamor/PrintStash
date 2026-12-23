import type { Finding } from "./journey.ts";
import type { Step } from "./offers.ts";

const LISTED = new Set<Finding["kind"]>(["page-disagrees", "reload-disagrees"]);
const withoutIds = (text: string) => text.replaceAll(/\d+/g, "#");

function wrongIn({ kind, expected, found }: Finding): string {
  if (kind === "step-impossible") return withoutIds(found.split(" - ").slice(0, 2).join());
  if (!LISTED.has(kind)) return withoutIds(found);
  if (/^\d+$/.test(expected) && /^\d+$/.test(found))
    return String(Number(found) - Number(expected));
  const [wanted, shown] = [expected.split(", "), found.split(", ")];
  const absent = wanted.filter((entry) => entry !== "nothing" && !shown.includes(entry));
  const extra = shown.filter((entry) => entry !== "nothing" && !wanted.includes(entry));
  return JSON.stringify([absent.toSorted(), extra.toSorted()]);
}

const nameOf = (finding: Finding) =>
  `${finding.kind} ${withoutIds(finding.subject)} ${wrongIn(finding)}`;

/**
 * Whether two journeys ended in the same failure.
 *
 * The first finding is the gravest, so the other journey must have it too, with the same thing
 * wrong. It may lack some of its consequences and may add none. A list is compared by the
 * entries it has or lacks, because fewer steps leave less in it. Ids differ, because each
 * journey has new ones.
 */
export const sameEnd = (one: Finding[], other: Finding[]): boolean => {
  const [gravest, ...rest] = one.map(nameOf);
  const names = other.map(nameOf);
  return names.includes(gravest) && names.every((name) => name === gravest || rest.includes(name));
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
