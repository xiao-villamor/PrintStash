import type { ApiCollection, ApiDocument, ApiSet } from "./api-types.ts";
import type {
  Stored,
  StoredCollection,
  StoredDocument,
  StoredModel,
  StoredPerson,
  StoredSet,
} from "./judge.ts";
import { roleRead, type Session } from "./session.ts";
import type { Grant, Role } from "./world.ts";

/** A collection, and where the image is served that somebody gave it as its cover. */
export type Pictured = StoredCollection & { cover: string | null; picture: string | null };

type Vault = {
  models: StoredModel[];
  collections: Pictured[];
  documents: StoredDocument[];
  sets: StoredSet[];
};
type Trash = Required<Pick<Stored, "trash" | "documentTrash" | "setTrash">>;

type Holder = "model" | "collection" | "document" | "set" | "trash";
/** An address that must not answer to somebody who is not shown the thing that it is of. */
type Door = { of: Holder; id: number; path: string; what: string };

const papersOf = (door: Pick<Door, "of" | "id">, paper: StoredDocument, what: string): Door[] => [
  { ...door, path: `documents/${paper.id}`, what },
  ...(paper.holds === "file"
    ? [{ ...door, path: `documents/${paper.id}/file`, what: `file of ${what}` }]
    : []),
];

/**
 * Every address of what the installation holds, for each thing that can be hidden from somebody.
 * What is in Trash has no address that answers, whoever asks.
 */
export function doorsOf(
  { models, collections, documents, sets }: Vault,
  { trash, documentTrash, setTrash }: Trash,
): Door[] {
  const buried = (kind: string, what: string, entries: { id: number; name: string }[]) =>
    entries.map(({ id, name }) => ({
      of: "trash" as const,
      id,
      path: `${kind}/${id}`,
      what: `deleted ${what} ${name}`,
    }));
  return [
    ...models.flatMap(({ id, name, cover, fileIds }): Door[] => {
      const door = { of: "model" as const, id };
      return [
        { ...door, path: `models/${id}`, what: `Model ${name}` },
        { ...door, path: `documents?model_id=${id}`, what: `documents of ${name}` },
        ...(cover
          ? [{ ...door, path: `models/${id}/cover/content`, what: `cover of ${name}` }]
          : []),
        ...fileIds.map((file, at) => ({
          ...door,
          path: `files/${file}/download`,
          what: `file ${at + 1} of ${name}`,
        })),
        ...documents
          .filter(({ model }) => model === id)
          .flatMap((one) => papersOf(door, one, `document ${one.name} of ${name}`)),
      ];
    }),
    ...collections.flatMap(({ id, path, picture }): Door[] => {
      const door = { of: "collection" as const, id };
      return [
        { ...door, path: `collections/${id}/readme`, what: `collection ${path}` },
        ...(picture ? [{ ...door, path: picture, what: `cover of collection ${path}` }] : []),
      ];
    }),
    ...documents
      .filter(({ model }) => model === null)
      .flatMap((one) => papersOf({ of: "document", id: one.id }, one, `document ${one.name}`)),
    ...sets.flatMap(({ id, name, cover }): Door[] => {
      const [door, path] = [{ of: "set" as const, id }, `multipart-models/${id}`];
      return [
        { ...door, path, what: `multipart set ${name}` },
        ...(cover
          ? [{ ...door, path: `${path}/cover/content`, what: `cover of multipart set ${name}` }]
          : []),
      ];
    }),
    ...buried("models", "Model", trash),
    ...buried("documents", "document", documentTrash),
    ...buried("multipart-models", "multipart set", setTrash),
  ];
}

type Ranked = { effective_role: string | null };
const roleOf = ({ effective_role: role }: Ranked): Role | null =>
  role === null ? null : roleRead(role);
const named = (entries: { id: number; name: string }[]) =>
  entries.map(({ id, name }) => ({ id, name }));
const given = (entries: (Ranked & { id: number; name: string })[]) =>
  entries.map((one) => ({ id: one.id, name: one.name, role: roleOf(one) }));

/**
 * What somebody gets from the public API with a session of their own: every list, whatever of
 * what is listed does not open, and whatever of what is not listed answers all the same.
 *
 * A multipart set that is listed is opened, because it names Models that may be hidden. The name
 * of a part is text of the set itself, so it tells nothing of a Model, even when it was taken
 * from one.
 */
export async function personRead(
  { name, session }: { name: string; session: Session },
  { models }: Pick<Vault, "models">,
  doors: Door[],
  grants: Grant[],
): Promise<StoredPerson> {
  const [mine, places, papers, sums] = await Promise.all([
    session.all<Ranked & { id: number; name: string; starred: boolean }>("models"),
    session.json<(ApiCollection & Ranked)[]>("collections"),
    session.all<ApiDocument & Ranked>("documents"),
    session.all<ApiSet>("multipart-models"),
  ]);
  const [trash, trashedCollections, documentTrash, setTrash, views] = await Promise.all([
    session.all<{ id: number; name: string }>("models/trash"),
    session.json<{ name: string }[]>("collections/trash"),
    session.json<ApiDocument[]>("documents/trash"),
    session.all<{ id: number; name: string }>("multipart-models/trash"),
    session.json<{ name: string }[]>("saved-views"),
  ]);
  const listed = { model: mine, collection: places, document: papers, set: sums, trash: [] };
  const isHidden = (of: Holder, id: number) => !listed[of].some((one) => one.id === id);
  const hidden = models.filter(({ id }) => isHidden("model", id));
  const opened = await Promise.all(
    sums.map(async ({ id, name: set }) => {
      const answer = await session.opened(`multipart-models/${id}`);
      if (!answer) return { closed: [id], told: [] };
      const { parts }: ApiSet = await answer.json();
      const members = parts.flatMap((part) => part.models);
      const told = hidden
        .filter((model) => members.some((one) => one.id === model.id && one.name !== null))
        .map(({ name: model }) => `Model ${model} in multipart set ${set}`);
      return { closed: [], told };
    }),
  );
  const tried = await Promise.all(
    doors
      .filter(({ of, id }) => isHidden(of, id))
      .map(async ({ path, what }) => {
        const answer = await session.opened(path);
        await answer?.body?.cancel();
        return answer ? [what] : [];
      }),
  );
  return {
    name,
    grants,
    models: given(mine),
    favorites: mine.filter(({ starred }) => starred).map(({ id }) => id),
    trash: named(trash),
    collections: given(places),
    trashedCollections: trashedCollections.map((one) => one.name),
    documents: given(papers),
    documentTrash: named(documentTrash),
    views: views.map((one) => one.name),
    sets: given(sums).map((set, at) => ({ ...set, starred: sums[at].starred })),
    setTrash: named(setTrash),
    closedSets: opened.flatMap(({ closed }) => closed),
    reached: [...tried.flat(), ...opened.flatMap(({ told }) => told)],
  };
}
