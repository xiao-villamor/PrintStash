import type { Discrepancy, Stored } from "./judge.ts";
import type { MultipartSet, Part } from "./sets.ts";
import { quote, say, short } from "./words.ts";
import type { World } from "./world.ts";

const partsOf = (nameOf: (id: number) => string, parts: Part[]) =>
  parts
    .map(
      ({ name, quantity, choices }) => `${quantity} ${name} (${choices.map(nameOf).join(" or ")})`,
    )
    .join(", ") || "nothing";

function wrongIn(
  expected: MultipartSet,
  found: MultipartSet,
  nameOf: (id: number) => string,
): Discrepancy[] {
  const read = (set: MultipartSet) => ({
    name: quote(set.name),
    description: quote(set.description),
    tags: say(set.tags),
    collection: quote(set.collection),
    favorite: String(set.favorite),
    parts: partsOf(nameOf, set.parts),
    cover: set.cover === null ? "none" : short(set.cover),
  });
  const [before, now] = [read(expected), read(found)];
  if (expected.cover === "new" && found.cover !== null) before.cover = now.cover;
  const fields = [
    "name",
    "description",
    "tags",
    "collection",
    "favorite",
    "parts",
    "cover",
  ] as const;
  return fields
    .filter((field) => before[field] !== now[field])
    .map((field) => ({
      kind: "field-changed",
      subject: `${field} of multipart set ${expected.name}`,
      expected: before[field],
      found: now[field],
    }));
}

type Named = { id: number | null; name: string };

/** The stored set that an expected one is, by identity where it is known, then by its name. */
export const twinOf = <Found extends Named>(one: Named, found: Found[], known: Named[]) =>
  found.find(({ id }) => id === one.id) ??
  found.find(({ id, name }) => name === one.name && !known.some((other) => other.id === id));

/** Everything the store has wrong about the multipart sets of a world. */
export function setsOf(world: World, stored: Stored): Discrepancy[] {
  const { sets: kept, trashedSets: trashed = [] } = world;
  const { sets: held, setTrash: buried = [] } = stored;
  if (!kept || !held) return [];
  const nameOf = (id: number) =>
    [...stored.models, ...stored.trash].find((model) => model.id === id)?.name ?? `Model ${id}`;
  const pairs = kept.map((expected) => ({ expected, found: twinOf(expected, held, kept) }));
  const paired = pairs.map(({ found }) => found);
  const isIn = (list: Named[], name: string) => list.some((one) => one.name === name);
  const finding = (kind: Discrepancy["kind"], name: string, expected: string, found: string) => ({
    kind,
    subject: `multipart set ${name}`,
    expected,
    found,
  });
  return [
    ...pairs.flatMap(({ expected, found }) =>
      found
        ? wrongIn(expected, found, nameOf)
        : [
            finding(
              "missing",
              expected.name,
              "in the Library",
              isIn(buried, expected.name) ? "in Trash" : "nowhere",
            ),
          ],
    ),
    ...held
      .filter((one) => !paired.includes(one))
      .map(({ name }) =>
        finding(
          isIn(kept, name) ? "duplicated" : isIn(trashed, name) ? "returned" : "unexpected",
          name,
          `${kept.length} multipart sets`,
          `${held.length} multipart sets`,
        ),
      ),
    ...trashed
      .filter((one) => !twinOf(one, buried, trashed) && !isIn(held, one.name))
      .map(({ name }) => finding("missing", name, "in Trash", "nowhere")),
    ...buried
      .filter((one) => !isIn(trashed, one.name) && !isIn(kept, one.name))
      .map(({ name }) => finding("unexpected", name, "not in Trash", "in Trash")),
  ];
}
