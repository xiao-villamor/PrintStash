import { createHash } from "node:crypto";
import type { Stored, StoredDocument, StoredModel, StoredPerson, StoredSet } from "./judge.ts";
import type { Grant, Kept, Role } from "./world.ts";

/** The view could not be read, for a reason that says nothing about the product. */
export class Unreachable extends Error {}
class SignedOut extends Unreachable {}
class NotAllowed extends Unreachable {}
/** The product is running and what it returned cannot be right. */
export class ReadFailed extends Error {}
/** The product answered a read with an error. */
export class ErrorAnswered extends ReadFailed {
  readonly status: number;
  constructor(pathname: string, status: number) {
    super(`${pathname} answered ${status}`);
    this.status = status;
  }
}

const PAGE = 200;
const READ_TIMEOUT_MS = 15_000;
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
const NOT_ALLOWED = new Set([403, 429]);
const COMPUTERS = "192.0.2";

export const sha256 = (bytes: Uint8Array) => createHash("sha256").update(bytes).digest("hex");

/**
 * Fetch from a service. A read that is not answered in time is asked for once more, because a
 * busy machine explains one. A service that does not answer then either is unreachable.
 */
export async function reach(
  url: string,
  init: RequestInit = {},
  patienceMs = READ_TIMEOUT_MS,
): Promise<Response> {
  const { pathname } = new URL(url);
  const ask = () => fetch(url, { ...init, signal: AbortSignal.timeout(patienceMs) });
  const askAgain = (error: Error) => {
    if (error.name !== "TimeoutError" || init.method) throw error;
    return ask();
  };
  let response: Response;
  try {
    response = await ask().catch(askAgain);
  } catch (error) {
    throw new Unreachable(`${pathname} did not answer`, { cause: error });
  }
  if (response.status === 401) throw new SignedOut(`${pathname} refused the observer: 401`);
  if (NOT_ALLOWED.has(response.status))
    throw new NotAllowed(`${pathname} refused the observer: ${response.status}`);
  if (!response.ok) throw new ErrorAnswered(pathname, response.status);
  return response;
}

type ApiCollection = {
  id: number;
  name: string;
  path: string;
  parent_id: number | null;
  tags: string[];
  has_readme: boolean;
  has_custom_cover: boolean;
};
type ApiModel = {
  id: number;
  name: string;
  description: string | null;
  tags: string[];
  collection_id: number | null;
  starred: boolean;
  has_custom_cover: boolean;
  source_url: string | null;
  files: {
    id: number;
    original_filename: string;
    file_type: string;
    tags: string[];
    revision_label: string | null;
    revision_status: string | null;
    revision_notes: string | null;
    is_recommended: boolean;
  }[];
  trashed_source_files: { original_filename: string }[];
};
type ApiDocument = {
  id: number;
  name: string;
  kind: string;
  collection_id: number | null;
  model_id: number | null;
  filename: string | null;
};
type ApiSet = {
  id: number;
  name: string;
  description: string | null;
  collection_id: number | null;
  tags: string[];
  starred: boolean;
  effective_role: Role | null;
  cover_image_uploaded: boolean;
  parts: { name: string; quantity: number; models: { id: number; name: string | null }[] }[];
};
type ApiPermission = { username: string; role: Role; include_descendants: boolean };
type ApiJob = { job_id: string; kind: string; state: string; error: string | null };

export type Work = { open: string[]; failed: { id: string; kind: string; error: string }[] };

type Account = { username: string; password: string };

/**
 * What a client adds to a request to come from a computer of its own, given its number. The
 * product counts sign-ins by address, and its users do not all sit at the one of the browser.
 */
export const fromComputer = (number: number) => ({ "X-Forwarded-For": `${COMPUTERS}.${number}` });

/** Somebody with an account, and the session they have already. */
export type Member = Account & { token: string };

const IMAGES = /\/api\/v1\/documents\/(\d+)\/images\/(([0-9a-f]+)\.\w+)/g;

type Keeping = { patienceMs: number; secrets: string[] };

async function openSession(
  api: string,
  { username, password }: Account,
  { patienceMs, secrets, at, token: held }: Keeping & { at: number; token?: string },
) {
  secrets.push(password);
  const signIn = async (): Promise<string> => {
    const login = await reach(`${api}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...fromComputer(at) },
      body: JSON.stringify({ username, password }),
    });
    const { access_token: token }: { access_token: string } = await login.json();
    secrets.push(token);
    return token;
  };
  if (held) secrets.push(held);
  let session = held ? Promise.resolve(held) : signIn();
  await session;
  const read = async (path: string) => {
    const used = session;
    const ask = async (token: string) =>
      reach(`${api}/api/v1/${path}`, { headers: { Authorization: `Bearer ${token}` } }, patienceMs);
    try {
      return await ask(await used);
    } catch (error) {
      if (!(error instanceof SignedOut)) throw error;
      if (session === used) session = signIn();
      return ask(await session);
    }
  };
  const json = async <T>(path: string): Promise<T> => (await read(path)).json();
  const all = async <T>(path: string): Promise<T[]> => {
    const entries: T[] = [];
    for (;;) {
      const page = await json<T[]>(`${path}?limit=${PAGE}&offset=${entries.length}`);
      entries.push(...page);
      if (page.length < PAGE) return entries;
    }
  };

  const isOpen = async (path: string): Promise<boolean> => {
    try {
      await (await read(path)).body?.cancel();
      return true;
    } catch (error) {
      if (error instanceof NotAllowed || error instanceof ErrorAnswered) return false;
      throw error;
    }
  };
  return { read, json, all, isOpen };
}

/** The public API, read as an administrator with a session of its own, and as other `people`. */
export async function connect(
  api: string,
  admin: Account,
  { patienceMs = READ_TIMEOUT_MS, people = [] }: { patienceMs?: number; people?: Member[] } = {},
) {
  const secrets: string[] = [];
  const finished = new Set<number>();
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

  type Vault = Pick<Stored, "models" | "collections"> & {
    documents: StoredDocument[];
    sets: StoredSet[];
  };

  const personOf = async (
    { name, session }: (typeof members)[number],
    { models, collections, documents, sets }: Vault,
    grants: Map<string, Grant[]>,
  ): Promise<StoredPerson> => {
    const [mine, trash, places, trashedCollections, views, papers, sums] = await Promise.all([
      session.all<{ id: number; name: string; effective_role: Role | null; starred: boolean }>(
        "models",
      ),
      session.all<{ id: number; name: string }>("models/trash"),
      session.json<(ApiCollection & { effective_role: Role | null })[]>("collections"),
      session.json<{ name: string }[]>("collections/trash"),
      session.json<{ name: string }[]>("saved-views"),
      session.all<ApiDocument & { effective_role: Role | null }>("documents"),
      session.all<ApiSet>("multipart-models"),
    ]);
    const isHidden = (list: { id: number }[]) => (one: { id: number }) =>
      !list.some(({ id }) => id === one.id);
    const hidden = models.filter(isHidden(mine));
    const doors = [
      ...hidden.flatMap(({ id, name: model, fileIds }) => [
        { path: `models/${id}`, what: `Model ${model}` },
        { path: `documents?model_id=${id}`, what: `documents of ${model}` },
        ...fileIds.slice(0, 1).map((file) => ({
          path: `files/${file}/download`,
          what: `file of ${model}`,
        })),
      ]),
      ...collections
        .filter(isHidden(places))
        .map(({ id, path }) => ({ path: `collections/${id}/readme`, what: `collection ${path}` })),
      ...documents
        .filter((one) => one.model === null && isHidden(papers)(one))
        .map(({ id, name: title }) => ({ path: `documents/${id}`, what: `document ${title}` })),
      ...sets.filter(isHidden(sums)).map(({ id, name: set }) => ({
        path: `multipart-models/${id}`,
        what: `multipart set ${set}`,
      })),
    ];
    const told = await Promise.all(
      sums.map(async ({ id, name: set }) => {
        if (!(await session.isOpen(`multipart-models/${id}`))) return [];
        const { parts } = await session.json<ApiSet>(`multipart-models/${id}`);
        const members = parts.flatMap((part) => part.models);
        return hidden
          .filter((model) => members.some((one) => one.id === model.id && one.name !== null))
          .map(({ name: model }) => `Model ${model} in multipart set ${set}`);
      }),
    );
    const tried = await Promise.all(
      doors.map(async ({ path, what }) => ((await session.isOpen(path)) ? [what] : [])),
    );
    return {
      name,
      grants: grants.get(name) ?? [],
      models: mine.map((one) => ({ id: one.id, name: one.name, role: one.effective_role })),
      favorites: mine.filter(({ starred }) => starred).map(({ id }) => id),
      trash: trash.map(({ id, name: model }) => ({ id, name: model })),
      collections: places.map((one) => ({ id: one.id, name: one.name, role: one.effective_role })),
      trashedCollections: trashedCollections.map((one) => one.name),
      documents: papers.map((one) => ({ id: one.id, name: one.name, role: one.effective_role })),
      views: views.map((one) => one.name),
      sets: sums.map(({ id, name: set, effective_role: role, starred }) => ({
        id,
        name: set,
        role,
        starred,
      })),
      reached: [...tried.flat(), ...told.flat()],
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
          grant: { collection: path, role: one.role, deep: one.include_descendants },
        })),
      ),
    );
    for (const { name, grant } of listed.flat())
      grants.set(name, [...(grants.get(name) ?? []), grant]);
    return grants;
  };

  const bytesOf = async (path: string) =>
    sha256(new Uint8Array(await (await read(path)).arrayBuffer()));

  const coverOf = async (id: number): Promise<string | null> => {
    const cover = await json<
      { kind: "automatic" } | { kind: "image"; filename: string } | { kind: "models" }
    >(`collections/${id}/cover`);
    if (cover.kind !== "image") return cover.kind === "automatic" ? null : cover.kind;
    return bytesOf(`collections/${id}/images/${cover.filename}`);
  };

  const modelOf = async (id: number, pathOf: (id: number) => string): Promise<StoredModel> => {
    const model = await json<ApiModel>(`models/${id}`);
    const collection = model.collection_id === null ? null : pathOf(model.collection_id);
    const files = await Promise.all(
      model.files.map(async (file) => {
        const body = await (await read(`files/${file.id}/download`)).arrayBuffer();
        return { name: file.original_filename, sha256: sha256(new Uint8Array(body)) };
      }),
    );
    const kept: Kept = {
      source: model.source_url ?? "",
      marks: model.files.map((file, at) => ({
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

  const stored = async (): Promise<Stored> => {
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
    const described = await Promise.all(
      collections.map(async ({ id, path, tags, has_readme: has, has_custom_cover: covered }) => ({
        id,
        path: pathOf(id),
        address: path,
        tags,
        cover: covered ? await coverOf(id) : null,
        description: has
          ? ((await json<{ readme: string | null }>(`collections/${id}/readme`)).readme ?? "")
          : "",
      })),
    );
    const isLive = (id: number) => collections.some((collection) => collection.id === id);
    const models = await Promise.all(listed.map(({ id }) => modelOf(id, pathOf)));
    const documents = await documentsOf(models, pathOf);
    const sets = await Promise.all(composed.map(({ id }) => setOf(id, pathOf)));
    const vault = { models, collections: described, documents, sets };
    const grants = members.length ? await grantsIn(described) : new Map<string, Grant[]>();
    const persons = await Promise.all(members.map((member) => personOf(member, vault, grants)));
    const fansOf = (id: number) =>
      persons.filter(({ favorites }) => favorites.includes(id)).map(({ name }) => name);
    const admirersOf = (id: number) =>
      persons
        .filter((person) => person.sets?.some((set) => set.id === id && set.starred))
        .map(({ name }) => name);
    const buried = (list: { id: number; name: string; collection: string | null }[]) =>
      list.map(({ id, name, collection }) => ({
        id,
        name,
        collection: described.find(({ address }) => address === collection)?.path ?? null,
      }));
    return {
      ...vault,
      models: models.map((model) => ({ ...model, fans: fansOf(model.id) })),
      sets: sets.map((set) => ({ ...set, fans: admirersOf(set.id) })),
      setTrash: buried(setTrash),
      trash: buried(trash),
      trashedCollections: trashedCollections.map(({ name }) => name),
      documentTrash: documentTrash.map(({ id, name, collection_id: at, model_id: model }) => ({
        id,
        name,
        collection: at === null || !isLive(at) ? null : pathOf(at),
        model,
      })),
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
  return { stored, work, derived, secrets };
}
