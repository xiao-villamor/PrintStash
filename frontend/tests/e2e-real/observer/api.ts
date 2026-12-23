import { createHash } from "node:crypto";
import type { Stored, StoredModel } from "./judge.ts";
import type { Kept } from "./world.ts";

/** The view could not be read, for a reason that says nothing about the product. */
export class Unreachable extends Error {}
class SignedOut extends Unreachable {}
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
    throw new Unreachable(`${pathname} refused the observer: ${response.status}`);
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
};
type ApiModel = {
  id: number;
  name: string;
  description: string | null;
  tags: string[];
  collection_id: number | null;
  starred: boolean;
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
type ApiJob = { job_id: string; kind: string; state: string; error: string | null };

export type Work = { open: string[]; failed: { id: string; kind: string; error: string }[] };

/**
 * The public API, read as an administrator with a session of its own.
 *
 * `stored` reads the bytes of every file. A `quick` one takes those of a file that was read before
 * for the same, because the product never writes to a file again: a change has another id. Whoever
 * reads quickly must read everything once more in the end, or bytes that changed are never found.
 */
export async function connect(
  api: string,
  admin: { username: string; password: string },
  patienceMs = READ_TIMEOUT_MS,
) {
  const secrets = [admin.password];
  const finished = new Set<number>();
  const digests = new Map<number, string>();
  const signIn = async (): Promise<string> => {
    const login = await reach(`${api}/api/v1/auth/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(admin),
    });
    const { access_token: token }: { access_token: string } = await login.json();
    secrets.push(token);
    return token;
  };
  let session = signIn();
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
      files,
      kept,
      fileIds: model.files.map((file) => file.id),
      gcodes: model.files.filter(({ file_type: type }) => type === "gcode").length,
    };
  };

  const stored = async (quick = false): Promise<Stored> => {
    const [listed, trash, collections, trashedCollections, views] = await Promise.all([
      all<{ id: number }>("models"),
      all<{ id: number; name: string }>("models/trash"),
      json<ApiCollection[]>("collections"),
      json<{ name: string }[]>("collections/trash"),
      json<{ name: string }[]>("saved-views"),
    ]);
    const pathOf = (id: number): string => {
      const found = collections.find((collection) => collection.id === id);
      if (!found) throw new ReadFailed(`collection ${id} is used and not listed`);
      return found.parent_id === null ? found.name : `${pathOf(found.parent_id)}/${found.name}`;
    };
    const described = await Promise.all(
      collections.map(async ({ id, path, tags, has_readme: has }) => ({
        id,
        path: pathOf(id),
        address: path,
        tags,
        description: has
          ? ((await json<{ readme: string | null }>(`collections/${id}/readme`)).readme ?? "")
          : "",
      })),
    );
    return {
      models: await Promise.all(listed.map(({ id }) => modelOf(id, pathOf, quick))),
      trash: trash.map(({ id, name }) => ({ id, name })),
      collections: described,
      trashedCollections: trashedCollections.map(({ name }) => name),
      views: views.map(({ name }) => name),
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
