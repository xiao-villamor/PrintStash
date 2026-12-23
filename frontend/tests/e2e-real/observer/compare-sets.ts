import type { Discrepancy, Stored } from "./judge.ts";
import type { MultipartSet, Part } from "./sets.ts";
import { compareShelves } from "./shelf.ts";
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

/** Everything the store has wrong about the multipart sets of a world. */
export function setsOf(world: World, stored: Stored): Discrepancy[] {
  const { sets: kept, trashedSets: trashed = [] } = world;
  const { sets: held = [], setTrash: buried = [] } = stored;
  if (!kept) return [];
  const models = [...stored.models, ...stored.trash];
  const nameOf = (id: number) => {
    const name = models.find((model) => model.id === id)?.name ?? `Model ${id}`;
    const isShared = models.filter((model) => model.name === name).length > 1;
    return isShared ? `${name} /models/${id}` : name;
  };
  const { pairs, findings } = compareShelves(
    { kept, trashed, held, buried },
    {
      subject: (name) => `multipart set ${name}`,
      counted: "multipart sets",
      place: "in the Library",
      isLive: (at) => stored.collections.some(({ path }) => path === at),
    },
  );
  return [...pairs.flatMap(({ expected, found }) => wrongIn(expected, found, nameOf)), ...findings];
}
