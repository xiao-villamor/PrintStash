import type { Discrepancy, Stored, StoredDocument, StoredModel } from "./judge.ts";
import { compareShelves, pairUp } from "./shelf.ts";
import { quote, short } from "./words.ts";
import type { Doc, Filed, Model, Papers, World } from "./world.ts";

type Held = Required<Pick<Stored, "documents" | "documentTrash">>;

function changesOf(about: string, expected: Filed, found: StoredDocument): Discrepancy[] {
  const changed = (field: string, before: string, now: string): Discrepancy[] =>
    before === now
      ? []
      : [{ kind: "field-changed", subject: `${field} of ${about}`, expected: before, found: now }];
  const isSame =
    expected.holds === "unknown" ||
    (expected.content === found.content && expected.holds === found.holds);
  const isFile = expected.holds === "file";
  const read = ({ holds, content }: Pick<Doc, "holds" | "content">) =>
    holds === "file" ? short(content) : quote(content);
  return [
    ...changed("name", quote(expected.name), quote(found.name)),
    ...(isSame
      ? []
      : [
          {
            kind: isFile ? ("bytes-changed" as const) : ("field-changed" as const),
            subject: `${expected.holds} of ${about}`,
            expected: read(expected),
            found: read(found),
          },
        ]),
    ...(found.model === null
      ? changed("collection", quote(expected.collection), quote(found.collection))
      : []),
  ];
}

function papersOf(
  owner: { name: string; id: number } | null,
  { kept, trashed }: { kept: Filed[]; trashed: Filed[] },
  { documents, documentTrash }: Held,
  collections: Stored["collections"],
): Discrepancy[] {
  const isHere = ({ model }: { model: number | null }) => model === (owner?.id ?? null);
  const subject = (name: string) =>
    owner ? `document ${name} of ${owner.name}` : `document ${name}`;
  const { pairs, findings } = compareShelves(
    { kept, trashed, held: documents.filter(isHere), buried: documentTrash.filter(isHere) },
    {
      subject,
      counted: "documents",
      place: "in its place",
      isLive: owner ? null : (at) => collections.some(({ path }) => path === at),
    },
  );
  return [
    ...pairs.flatMap(({ expected, found }) => changesOf(subject(expected.name), expected, found)),
    ...findings,
  ];
}

/** Everything the store has wrong about documents, given which Model of a world is which. */
export function documentsOf(
  world: World,
  stored: Stored,
  models: { expected: Model; found: StoredModel }[],
): Discrepancy[] {
  const { documents, documentTrash = [], collections } = stored;
  if (!documents || !world.documents) return [];
  const held = { documents, documentTrash };
  const loose = { kept: world.documents, trashed: world.trashedDocuments ?? [] };
  const filed = (one: Doc): Filed => ({ ...one, collection: null });
  return [
    ...papersOf(null, loose, held, collections),
    ...models.flatMap(({ expected, found }) => {
      if (!expected.papers) return [];
      const { kept, trashed } = expected.papers;
      const papers = { kept: kept.map(filed), trashed: trashed.map(filed) };
      return papersOf({ name: expected.name, id: found.id }, papers, held, collections);
    }),
  ];
}

const written = ({ id, name, holds, content }: StoredDocument): Doc => ({
  id,
  name,
  holds,
  content,
});

function buriedIn<Entry extends { id: number; name: string }>(
  { kept, trashed }: Papers,
  documents: StoredDocument[],
  entries: Entry[],
) {
  const { pairs } = pairUp([...trashed, ...kept], entries, []);
  const isHeld = (one: Doc) => documents.some(({ id }) => id === one.id);
  return entries.map((entry): Doc & { entry: Entry } => {
    const before = pairs.find(({ expected, found }) => found === entry && !isHeld(expected));
    const { holds, content } = before?.expected ?? { holds: "unknown" as const, content: "" };
    return { id: entry.id, name: entry.name, holds, content, entry };
  });
}

/** The documents of a Model as they are stored, with what is known of those in Trash. */
export function papersIn(
  before: Model | undefined,
  id: number,
  { documents, documentTrash = [] }: Stored,
): Papers | undefined {
  if (!documents) return undefined;
  const isHere = ({ model }: { model: number | null }) => model === id;
  const known = before?.papers ?? { kept: [], trashed: [] };
  return {
    kept: documents.filter(isHere).map(written),
    trashed: buriedIn(known, documents, documentTrash.filter(isHere)).map(
      ({ entry: _entry, ...paper }) => paper,
    ),
  };
}

/**
 * The documents without a Model as they are stored, with what is known of those in Trash. One
 * whose collection is deleted too is remembered there, because it goes back with it.
 */
export function filedIn(world: World, { documents, documentTrash = [], collections }: Stored) {
  if (!documents) return {};
  const isLoose = ({ model }: { model: number | null }) => model === null;
  const trashed = world.trashedDocuments ?? [];
  const known = { kept: world.documents ?? [], trashed };
  const isLive = (at: string | null) => collections.some(({ path }) => path === at);
  return {
    documents: documents
      .filter(isLoose)
      .map((one): Filed => ({ ...written(one), collection: one.collection })),
    trashedDocuments: buriedIn(known, documents, documentTrash.filter(isLoose)).map(
      ({ entry, ...paper }): Filed => {
        const before = trashed.find(({ id }) => id === entry.id)?.collection ?? null;
        const isAway = entry.collection === null && before !== null && !isLive(before);
        return { ...paper, collection: isAway ? before : entry.collection };
      },
    ),
  };
}
