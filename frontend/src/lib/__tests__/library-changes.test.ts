/**
 * Library changes own what a write makes stale: the Library tree included, no
 * more than the change can reach, and never for a session that has been replaced.
 */
import { InfiniteQueryObserver, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { clearLogin, retirePrivateSessionScope } from "@/lib/auth-store";
import { ApiError } from "@/lib/errors";
import {
  followLibraryChanges,
  IMPORT_REFRESH_MS,
  libraryChanged,
  libraryWrite,
  libraryWrites,
  refreshAfterBackgroundImport,
  refreshVaultAfterIngest,
  SLOWEST_IMPORT_REFRESH_MS,
  savedEntry,
  type LibraryChange,
} from "@/lib/library-changes";
import { queryClient, queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import { anEditingBase } from "@/test-support/factories";
import type { EditingBase } from "@/types/editing";
import type { OutlinerEntryPage, OutlinerParams } from "@/types/outliner";

const cleanups: (() => void)[] = [];
afterEach(() => {
  for (const cleanup of cleanups.splice(0)) cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  queryClient.clear();
});

const folderA: OutlinerParams = { view: "organized", collection_id: 1 };
const folderB: OutlinerParams = { view: "organized", collection_id: 2 };
const LEVELS = {
  folders: queryKeys.outlinerCollections({ view: "organized" }),
  folderA: queryKeys.outlinerEntries(folderA),
  folderB: queryKeys.outlinerEntries(folderB),
  favoritesB: queryKeys.outlinerEntries({ ...folderB, favorites: true }),
  search: [...queryKeys.outliner, "search", { view: "organized", q: "ben" }],
} as const;

interface Saved extends EditingBase {
  id: number;
  name: string;
  collection_id: number | null;
}
function aSaved(over: Partial<Saved> = {}): Saved {
  return {
    id: 7,
    name: "Benchy",
    collection_id: 1,
    ...anEditingBase({ edit_version: 1 }),
    ...over,
  };
}
function entry(before: Saved, after: Saved): LibraryChange {
  return { kind: "entry", entry: "model", id: after.id, before, after };
}

function aLevel(): OutlinerEntryPage {
  return {
    items: [
      { ...aRow(7), name: "Benchy" },
      { ...aRow(8), name: "Cube" },
    ],
    next_cursor: null,
  };
}
function aRow(id: number): OutlinerEntryPage["items"][number] {
  return {
    id,
    kind: "model",
    name: `Model ${id}`,
    collection: "a",
    collection_id: 1,
    collection_label: "A",
    ...anEditingBase({ edit_version: 1 }),
  };
}

async function aTree(client = new QueryClient()) {
  const reads: string[] = [];
  for (const [level, queryKey] of Object.entries(LEVELS)) {
    const observer = new InfiniteQueryObserver(client, {
      queryKey,
      queryFn: () => {
        reads.push(level);
        return Promise.resolve(aLevel());
      },
      initialPageParam: null,
      getNextPageParam: () => null,
      staleTime: Infinity,
    });
    cleanups.push(observer.subscribe(() => {}));
  }
  await vi.waitFor(() => expect(client.isFetching()).toBe(0));
  reads.length = 0;
  return { client, reads };
}

function levelData(over: Partial<Saved> = {}) {
  const row = { ...aRow(7), name: "Benchy", ...over };
  return { pages: [{ items: [row], next_cursor: null }], pageParams: [null] };
}
function versionsIn(client: QueryClient, level: keyof typeof LEVELS) {
  const data = client.getQueryData<{ pages: OutlinerEntryPage[] }>(LEVELS[level]);
  return data?.pages.flatMap((page) => page.items.map((row) => row.edit_version));
}
function isStale(client: QueryClient, queryKey: readonly unknown[]) {
  return client.getQueryState(queryKey)?.isInvalidated;
}
function aLongLevel(client: QueryClient, queryKey: readonly unknown[], pageCount: number) {
  const pages = Array.from({ length: pageCount }, (_, page) => page);
  const reads: number[] = [];
  client.setQueryData(queryKey, { pages, pageParams: pages });
  const observer = new InfiniteQueryObserver(client, {
    queryKey,
    queryFn: ({ pageParam }) => {
      reads.push(pageParam);
      return Promise.resolve(pageParam);
    },
    initialPageParam: 0,
    getNextPageParam: (page: number) => page + 1,
    staleTime: Infinity,
  });
  cleanups.push(observer.subscribe(() => {}));
  return { reads, shown: () => observer.getCurrentResult().data?.pages };
}
function announcements() {
  return vi.spyOn(BroadcastChannel.prototype, "postMessage");
}

function anotherTab(client: QueryClient) {
  cleanups.push(followLibraryChanges(client));
}
function tell(notice: {
  kind: string;
  entry?: string;
  id?: number;
  gone?: number;
  reach?: { extent: string; folder?: number; from?: EditingBase; base?: EditingBase };
}) {
  const other = new BroadcastChannel("printstash:library-changes");
  other.postMessage(notice);
  cleanups.push(() => other.close());
}

describe("libraryChanged", () => {
  it.each<{ name: string; change: LibraryChange; reads: string[] }>([
    {
      name: "a rename rereads its folder",
      change: entry(aSaved(), aSaved({ name: "Boat", edit_version: 2 })),
      reads: ["favoritesB", "folderA", "search"],
    },
    {
      name: "a move rereads every shown level",
      change: entry(aSaved(), aSaved({ collection_id: 2, edit_version: 2 })),
      reads: Object.keys(LEVELS).sort(),
    },
    {
      name: "a description rereads only levels whose filter it can enter",
      change: entry(aSaved(), aSaved({ edit_version: 2 })),
      reads: ["favoritesB"],
    },
    {
      name: "a favorite rereads only filtered levels",
      change: { kind: "favorite" },
      reads: ["favoritesB"],
    },
    { name: "a deletion", change: { kind: "membership" }, reads: Object.keys(LEVELS).sort() },
    { name: "a restore", change: { kind: "trash" }, reads: Object.keys(LEVELS).sort() },
    { name: "a batch", change: { kind: "selection" }, reads: Object.keys(LEVELS).sort() },
    { name: "a lost answer", change: { kind: "unconfirmed" }, reads: Object.keys(LEVELS).sort() },
  ])("reads the tree levels a change can reach: $name", async ({ change, reads }) => {
    const tree = await aTree();

    await libraryChanged(tree.client, change);

    expect(tree.reads.toSorted()).toEqual(reads);
  });

  it("moves the drag base of an edited row without a request", async () => {
    const { client } = await aTree();

    await libraryChanged(client, entry(aSaved(), aSaved({ edit_version: 5 })));

    const level = client.getQueryData<{ pages: OutlinerEntryPage[] }>(LEVELS.folderA);
    expect(level?.pages[0]?.items.map((row) => row.edit_version)).toEqual([5, 1]);
  });

  it.each<{ name: string; first: LibraryChange; level: keyof typeof LEVELS }>([
    {
      name: "after the row was renamed",
      first: entry(aSaved(), aSaved({ name: "Boat", edit_version: 2 })),
      level: "folderA",
    },
    { name: "after another Model left", first: { kind: "membership", gone: 9 }, level: "folderB" },
  ])("keeps a closed folder stale through a later save, $name", async ({ first, level }) => {
    const client = new QueryClient();
    client.setQueryData(LEVELS[level], levelData());
    await libraryChanged(client, first);

    await libraryChanged(
      client,
      entry(aSaved({ name: "Boat", edit_version: 2 }), aSaved({ name: "Boat", edit_version: 3 })),
    );

    expect(isStale(client, LEVELS[level])).toBe(true);
  });

  it("rereads a row someone else moved instead of renewing its drag base", async () => {
    const client = new QueryClient();
    client.setQueryData(LEVELS.folderA, levelData());
    const theirs = aSaved({ collection_id: 2, edit_version: 2 });

    await libraryChanged(client, entry(theirs, { ...theirs, edit_version: 3 }));

    expect(versionsIn(client, "folderA")).toEqual([1]);
    expect(isStale(client, LEVELS.folderA)).toBe(true);
  });

  it("moves the drag base after a source edit without a request", async () => {
    const { client, reads } = await aTree();

    await libraryChanged(client, {
      kind: "source",
      id: 7,
      from: anEditingBase({ edit_version: 1 }),
      base: anEditingBase({ edit_version: 2 }),
    });

    expect(versionsIn(client, "folderA")).toEqual([2, 1]);
    expect(reads).toEqual(["favoritesB"]);
  });

  it.each(["trash", "collections", "collectionMove"] as const)(
    "rereads tag counts after a change of %s",
    async (kind) => {
      const client = new QueryClient();
      client.setQueryData(queryKeys.tags, []);

      await libraryChanged(client, { kind });

      expect(isStale(client, queryKeys.tags)).toBe(true);
    },
  );

  it("replaces a level read that started before the write", async () => {
    const client = new QueryClient();
    const answers = [Promise.withResolvers<string>(), Promise.withResolvers<string>()];
    let reads = 0;
    const observer = new QueryObserver(client, {
      queryKey: LEVELS.folderB,
      queryFn: () => answers[reads++]?.promise,
    });
    cleanups.push(observer.subscribe(() => {}));

    const changed = libraryChanged(client, entry(aSaved(), aSaved({ edit_version: 2 })));
    answers[0]?.resolve("before the write");
    answers[1]?.resolve("after the write");
    await changed;

    expect(client.getQueryData(LEVELS.folderB)).toBe("after the write");
  });

  it.each(["model", "multipart"] as const)(
    "preserves an acknowledged %s while refreshing derived metadata",
    async (kind) => {
      const client = new QueryClient();
      const detail = kind === "model" ? queryKeys.model(7) : queryKeys.multipartModel(7);
      client.setQueryData(detail, { name: "Confirmed" });
      client.setQueryData(queryKeys.vaultStats, { count: 1 });
      client.setQueryData(["library-browse", "snapshot"], { rows: [7] });

      await libraryChanged(client, {
        kind: "entry",
        entry: kind,
        id: 7,
        before: aSaved(),
        after: aSaved(),
      });

      expect(client.getQueryState(detail)?.isInvalidated).toBe(false);
      expect(client.getQueryState(queryKeys.vaultStats)?.isInvalidated).toBe(true);
      expect(client.getQueryState(["library-browse", "snapshot"])?.isInvalidated).toBe(false);
    },
  );

  it("leaves replacement-session metadata unchanged", async () => {
    const client = new QueryClient();
    const session = getSessionVersion();
    clearLogin();
    client.setQueryData(queryKeys.vaultStats, { count: 2 });

    await libraryChanged(client, { kind: "membership" }, session);

    expect(client.getQueryState(queryKeys.vaultStats)?.isInvalidated).toBe(false);
  });

  it("asks nothing again of a deleted Model's own page", async () => {
    const client = new QueryClient();
    const read = vi.fn<() => Promise<string>>(() => Promise.resolve("model"));
    const observer = new QueryObserver(client, { queryKey: queryKeys.model(7), queryFn: read });
    cleanups.push(observer.subscribe(() => {}));
    await vi.waitFor(() => expect(client.isFetching()).toBe(0));

    await libraryChanged(client, { kind: "membership", gone: 7 });

    expect(read).toHaveBeenCalledOnce();
    expect(client.getQueryState(queryKeys.model(7))?.isInvalidated).toBe(true);
  });
});

describe("followLibraryChanges", () => {
  const renamed = {
    kind: "entry",
    entry: "model",
    id: 7,
    reach: { extent: "folder", folder: 1 },
  };

  it("rereads the tree after another tab's write", async () => {
    const { client, reads } = await aTree();
    anotherTab(client);

    tell(renamed);

    await vi.waitFor(() => expect(reads.toSorted()).toEqual(["favoritesB", "folderA", "search"]));
  });

  it.each(["favorite", "selection"] as const)(
    "rereads an open Model after another tab's %s",
    async (kind) => {
      const client = new QueryClient();
      const read = vi.fn<() => Promise<string>>(() => Promise.resolve("model"));
      const observer = new QueryObserver(client, { queryKey: queryKeys.model(7), queryFn: read });
      cleanups.push(observer.subscribe(() => {}));
      await vi.waitFor(() => expect(client.isFetching()).toBe(0));
      anotherTab(client);

      tell({ kind, reach: { extent: "all" } });

      await vi.waitFor(() => expect(read).toHaveBeenCalledTimes(2));
    },
  );

  it("keeps the corrected Model in the tab that changed its favorite", async () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.model(7), aSaved());

    await libraryChanged(client, { kind: "favorite" });

    expect(client.getQueryState(queryKeys.model(7))?.isInvalidated).toBe(false);
  });

  it.each<{ name: string; notice: Parameters<typeof tell>[0] }>([
    { name: "a rename", notice: renamed },
    { name: "a deletion", notice: { kind: "membership", gone: 7, reach: { extent: "all" } } },
  ])("reads only the changed Model's page again after $name", async ({ notice }) => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.model(7), aSaved());
    client.setQueryData(queryKeys.model(8), aSaved({ id: 8 }));
    anotherTab(client);

    tell(notice);

    await vi.waitFor(() =>
      expect(client.getQueryState(queryKeys.model(7))?.isInvalidated).toBe(true),
    );
    expect(client.getQueryState(queryKeys.model(8))?.isInvalidated).toBe(false);
  });

  it.each(["tags", "collections", "ingest"])(
    "keeps the pages a reader loaded when another tab changes %s",
    async (kind) => {
      const client = new QueryClient();
      const level = aLongLevel(client, LEVELS.folderA, 5);
      anotherTab(client);

      tell({ kind, reach: { extent: "all" } });

      await vi.waitFor(() => expect(level.reads).toEqual([0, 1, 2, 3, 4]));
      await vi.waitFor(() => expect(client.isFetching()).toBe(0));
      expect(level.shown()).toEqual([0, 1, 2, 3, 4]);
    },
  );

  it.each([
    { name: "the Trash after a restore", kind: "trash", queryKey: queryKeys.trash },
    { name: "document lists after a document", kind: "documents", queryKey: queryKeys.documents },
  ])("rereads $name", async ({ kind, queryKey }) => {
    const client = new QueryClient();
    client.setQueryData(queryKey, []);
    anotherTab(client);

    tell({ kind, reach: { extent: "all" } });

    await vi.waitFor(() => expect(isStale(client, queryKey)).toBe(true));
  });

  it("rereads only the edited Model's page after a source edit", async () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.model(7), aSaved());
    client.setQueryData(queryKeys.model(8), aSaved({ id: 8 }));
    anotherTab(client);

    tell({
      kind: "source",
      entry: "model",
      id: 7,
      reach: {
        extent: "row",
        from: anEditingBase({ edit_version: 1 }),
        base: anEditingBase({ edit_version: 2 }),
      },
    });

    await vi.waitFor(() => expect(isStale(client, queryKeys.model(7))).toBe(true));
    expect(isStale(client, queryKeys.model(8))).toBe(false);
  });

  it("only marks the tree stale in a hidden tab", async () => {
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    const { client, reads } = await aTree();
    anotherTab(client);

    tell(renamed);

    await vi.waitFor(() => expect(client.getQueryState(LEVELS.folderA)?.isInvalidated).toBe(true));
    expect(reads).toEqual([]);
  });

  it("rereads the whole tree for a kind of change it does not know", async () => {
    const { client, reads } = await aTree();
    anotherTab(client);

    tell({ kind: "from-a-newer-version" });

    await vi.waitFor(() => expect(reads.toSorted()).toEqual(Object.keys(LEVELS).sort()));
  });

  it("tells other tabs which entry changed without its content", async () => {
    const heard: unknown[] = [];
    const other = new BroadcastChannel("printstash:library-changes");
    other.addEventListener("message", (event) => heard.push(event.data));
    cleanups.push(() => other.close());

    await libraryChanged(new QueryClient(), entry(aSaved(), aSaved({ name: "Secret" })));

    await vi.waitFor(() => expect(heard).toEqual([renamed]));
  });
});

describe("libraryWrite", () => {
  it.each([
    { name: "a lost connection", error: new TypeError("Failed to fetch") },
    { name: "a timeout", error: new ApiError(408, "timeout", "timeout") },
    { name: "a server fault", error: new ApiError(502, "bad_gateway", "bad gateway") },
  ])("reads the library again after $name", async ({ error }) => {
    const { client, reads } = await aTree();

    await expect(
      libraryWrite(client, { kind: "membership" }, () => Promise.reject(error)),
    ).rejects.toBe(error);

    await vi.waitFor(() => expect(reads.toSorted()).toEqual(Object.keys(LEVELS).sort()));
  });

  it("reads nothing again after a refusal", async () => {
    const { client, reads } = await aTree();
    const refusal = new ApiError(409, "model_in_use", "in use");

    await expect(
      libraryWrite(client, { kind: "membership" }, () => Promise.reject(refusal)),
    ).rejects.toBe(refusal);

    expect(client.getQueryState(LEVELS.folders)?.isInvalidated).toBe(false);
    expect(reads).toEqual([]);
  });

  it("reads once for a receipt its caller publishes too", async () => {
    const { client, reads } = await aTree();
    client.setQueryData(queryKeys.model(7), aSaved());
    const receipt = aSaved({ name: "Boat", edit_version: 2 });

    await libraryWrite(client, savedEntry(client, "model"), () => Promise.resolve(receipt));
    await libraryChanged(client, entry(aSaved(), receipt));
    await vi.waitFor(() => expect(reads.length).toBeGreaterThanOrEqual(3));
    await vi.waitFor(() => expect(client.isFetching()).toBe(0));

    expect(reads.toSorted()).toEqual(["favoritesB", "folderA", "search"]);
  });

  it("leaves a replaced session's reads alone", async () => {
    const client = new QueryClient();
    const answer = Promise.withResolvers<null>();
    const write = libraryWrite(client, { kind: "membership" }, () => answer.promise);
    clearLogin();
    client.setQueryData(queryKeys.vaultStats, { count: 2 });

    answer.resolve(null);
    await write;

    expect(client.getQueryState(queryKeys.vaultStats)?.isInvalidated).toBe(false);
  });
});

describe("libraryWrites", () => {
  const fault = new ApiError(503, "unavailable", "unavailable");
  const refusal = new ApiError(404, "model_not_found", "not found");

  it("declares one change after the last write ended", async () => {
    const posted = announcements();
    const last = Promise.withResolvers<null>();
    const writes = libraryWrites(new QueryClient(), (attempt) =>
      Promise.all([attempt(() => Promise.resolve(null)), attempt(() => last.promise)]),
    );
    await Promise.resolve();
    expect(posted).not.toHaveBeenCalled();

    last.resolve(null);
    await writes;

    expect(posted.mock.calls).toEqual([[{ kind: "selection", reach: { extent: "all" } }]]);
  });

  it("waits for the writes that outlive a failure", async () => {
    const posted = announcements();
    const last = Promise.withResolvers<null>();
    const writes = libraryWrites(new QueryClient(), (attempt) =>
      Promise.all([attempt(() => Promise.reject(refusal)), attempt(() => last.promise)]),
    );
    const settled = writes.catch((error) => error);
    await new Promise((resolve) => setTimeout(resolve));
    expect(posted).not.toHaveBeenCalled();

    last.resolve(null);

    await expect(settled).resolves.toBe(refusal);

    expect(posted.mock.calls).toEqual([[{ kind: "selection", reach: { extent: "all" } }]]);
  });

  it("declares one unconfirmed change however many results are unknown", async () => {
    const posted = announcements();

    await expect(
      libraryWrites(new QueryClient(), (attempt) =>
        Promise.all(Array.from({ length: 500 }, () => attempt(() => Promise.reject(fault)))),
      ),
    ).rejects.toBe(fault);

    expect(posted.mock.calls).toEqual([[{ kind: "unconfirmed", reach: { extent: "all" } }]]);
  });

  it.each([
    { name: "every write was refused", write: () => Promise.reject(refusal) },
    { name: "a receipt changed nothing", write: () => Promise.resolve(0) },
  ])("declares nothing when $name", async ({ write }) => {
    const posted = announcements();

    await libraryWrites(new QueryClient(), (attempt) =>
      attempt<number>(write, (count) => count > 0),
    ).catch(() => {});

    expect(posted).not.toHaveBeenCalled();
  });
});

describe("refreshAfterBackgroundImport", () => {
  async function finishImports(count: number, everyMs: number) {
    for (let index = 0; index < count; index += 1) {
      void refreshAfterBackgroundImport();
      await vi.advanceTimersByTimeAsync(everyMs);
    }
  }
  function aLibraryTab() {
    vi.useFakeTimers();
    retirePrivateSessionScope();
    const revision = vi.fn<() => Promise<number>>(() => Promise.resolve(1));
    queryClient.setQueryData(queryKeys.libraryAuthority, 1);
    const observer = new QueryObserver(queryClient, {
      queryKey: queryKeys.libraryAuthority,
      queryFn: revision,
      staleTime: Infinity,
    });
    cleanups.push(observer.subscribe(() => {}));
    return {
      tree: aLongLevel(queryClient, LEVELS.folderA, 2),
      grid: aLongLevel(queryClient, [...queryKeys.libraryBrowse, {}], 84),
      revision,
    };
  }

  it("shows one import at once", async () => {
    const { tree, revision } = aLibraryTab();

    await finishImports(1, 0);

    expect(tree.reads).toEqual([0, 1]);
    expect(revision).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(IMPORT_REFRESH_MS * 3);
    expect(tree.reads).toHaveLength(2);
  });

  it("shares one more refresh among imports that finish together", async () => {
    const { tree } = aLibraryTab();

    await finishImports(500, 0);
    await vi.advanceTimersByTimeAsync(IMPORT_REFRESH_MS * 3);

    expect(tree.reads).toEqual([0, 1, 0, 1]);
  });

  it("rereads after the last import of a long batch", async () => {
    const { tree } = aLibraryTab();
    await finishImports(40, 250);
    const during = tree.reads.length;

    await vi.advanceTimersByTimeAsync(SLOWEST_IMPORT_REFRESH_MS);

    expect(during).toBe(4);
    expect(tree.reads).toHaveLength(6);
  });

  it("reads less often the longer a batch lasts", async () => {
    const { tree } = aLibraryTab();

    await finishImports(240, 250);

    expect(tree.reads).toHaveLength(2 * 6);
  });

  it("shows the first import after a quiet spell at once", async () => {
    const { tree } = aLibraryTab();
    await finishImports(40, 250);
    await vi.advanceTimersByTimeAsync(SLOWEST_IMPORT_REFRESH_MS * 2);
    const before = tree.reads.length;

    await finishImports(1, 0);

    expect(tree.reads).toHaveLength(before + 2);
  });

  it("leaves the Library's own pages to the catalog revision", async () => {
    const { grid } = aLibraryTab();

    await finishImports(40, 250);

    expect(grid.reads).toEqual([]);
    expect(isStale(queryClient, [...queryKeys.libraryBrowse, {}])).toBe(false);
  });

  it("makes Library pages off screen stale for their next visit", async () => {
    aLibraryTab();
    const closed = [...queryKeys.libraryBrowse, { collection: "a" }];
    queryClient.setQueryData(closed, { pages: [0], pageParams: [0] });

    await finishImports(1, 0);

    expect(isStale(queryClient, closed)).toBe(true);
  });

  it("lets a slow refresh end before it starts the next", async () => {
    aLibraryTab();
    const signals: AbortSignal[] = [];
    const answers: (() => void)[] = [];
    queryClient.setQueryData(queryKeys.vaultStats, 0);
    const observer = new QueryObserver(queryClient, {
      queryKey: queryKeys.vaultStats,
      queryFn: ({ signal }) => {
        signals.push(signal);
        return new Promise<number>((resolve) => answers.push(() => resolve(1)));
      },
      staleTime: Infinity,
    });
    cleanups.push(observer.subscribe(() => {}));

    await finishImports(3, IMPORT_REFRESH_MS);
    expect(signals.map((signal) => signal.aborted)).toEqual([false]);
    answers[0]?.();
    await vi.advanceTimersByTimeAsync(0);

    expect(signals).toHaveLength(2);
    answers[1]?.();
    await vi.advanceTimersByTimeAsync(IMPORT_REFRESH_MS);
  });

  it("stops for a session that ended", async () => {
    const { tree } = aLibraryTab();
    await finishImports(2, 0);

    retirePrivateSessionScope();
    await vi.advanceTimersByTimeAsync(IMPORT_REFRESH_MS * 2);

    expect(tree.reads).toHaveLength(2);
  });

  it("tells no other tab, because each hears of the Job itself", async () => {
    const posted = announcements();
    aLibraryTab();

    await finishImports(2, IMPORT_REFRESH_MS);

    expect(posted).not.toHaveBeenCalled();
  });
});

describe("refreshVaultAfterIngest", () => {
  function holdCancellation() {
    const cancellation = Promise.withResolvers<void>();
    const cancelQueries = queryClient.cancelQueries.bind(queryClient);
    vi.spyOn(queryClient, "cancelQueries").mockImplementation(async (...args) => {
      await cancelQueries(...args);
      await cancellation.promise;
    });
    return cancellation;
  }

  it.each([
    { name: "session", retire: clearLogin },
    { name: "permission", retire: retirePrivateSessionScope },
  ])(
    "preserves replacement-$name projections after delayed ingest cancellation",
    async ({ retire }) => {
      const cancellation = holdCancellation();
      const refresh = refreshVaultAfterIngest();
      retire();
      const outlinerKey = [...queryKeys.outliner, "collections"];
      const pages = { pages: [{ items: [] }], pageParams: [null] };
      queryClient.setQueryData(outlinerKey, pages);
      queryClient.setQueryData(queryKeys.models, []);
      cancellation.resolve();
      await refresh;
      expect(queryClient.getQueryData(outlinerKey)).toEqual(pages);
      expect(queryClient.getQueryState(queryKeys.models)?.isInvalidated).toBe(false);
    },
  );

  it("refreshes current-session projections after delayed ingest cancellation", async () => {
    const cancellation = holdCancellation();
    const outlinerKey = [...queryKeys.outliner, "collections"];
    queryClient.setQueryData(outlinerKey, { pages: [{ items: [] }], pageParams: [null] });
    queryClient.setQueryData(queryKeys.models, []);
    const refresh = refreshVaultAfterIngest();
    cancellation.resolve();
    await refresh;
    expect(queryClient.getQueryState(outlinerKey)?.isInvalidated).toBe(true);
    expect(queryClient.getQueryData(outlinerKey)).toEqual({
      pages: [{ items: [] }],
      pageParams: [null],
    });
    expect(queryClient.getQueryState(queryKeys.models)?.isInvalidated).toBe(true);
  });
});
