import {
  hashKey,
  type InfiniteData,
  type Query,
  type QueryClient,
  type QueryKey,
} from "@tanstack/react-query";
import { isSameEditingBase } from "@/lib/api/editing";
import { isUnknownOutcome } from "@/lib/errors";
import { queryClient, queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import type { EditingBase } from "@/types/editing";
import type { OutlinerEntryPage, OutlinerParams } from "@/types/outliner";

const READS = {
  models: queryKeys.models,
  multipartModels: queryKeys.multipartModels,
  collections: queryKeys.collections,
  tags: queryKeys.tags,
  vaultStats: queryKeys.vaultStats,
  trash: queryKeys.trash,
  documents: queryKeys.documents,
  outliner: queryKeys.outliner,
} as const satisfies Record<string, QueryKey>;
type LibraryRead = keyof typeof READS;
// SAFETY: `READS` is a literal in this module, so its keys are exactly the reads.
const LIBRARY_READS = Object.keys(READS) as LibraryRead[];

type Reread = "refresh" | "mark" | "corrected" | "keep" | "restart";
type Rereads = Record<Exclude<LibraryRead, "outliner">, Reread> & {
  outliner: Reread | "entry";
};

const EVERYTHING = {
  models: "refresh",
  multipartModels: "refresh",
  collections: "refresh",
  tags: "refresh",
  vaultStats: "refresh",
  trash: "refresh",
  documents: "refresh",
  outliner: "refresh",
} as const satisfies Rereads;

const REREADS = {
  entry: { ...EVERYTHING, trash: "keep", documents: "keep", outliner: "entry" },
  favorite: {
    models: "corrected",
    multipartModels: "corrected",
    collections: "keep",
    tags: "keep",
    vaultStats: "keep",
    trash: "keep",
    documents: "keep",
    outliner: "entry",
  },
  source: {
    models: "corrected",
    multipartModels: "keep",
    collections: "keep",
    tags: "keep",
    vaultStats: "keep",
    trash: "keep",
    documents: "keep",
    outliner: "entry",
  },
  membership: EVERYTHING,
  trash: { ...EVERYTHING, trash: "corrected" },
  selection: {
    ...EVERYTHING,
    models: "mark",
    multipartModels: "mark",
    collections: "mark",
    tags: "mark",
  },
  unconfirmed: { ...EVERYTHING, trash: "mark" },
  ingest: { ...EVERYTHING, trash: "keep" },
  tags: { ...EVERYTHING, trash: "keep", documents: "keep", outliner: "restart" },
  collections: { ...EVERYTHING, outliner: "restart" },
  collectionMove: { ...EVERYTHING, trash: "keep" },
  collectionReadme: {
    models: "keep",
    multipartModels: "keep",
    collections: "refresh",
    tags: "keep",
    vaultStats: "keep",
    trash: "keep",
    documents: "keep",
    outliner: "keep",
  },
  documents: {
    models: "keep",
    multipartModels: "mark",
    collections: "refresh",
    tags: "keep",
    vaultStats: "keep",
    trash: "keep",
    documents: "corrected",
    outliner: "refresh",
  },
} as const satisfies Record<string, Rereads>;

type EntryKind = "model" | "multipart";
const DETAIL = {
  model: queryKeys.model,
  multipart: queryKeys.multipartModel,
} as const satisfies Record<EntryKind, (id: number) => QueryKey>;
interface EntryFacts extends EditingBase {
  name: string;
  collection_id: number | null;
  member_model_ids?: readonly number[];
}

/**
 * What a write did to the library. `REREADS` says, for each kind, what happens
 * to every maintained read, so a new kind or a new read does not compile until
 * each has an answer, the Library tree included:
 *
 * - `refresh`: read again what is on screen; the rest is stale until shown.
 * - `mark`: stale, but in this tab the view that issued the write reads it itself.
 * - `corrected`: the writer already changed this tab's copy; other tabs read again.
 * - `restart`: discard the loaded pages and start from the first one. Other tabs
 *   read their loaded pages again instead, and keep their place.
 * - `entry`: only the tree levels this one entry's change can reach.
 *
 * `gone` names a deleted Model, whose own page must not be asked for again.
 * `source` is an edit of a Model's origin: it moves the Model's version from
 * `from` to `base` and nothing else the library lists.
 */
export type LibraryChange =
  | {
      kind: "entry";
      entry: EntryKind;
      id: number;
      before: EntryFacts | undefined;
      after: EntryFacts;
    }
  | { kind: "source"; id: number; from: EditingBase; base: EditingBase }
  | { kind: "membership"; gone?: number }
  | { kind: Exclude<keyof typeof REREADS, "entry" | "source" | "membership"> };

type TreeReach =
  | { extent: "all" }
  | { extent: "filtered" }
  | { extent: "folder"; folder: number | null }
  | { extent: "row"; from: EditingBase; base: EditingBase };

type EntryNotice = { kind: "entry" | "source"; entry: EntryKind; id: number; reach: TreeReach };
type LibraryNotice =
  | EntryNotice
  | { kind: "membership"; gone?: number; reach: TreeReach }
  | { kind: Exclude<LibraryChange["kind"], EntryNotice["kind"] | "membership">; reach: TreeReach };

function versionOf({ edit_epoch, edit_version }: EditingBase): EditingBase {
  return { edit_epoch, edit_version };
}

function isEntryNotice(notice: LibraryNotice): notice is EntryNotice {
  return notice.kind === "entry" || notice.kind === "source";
}

function treeReach(before: EntryFacts | undefined, after: EntryFacts): TreeReach {
  if (
    before === undefined ||
    before.collection_id !== after.collection_id ||
    hashKey([before.member_model_ids]) !== hashKey([after.member_model_ids])
  )
    return { extent: "all" };
  if (before.name !== after.name) return { extent: "folder", folder: after.collection_id };
  return { extent: "row", from: versionOf(before), base: versionOf(after) };
}

function describe(change: LibraryChange): LibraryNotice {
  switch (change.kind) {
    case "entry":
      return {
        kind: "entry",
        entry: change.entry,
        id: change.id,
        reach: treeReach(change.before, change.after),
      };
    case "source":
      return {
        kind: "source",
        entry: "model",
        id: change.id,
        reach: { extent: "row", from: versionOf(change.from), base: versionOf(change.base) },
      };
    case "membership":
      return { ...change, reach: { extent: "all" } };
    case "favorite":
      return { kind: "favorite", reach: { extent: "filtered" } };
    default:
      return { kind: change.kind, reach: { extent: "all" } };
  }
}

function isAnotherEntry(query: Query, read: LibraryRead, notice: LibraryNotice): boolean {
  const [, page] = query.queryKey;
  if (isEntryNotice(notice))
    return (
      read === (notice.entry === "model" ? "models" : "multipartModels") &&
      Number.isInteger(page) &&
      page !== notice.id
    );
  return (
    notice.kind === "membership" &&
    notice.gone !== undefined &&
    read === "models" &&
    Number.isInteger(page) &&
    page !== notice.gone
  );
}

function treeScope(query: Query): OutlinerParams | undefined {
  // SAFETY: every key under ["outliner"] that has a third element is built from
  // the tree level's own params (`queryKeys` and `useOutlinerSearch`).
  return query.queryKey[2] as OutlinerParams | undefined;
}

function isNarrowed(scope: OutlinerParams): boolean {
  const {
    view: _view,
    cursor: _cursor,
    parent_id: _parent,
    collection_id: _collection,
    reveal_id: _reveal,
    q: _q,
    ...filters
  } = scope;
  return Object.values(filters).some(
    (value) => value !== undefined && !(Array.isArray(value) && value.length === 0),
  );
}

function isRestoration(query: Query): boolean {
  return query.queryKey[1] === queryKeys.outlinerRestore[1];
}

function treeLevel(query: Query): InfiniteData<OutlinerEntryPage> | undefined {
  if (!["entries", "search"].includes(String(query.queryKey[1]))) return undefined;
  // SAFETY: both kinds of tree level hold pages of entries under these keys.
  return query.state.data as InfiniteData<OutlinerEntryPage> | undefined;
}

type TreeRow = OutlinerEntryPage["items"][number];
function isRowOf({ entry, id }: EntryNotice) {
  return (row: TreeRow) => row.kind === entry && row.id === id;
}

function reaches(query: Query, notice: LibraryNotice): boolean {
  const { reach } = notice;
  if (reach.extent === "all") return true;
  const scope = treeScope(query);
  if (!scope || isNarrowed(scope) || query.state.fetchStatus !== "idle") return true;
  if (reach.extent === "folder")
    return query.queryKey[1] === "entries"
      ? (scope.collection_id ?? null) === reach.folder
      : query.queryKey[1] === "search";
  return (
    reach.extent === "row" &&
    isEntryNotice(notice) &&
    Boolean(
      treeLevel(query)?.pages.some((page) =>
        page.items.some((row) => isRowOf(notice)(row) && !isSameEditingBase(row, reach.from)),
      ),
    )
  );
}

function rebaseRow(
  client: QueryClient,
  notice: EntryNotice,
  { from, base }: { from: EditingBase; base: EditingBase },
): void {
  const moves = (row: TreeRow) => isRowOf(notice)(row) && isSameEditingBase(row, from);
  for (const query of client.getQueryCache().findAll({ queryKey: queryKeys.outliner })) {
    const level = treeLevel(query);
    if (!level?.pages.some((page) => page.items.some(moves))) continue;
    query.setState({
      data: {
        ...level,
        pages: level.pages.map((page) => ({
          ...page,
          items: page.items.map((row) => (moves(row) ? { ...row, ...base } : row)),
        })),
      },
    });
  }
}

type Origin =
  | { tab: "this"; settled: QueryKey | null; gone: QueryKey | null }
  | { tab: "another"; visible: boolean };

function concerns(query: Query, read: LibraryRead, notice: LibraryNotice, origin: Origin): boolean {
  if (read === "outliner") return !isRestoration(query) && reaches(query, notice);
  if (origin.tab === "another")
    return query.queryKey[1] !== queryKeys.libraryBrowse[1] && !isAnotherEntry(query, read, notice);
  return [origin.settled, origin.gone].every(
    (key) => key === null || hashKey(key) !== query.queryHash,
  );
}

function rereadIn(origin: Origin, reread: Reread | "entry"): Exclude<Reread, "corrected"> {
  if (reread === "entry") return "refresh";
  if (origin.tab === "another" && reread !== "keep") return "refresh";
  return reread === "corrected" ? "keep" : reread;
}

async function apply(client: QueryClient, notice: LibraryNotice, origin: Origin): Promise<void> {
  const session = getSessionVersion();
  const { reach } = notice;
  const rereads: Rereads = REREADS[notice.kind];
  const affected = LIBRARY_READS.flatMap((read) => {
    const reread = rereadIn(origin, rereads[read]);
    if (reread === "keep") return [];
    const hashes = new Set(
      client
        .getQueryCache()
        .findAll({
          queryKey: READS[read],
          predicate: (query) => concerns(query, read, notice, origin),
        })
        .map((query) => query.queryHash),
    );
    const filter = {
      queryKey: READS[read],
      predicate: (query: Query) => hashes.has(query.queryHash),
    };
    return [{ reread, filter }];
  });
  if (isEntryNotice(notice) && reach.extent === "row") rebaseRow(client, notice, reach);
  await Promise.all(
    affected.flatMap(({ reread, filter }) =>
      reread === "mark" ? [] : [client.cancelQueries(filter)],
    ),
  );
  if (session !== getSessionVersion()) return;
  if (origin.tab === "this" && origin.gone)
    void client.invalidateQueries({ queryKey: origin.gone, exact: true, refetchType: "none" });
  const shown = origin.tab === "this" || origin.visible;
  await Promise.all(
    affected.map(({ reread, filter }) =>
      reread === "restart" && shown
        ? client.resetQueries({ queryKey: filter.queryKey })
        : client.invalidateQueries({
            ...filter,
            refetchType: shown && reread !== "mark" ? "active" : "none",
          }),
    ),
  );
}

const CHANNEL = "printstash:library-changes";
let channel: BroadcastChannel | null = null;

function announce(notice: LibraryNotice): void {
  if (!globalThis.BroadcastChannel) return;
  if (channel) {
    channel.postMessage(notice);
    return;
  }
  const once = new BroadcastChannel(CHANNEL);
  once.postMessage(notice);
  once.close();
}

/**
 * Hear the library writes of this browser's other tabs. Notices carry identities,
 * never content. A hidden tab only marks its reads stale. The Library's own pages
 * are left to the catalog revision, which swaps them in when their reader is idle.
 * A favorite belongs to one user and does not move that revision, so its star on
 * those pages, in another tab, changes when they are next read.
 * A tab left open across an upgrade can send a kind this one lacks: that reads
 * everything again.
 */
export function followLibraryChanges(client: QueryClient): () => void {
  if (!globalThis.BroadcastChannel) return () => {};
  const opened = new BroadcastChannel(CHANNEL);
  opened.addEventListener("message", (event: MessageEvent<LibraryNotice>) => {
    const notice: LibraryNotice =
      event.data.kind in REREADS ? event.data : { kind: "membership", reach: { extent: "all" } };
    void apply(client, notice, {
      tab: "another",
      visible: document.visibilityState === "visible",
    });
  });
  channel = opened;
  return () => {
    opened.close();
    if (channel === opened) channel = null;
  };
}

const declared = new WeakSet<EntryFacts>();

/**
 * Declare a change, here and to this browser's other tabs. Resolves once what is
 * on screen was read again.
 *
 * Reads that started before the write are cancelled, because they could finish
 * after it and win. A row the tree already shows is not read again when only its
 * version moved: it takes the saved version, which is what a drag starts from. A
 * row at any version but the one the save started from was changed by someone else:
 * its level is read again, and until then a drag from it is refused.
 * A receipt declared twice is read for once.
 */
export async function libraryChanged(
  client: QueryClient,
  change: LibraryChange,
  session: number = getSessionVersion(),
): Promise<void> {
  if (session !== getSessionVersion()) return;
  if (change.kind === "entry") {
    if (declared.has(change.after)) return;
    declared.add(change.after);
  }
  const notice = describe(change);
  announce(notice);
  await apply(client, notice, {
    tab: "this",
    settled: change.kind === "entry" ? DETAIL[change.entry](change.id) : null,
    gone:
      change.kind === "membership" && change.gone !== undefined
        ? queryKeys.model(change.gone)
        : null,
  });
}

/**
 * The change a saved Model or Multipart Model makes to the one on screen. The
 * caller publishes the receipt; until then the cached detail is stale, so that a
 * view closed meanwhile does not open on it as current.
 */
export function savedEntry(client: QueryClient, entry: EntryKind) {
  return <T extends EntryFacts & { id: number }>(after: T): LibraryChange => {
    const detail = DETAIL[entry](after.id);
    void client.invalidateQueries({ queryKey: detail, exact: true, refetchType: "none" });
    return {
      kind: "entry",
      entry,
      id: after.id,
      before: client.getQueryData<EntryFacts>(detail),
      after,
    };
  };
}

/**
 * Run a library write that makes `change`, given or read from its receipt.
 * `"published"` is for a caller that declares the change itself.
 *
 * When the result is unknown the library is read again, so every view shows
 * what the server stored. The caller still receives the failure and says that
 * the save was not confirmed.
 */
export async function libraryWrite<T>(
  client: QueryClient,
  change: LibraryChange | "published" | ((receipt: T) => LibraryChange),
  write: () => Promise<T>,
): Promise<T> {
  const session = getSessionVersion();
  let receipt: T;
  try {
    receipt = await write();
  } catch (error) {
    if (isUnknownOutcome(error)) void libraryChanged(client, { kind: "unconfirmed" }, session);
    throw error;
  }
  if (change !== "published" && session === getSessionVersion())
    void libraryChanged(client, change instanceof Function ? change(receipt) : change, session);
  return receipt;
}

/** One write of several, and whether its receipt changed anything. */
export type LibraryAttempt = <T>(
  write: () => Promise<T>,
  changed?: (receipt: T) => boolean,
) => Promise<T>;

/**
 * Run the several writes of one intent, each through `attempt`, as one change. It
 * is declared after the last of them ended, however many failed: `selection` for
 * what was accepted, or `unconfirmed` when one result is unknown. Nothing is
 * declared when no write changed anything.
 */
export async function libraryWrites<T>(
  client: QueryClient,
  run: (attempt: LibraryAttempt) => Promise<T>,
): Promise<T> {
  const session = getSessionVersion();
  const outcomes: Promise<"selection" | "unconfirmed" | null>[] = [];
  const attempt: LibraryAttempt = (write, changed = () => true) => {
    const result = write();
    outcomes.push(
      result.then(
        (receipt) => (changed(receipt) ? "selection" : null),
        (error) => (isUnknownOutcome(error) ? "unconfirmed" : null),
      ),
    );
    return result;
  };
  try {
    return await run(attempt);
  } finally {
    const ended = new Set(await Promise.all(outcomes));
    const kind = (["unconfirmed", "selection"] as const).find((outcome) => ended.has(outcome));
    if (kind) void libraryChanged(client, { kind }, session);
  }
}

/** Upload requests answer while ingestion is queued; this follows its completion. */
export function refreshVaultAfterIngest(): Promise<void> {
  return libraryChanged(queryClient, { kind: "ingest" });
}

/** The least time between the first two refreshes of a batch of background imports. */
export const IMPORT_REFRESH_MS = 4_000;
/** What that time grows to, doubling, so a long batch leaves the server to its reader. */
export const SLOWEST_IMPORT_REFRESH_MS = 16_000;
let importRefresh: { session: number; again: boolean } | null = null;

/**
 * Follow one import that finished in the background. The first is shown at once.
 * Those that finish while it is read, or within the interval after it, share one
 * more refresh after that, so a batch of any size costs one per interval and its
 * last import always shows.
 *
 * Every tab hears of the Job itself, so nothing is announced. The Library pages on
 * screen are not read here: the catalog revision is asked for now instead of at its
 * next poll, and paces them for their reader. Those off screen are stale when opened.
 */
export async function refreshAfterBackgroundImport(): Promise<void> {
  const session = getSessionVersion();
  if (importRefresh?.session === session) {
    importRefresh.again = true;
    return;
  }
  const current = { session, again: true };
  importRefresh = current;
  let interval = IMPORT_REFRESH_MS;
  while (current.again && session === getSessionVersion()) {
    current.again = false;
    const pause = interval;
    interval = Math.min(interval * 2, SLOWEST_IMPORT_REFRESH_MS);
    await Promise.all([
      apply(queryClient, describe({ kind: "ingest" }), {
        tab: "another",
        visible: document.visibilityState === "visible",
      }),
      queryClient.invalidateQueries({ queryKey: queryKeys.libraryAuthority }),
      queryClient.invalidateQueries({
        queryKey: queryKeys.libraryBrowse,
        type: "inactive",
        refetchType: "none",
      }),
      new Promise((resolve) => setTimeout(resolve, pause)),
    ]);
  }
  if (importRefresh === current) importRefresh = null;
}
