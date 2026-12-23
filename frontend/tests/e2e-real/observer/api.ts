import { createHash } from "node:crypto";
import type { ApiCollection, ApiDocument, ApiModel, ApiPermission, ApiSet } from "./api-types.ts";
import { doorsOf, personRead, type Pictured } from "./api-person.ts";
import type { Stored, StoredDocument, StoredModel, StoredSet } from "./judge.ts";
import { openSession, ReadFailed, roleRead, type Account, type Member } from "./session.ts";
import type { Grant, Kept } from "./world.ts";

const OPEN_JOB = new Set(["queued", "running", "interrupted"]);
const OPEN_DERIVATIVE = new Set(["pending", "queued", "running"]);
/** Jobs that only a schedule starts, so no check waits for them and no user causes them. */
export const MAINTENANCE = new Set([
  "backups.trash_gc",
  "identity.retention",
  "ingestion.inbox_retention",
  "ingestion.upload_recovery",
  "notifications.retention",
  "printing.energy_retention",
  "storage.inventory",
  "work.housekeeping",
]);
export const sha256 = (bytes: Uint8Array) => createHash("sha256").update(bytes).digest("hex");

type ApiJob = { job_id: string; kind: string; state: string; error: string | null };

export type Work = { open: string[]; failed: { id: string; kind: string; error: string }[] };

const IMAGES = /\/api\/v1\/documents\/(\d+)\/images\/(([0-9a-f]+)\.\w+)/g;

/**
 * The public API, read as an administrator with a session of its own, and as other `people`.
 *
 * `stored` reads the bytes of every file. A `quick` one takes those of a file that was read before
 * for the same, because the product never writes to a file again: a change has another id. Whoever
 * reads quickly must read everything once more in the end, or bytes that changed are never found.
 */
export async function connect(
  api: string,
  admin: Account,
  { patienceMs, people = [] }: { patienceMs?: number; people?: Member[] } = {},
) {
  const secrets: string[] = [];
  const finished = new Set<number>();
  const digests = new Map<number, string>();
  const { read, json, all } = await openSession(api, admin, {
    patienceMs,
    secrets,
    at: people.length + 1,
  });
  const members = await Promise.all(
    people.map(async (person, at) => ({
      name: person.username,
      session: await openSession(api, person, {
        patienceMs,
        secrets,
        at: at + 1,
        token: person.token,
      }),
    })),
  );

  const textOf = async (body: string): Promise<string> => {
    let text = body;
    for (const [address, id, name, digest] of body.matchAll(IMAGES)) {
      const image = await (await read(`documents/${id}/images/${name}`)).arrayBuffer();
      const isWhole = sha256(new Uint8Array(image)) === digest;
      text = text.replace(address, isWhole ? `image:${digest}` : `other bytes than ${digest}`);
    }
    return text;
  };

  const documentOf = async (
    { id, name, kind, collection_id: collection, model_id: model }: ApiDocument,
    pathOf: (id: number) => string,
  ): Promise<StoredDocument> => {
    const place = { id, name, collection: collection === null ? null : pathOf(collection), model };
    if (kind !== "markdown") {
      const file = await (await read(`documents/${id}/file`)).arrayBuffer();
      return { ...place, holds: "file", content: sha256(new Uint8Array(file)) };
    }
    const { body } = await json<{ body: string | null }>(`documents/${id}`);
    return { ...place, holds: "text", content: await textOf(body ?? "") };
  };

  const documentsOf = async (
    models: StoredModel[],
    pathOf: (id: number) => string,
  ): Promise<StoredDocument[]> => {
    const listed = await Promise.all([
      all<ApiDocument>("documents"),
      ...models.map(({ id }) => json<ApiDocument[]>(`documents?model_id=${id}`)),
    ]);
    return Promise.all(listed.flat().map((one) => documentOf(one, pathOf)));
  };

  const setOf = async (id: number, pathOf: (id: number) => string): Promise<StoredSet> => {
    const set = await json<ApiSet>(`multipart-models/${id}`);
    const cover = async () =>
      sha256(
        new Uint8Array(await (await read(`multipart-models/${id}/cover/content`)).arrayBuffer()),
      );
    return {
      id,
      name: set.name,
      description: set.description ?? "",
      tags: set.tags,
      collection: set.collection_id === null ? null : pathOf(set.collection_id),
      favorite: set.starred,
      cover: set.cover_image_uploaded ? await cover() : null,
      parts: set.parts.map(({ name, quantity, models }) => ({
        name,
        quantity,
        choices: models.map(({ id: model }) => model),
      })),
    };
  };

  const grantsIn = async (
    collections: { id: number; path: string }[],
  ): Promise<Map<string, Grant[]>> => {
    const grants = new Map<string, Grant[]>();
    const listed = await Promise.all(
      collections.map(async ({ id, path }) =>
        (await json<ApiPermission[]>(`collections/${id}/permissions`)).map((one) => ({
          name: one.username,
          grant: { collection: path, role: roleRead(one.role), deep: one.include_descendants },
        })),
      ),
    );
    for (const { name, grant } of listed.flat())
      grants.set(name, [...(grants.get(name) ?? []), grant]);
    return grants;
  };

  const bytesOf = async (path: string) =>
    sha256(new Uint8Array(await (await read(path)).arrayBuffer()));

  const coverOf = async (id: number): Promise<Pick<Pictured, "cover" | "picture">> => {
    const cover = await json<
      { kind: "automatic" } | { kind: "image"; filename: string } | { kind: "models" }
    >(`collections/${id}/cover`);
    if (cover.kind !== "image")
      return { cover: cover.kind === "automatic" ? null : cover.kind, picture: null };
    const picture = `collections/${id}/images/${cover.filename}`;
    return { cover: await bytesOf(picture), picture };
  };

  const digestOf = async (id: number, quick: boolean): Promise<string> => {
    const before = quick ? digests.get(id) : undefined;
    if (before !== undefined) return before;
    const body = await (await read(`files/${id}/download`)).arrayBuffer();
    const digest = sha256(new Uint8Array(body));
    digests.set(id, digest);
    return digest;
  };

  const modelOf = async (
    id: number,
    pathOf: (id: number) => string,
    quick: boolean,
  ): Promise<StoredModel> => {
    const model = await json<ApiModel>(`models/${id}`);
    const collection = model.collection_id === null ? null : pathOf(model.collection_id);
    const files = await Promise.all(
      model.files.map(async (file) => ({
        name: file.original_filename,
        sha256: await digestOf(file.id, quick),
      })),
    );
    const kept: Kept = {
      source: model.source_url ?? "",
      marks: model.files.map((file, at) => ({
        file: file.id,
        sha256: files[at].sha256,
        label: file.revision_label ?? "",
        status: file.revision_status ?? "",
        notes: file.revision_notes ?? "",
        tags: file.tags,
        recommended: file.is_recommended,
      })),
      trashedFiles: model.trashed_source_files.map((file) => ({
        name: file.original_filename,
        sha256: null,
      })),
    };
    return {
      id,
      name: model.name,
      description: model.description ?? "",
      tags: model.tags,
      collection,
      favorite: model.starred,
      cover: model.has_custom_cover ? await bytesOf(`models/${id}/cover/content`) : null,
      files,
      kept,
      fileIds: model.files.map((file) => file.id),
      gcodes: model.files.filter(({ file_type: type }) => type === "gcode").length,
    };
  };

  const stored = async (quick = false): Promise<Stored> => {
    const [listed, trash, collections, trashedCollections, views] = await Promise.all([
      all<{ id: number }>("models"),
      all<{ id: number; name: string; collection: string | null }>("models/trash"),
      json<ApiCollection[]>("collections"),
      json<{ name: string }[]>("collections/trash"),
      json<{ name: string }[]>("saved-views"),
    ]);
    const [documentTrash, composed, setTrash] = await Promise.all([
      json<ApiDocument[]>("documents/trash"),
      all<{ id: number }>("multipart-models"),
      all<{ id: number; name: string; collection: string | null }>("multipart-models/trash"),
    ]);
    const pathOf = (id: number): string => {
      const found = collections.find((collection) => collection.id === id);
      if (!found) throw new ReadFailed(`collection ${id} is used and not listed`);
      return found.parent_id === null ? found.name : `${pathOf(found.parent_id)}/${found.name}`;
    };
    const pictured: Pictured[] = await Promise.all(
      collections.map(async ({ id, path, tags, has_readme: has, has_custom_cover: covered }) => ({
        id,
        path: pathOf(id),
        address: path,
        tags,
        ...(covered ? await coverOf(id) : { cover: null, picture: null }),
        description: has
          ? ((await json<{ readme: string | null }>(`collections/${id}/readme`)).readme ?? "")
          : "",
      })),
    );
    const described = pictured.map(({ picture: _picture, ...one }) => one);
    const isLive = (id: number) => collections.some((collection) => collection.id === id);
    const models = await Promise.all(listed.map(({ id }) => modelOf(id, pathOf, quick)));
    const documents = await documentsOf(models, pathOf);
    const sets = await Promise.all(composed.map(({ id }) => setOf(id, pathOf)));
    const buried = (list: { id: number; name: string; collection: string | null }[]) =>
      list.map(({ id, name, collection }) => ({
        id,
        name,
        collection: described.find(({ address }) => address === collection)?.path ?? null,
      }));
    const buriedAll = {
      setTrash: buried(setTrash),
      trash: buried(trash),
      documentTrash: documentTrash.map(({ id, name, collection_id: at, model_id: model }) => ({
        id,
        name,
        collection: at === null || !isLive(at) ? null : pathOf(at),
        model,
      })),
    };
    const vault = { models, collections: pictured, documents, sets };
    const doors = doorsOf(vault, buriedAll);
    const grants = members.length ? await grantsIn(described) : new Map<string, Grant[]>();
    const persons = await Promise.all(
      members.map((one) => personRead(one, vault, doors, grants.get(one.name) ?? [])),
    );
    const fansOf = (id: number) =>
      persons.filter(({ favorites }) => favorites.includes(id)).map(({ name }) => name);
    const admirersOf = (id: number) =>
      persons
        .filter((person) => person.sets?.some((set) => set.id === id && set.starred))
        .map(({ name }) => name);
    return {
      ...buriedAll,
      collections: described,
      documents,
      models: models.map((model) => ({ ...model, fans: fansOf(model.id) })),
      sets: sets.map((set) => ({ ...set, fans: admirersOf(set.id) })),
      trashedCollections: trashedCollections.map(({ name }) => name),
      views: views.map(({ name }) => name),
      people: persons,
    };
  };

  const work = async (): Promise<Work> => {
    const jobs = await json<ApiJob[]>("jobs?include_system=true&terminal_limit=100");
    const failed = jobs
      .filter(({ state }) => state === "failed")
      .map(({ job_id: id, kind, error }) => ({ id, kind, error: error ?? "no reason" }));
    const open = jobs
      .filter(({ kind, state }) => OPEN_JOB.has(state) && !MAINTENANCE.has(kind))
      .map(({ kind }) => kind);
    return { open, failed };
  };

  const derived = async ({ models }: Stored): Promise<string[]> => {
    const files = models.flatMap(({ fileIds }) => fileIds).filter((id) => !finished.has(id));
    const outputs = files.map(async (id) => {
      const kinds = await json<{ kind: string; state: string }[]>(`files/${id}/derivatives`);
      const open = kinds.filter(({ state }) => OPEN_DERIVATIVE.has(state));
      if (kinds.length && !open.length) finished.add(id);
      return open.map(({ kind }) => `derived ${kind}`);
    });
    return (await Promise.all(outputs)).flat();
  };
  return { stored, work, derived, secrets, json };
}
