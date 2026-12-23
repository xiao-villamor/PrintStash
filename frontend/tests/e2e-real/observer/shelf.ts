import type { Discrepancy } from "./judge.ts";
import { quote } from "./words.ts";

/** Something with a name, whose identity is null until the observer has read it. */
export type Named = { id: number | null; name: string };
type Entry = { id: number; name: string };
type Buried = Entry & { collection: string | null };

/**
 * Which of `found` each of the `expected` is. An identity decides wherever it is known. A name
 * only finds something whose identity is unknown, and never what `others` are known to be.
 */
export function pairUp<Expected extends Named, Found extends Entry>(
  expected: Expected[],
  found: Found[],
  others: Named[] = [],
) {
  const left = new Set(found);
  const take = (isIt: (one: Found) => boolean) => {
    const one = [...left].find(isIt);
    if (one) left.delete(one);
    return one;
  };
  const isKnown = ({ id }: Entry) => [...expected, ...others].some((one) => one.id === id);
  const sure = expected.map((one) => take(({ id }) => id === one.id));
  const pairs = expected.map((one, at) => ({
    expected: one,
    found:
      sure[at] ??
      (one.id === null ? take((other) => other.name === one.name && !isKnown(other)) : undefined),
  }));
  return { pairs, extra: [...left] };
}

type Shelves<Expected extends Named, Found extends Entry> = {
  kept: Expected[];
  trashed: (Named & { collection: string | null })[];
  held: Found[];
  buried: Buried[];
};
/** How a kind of thing is called, and whether it has a place of its own that is still there. */
type Wording = {
  subject: (name: string) => string;
  counted: string;
  place: string;
  isLive: ((collection: string) => boolean) | null;
};

/**
 * What is wrong about where the things of one kind are: in the Library, in Trash, in both or
 * nowhere. `pairs` are those that are in the Library as they should.
 *
 * What is in Trash keeps its name and its collection, to which it goes back. The product names no
 * collection that is deleted too.
 */
export function compareShelves<Expected extends Named, Found extends Entry>(
  { kept, trashed, held, buried }: Shelves<Expected, Found>,
  { subject, counted, place, isLive }: Wording,
) {
  const live = pairUp(kept, held, trashed);
  const dead = pairUp(trashed, buried, kept);
  const returned = pairUp(trashed, live.extra, kept).pairs.flatMap(({ expected, found }) =>
    found ? [{ expected, found }] : [],
  );
  const lost = live.pairs.filter(({ found }) => !found).map(({ expected }) => expected);
  const moved = pairUp(lost, dead.extra);
  const isInTrash = (one: Expected) =>
    moved.pairs.some(({ expected, found }) => expected === one && found);
  const pairs = live.pairs.flatMap(({ expected, found }) => (found ? [{ expected, found }] : []));
  const finding = (
    kind: Discrepancy["kind"],
    about: string,
    expected: string,
    found: string,
  ): Discrepancy => ({ kind, subject: about, expected, found });
  const kindOf = (one: Found) => {
    if (returned.some(({ found }) => found === one)) return "returned";
    return pairs.some(({ expected }) => expected.name === one.name) ? "duplicated" : "unexpected";
  };
  const findings = [
    ...lost.map((one) =>
      finding("missing", subject(one.name), place, isInTrash(one) ? "in Trash" : "nowhere"),
    ),
    ...live.extra.map((one) =>
      finding(
        kindOf(one),
        subject(one.name),
        `${kept.length} ${counted}`,
        `${held.length} ${counted}`,
      ),
    ),
    ...dead.pairs.flatMap(({ expected, found }) => {
      const about = `deleted ${subject(expected.name)}`;
      if (!found)
        return returned.some((one) => one.expected === expected)
          ? []
          : [finding("missing", subject(expected.name), "in Trash", "nowhere")];
      const isAway =
        found.collection === null && expected.collection !== null && !isLive?.(expected.collection);
      return [
        ...(expected.name === found.name
          ? []
          : [
              finding("field-changed", `name of ${about}`, quote(expected.name), quote(found.name)),
            ]),
        ...(!isLive || isAway || expected.collection === found.collection
          ? []
          : [
              finding(
                "field-changed",
                `collection of ${about}`,
                quote(expected.collection),
                quote(found.collection),
              ),
            ]),
      ];
    }),
    ...moved.extra.map(({ name }) =>
      finding("unexpected", subject(name), "not in Trash", "in Trash"),
    ),
  ];
  return { pairs, findings };
}
