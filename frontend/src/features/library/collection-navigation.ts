/** Collection navigation follows an authorized identity, never a guessed path prefix. */
import { useEffect, useState } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { collectionLookupOptions, collectionLookupByIdOptions, useQueryApi } from "@/lib/queries";
import { ApiError } from "@/lib/errors";
import type { CollectionLookupRead, LibraryViewMode, ModelSort, OutlinerModelRead } from "@/types";

const IDENTIFIED_KEY = "ps-recent-folders-identified";
const LABELLED_KEY = "ps-recent-folders-labelled";
const LEGACY_KEY = "ps-recent-folders";
const LIBRARY_VIEW_KEY = "ps-vault-library-view";
const LIMIT = 6;
interface RecentFolder {
  id: number | null;
  path: string;
  label: string;
}
type Stored =
  | string
  | number
  | boolean
  | null
  | readonly Stored[]
  | { readonly [key: string]: Stored };

function readStorage(key: string) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

/** The reader's last choice of view, as stored and possibly retired. */
export function rememberedLibraryView() {
  return readStorage(LIBRARY_VIEW_KEY);
}

export function rememberLibraryView(view: LibraryViewMode) {
  try {
    localStorage.setItem(LIBRARY_VIEW_KEY, view);
  } catch {}
}

function storedArray(key: string): readonly Stored[] {
  try {
    const raw = readStorage(key);
    if (raw === null) return [];
    const value: Stored = JSON.parse(raw);
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}

// oxlint-disable anti-slop/no-runtime-typeof -- Persisted browser preferences are foreign input; accept only the documented tuple shape.
function readIdentifiedFolders(key: string): RecentFolder[] {
  return storedArray(key)
    .flatMap((entry): RecentFolder[] =>
      Array.isArray(entry) &&
      entry.length === 3 &&
      (entry[0] === null ||
        (typeof entry[0] === "number" && Number.isSafeInteger(entry[0]) && entry[0] > 0)) &&
      typeof entry[1] === "string" &&
      entry[1].length > 0 &&
      typeof entry[2] === "string"
        ? [{ id: entry[0], path: entry[1], label: entry[2] }]
        : [],
    )
    .slice(0, LIMIT);
}

function readLegacyFolders(): RecentFolder[] {
  if (readStorage(IDENTIFIED_KEY) !== null) return readIdentifiedFolders(IDENTIFIED_KEY);
  if (readStorage(LABELLED_KEY) !== null)
    return storedArray(LABELLED_KEY)
      .flatMap((entry): RecentFolder[] =>
        Array.isArray(entry) &&
        entry.length === 2 &&
        typeof entry[0] === "string" &&
        entry[0].length > 0 &&
        typeof entry[1] === "string"
          ? [{ id: null, path: entry[0], label: entry[1] }]
          : [],
      )
      .slice(0, LIMIT);
  return storedArray(LEGACY_KEY)
    .flatMap((entry): RecentFolder[] =>
      typeof entry === "string" && entry.length > 0
        ? [{ id: null, path: entry, label: entry.split("/").at(-1) ?? entry }]
        : [],
    )
    .slice(0, LIMIT);
}
// oxlint-enable anti-slop/no-runtime-typeof

export function collectionIdentity(params: URLSearchParams): number | null {
  const raw = params.get("cid");
  if (!params.get("c") || raw === null || !/^[1-9]\d*$/.test(raw)) return null;
  const id = Number(raw);
  return Number.isSafeInteger(id) ? id : null;
}

declare module "@tanstack/react-router" {
  interface HistoryState {
    treeModelId?: number;
  }
}

/**
 * A tree Model always has a card in the unfiltered listing of its collection. A
 * filtered tree opens Everything, because its Model may be listed only while the
 * filter leaves its multipart set out.
 */
export function treeModelFolderHref(
  model: OutlinerModelRead,
  { view, sort, narrowed }: { view: LibraryViewMode; sort: ModelSort; narrowed: boolean },
) {
  const type = view === "grouped" && !narrowed ? "grouped" : "all";
  const params = new URLSearchParams({ type, sort, scope: "here" });
  if (model.collection !== null) params.set("c", model.collection);
  if (model.collection_id !== null) params.set("cid", String(model.collection_id));
  return `/?${params}`;
}

/** A route entry is revalidated even if a previously visited ID is cached. */
export function useCollectionDestination(path: string | null, id: number | null) {
  const client = useQueryClient();
  const api = useQueryApi();
  return useQuery({
    ...(id === null
      ? collectionLookupOptions(path, client, api)
      : collectionLookupByIdOptions(id, client, api)),
    enabled: path !== null,
    staleTime: 0,
    refetchOnMount: "always",
    retry: false,
  });
}

/**
 * The display name of a collection the Library already resolved. A cached
 * lookup is enough here: labels must not trigger their own revalidation.
 */
export function useCollectionName(path: string | null, id: number | null) {
  const client = useQueryClient();
  const api = useQueryApi();
  const lookup = useQuery({
    ...(id === null
      ? collectionLookupOptions(path, client, api)
      : collectionLookupByIdOptions(id, client, api)),
    enabled: path !== null,
    staleTime: Number.POSITIVE_INFINITY,
    retry: false,
  });
  return path === null ? null : (lookup.data?.collection.name ?? null);
}

interface RecentState {
  userId: number | null;
  owned: RecentFolder[];
  legacy: RecentFolder[];
  reviewedLegacy: boolean;
  unavailable: boolean;
}

function readRecentState(userId: number | null): RecentState {
  if (userId === null)
    return { userId, owned: [], legacy: [], reviewedLegacy: true, unavailable: false };
  const key = `${IDENTIFIED_KEY}.${userId}`;
  const reviewedLegacy = readStorage(`${key}.reviewed`) === "1";
  return {
    userId,
    owned: readIdentifiedFolders(key),
    legacy: reviewedLegacy ? [] : readLegacyFolders(),
    reviewedLegacy,
    unavailable: false,
  };
}

function distinctRecent(folders: RecentFolder[]) {
  return folders
    .filter(
      (folder, index) =>
        folders.findIndex(
          (previous) =>
            previous.path === folder.path || (folder.id !== null && previous.id === folder.id),
        ) === index,
    )
    .slice(0, LIMIT);
}

function collectionFolder({ collection }: CollectionLookupRead): RecentFolder {
  return { id: collection.id, path: collection.path, label: collection.display_path };
}

/** Stored paths are lookup candidates. Only the current response names a menu entry. */
export function useRecentFolders(
  current: CollectionLookupRead | undefined,
  open: boolean,
  userId: number | null,
) {
  const client = useQueryClient();
  const api = useQueryApi();
  const [persisted, setPersisted] = useState(() => readRecentState(userId));
  const state = persisted.userId === userId ? persisted : readRecentState(userId);
  if (state !== persisted) setPersisted(state);
  const candidates = distinctRecent([...state.owned, ...state.legacy]);
  const [menu, setMenu] = useState<{ userId: number; candidates: RecentFolder[] } | null>(null);
  const showing = open && userId !== null;
  const lookupCandidates = showing && menu?.userId === userId ? menu.candidates : candidates;
  // Keep the lookup cohort until the menu closes. Persisting a canonical ID
  // for a legacy path must not replace the visible entry mid-click.
  if (showing && menu?.userId !== userId) setMenu({ userId, candidates });
  else if (!showing && menu) setMenu(null);
  const resolutions = useQueries({
    queries: (showing ? lookupCandidates : []).map((folder) => ({
      ...(folder.id === null
        ? collectionLookupOptions(folder.path, client, api)
        : collectionLookupByIdOptions(folder.id, client, api)),
      staleTime: 0,
      refetchOnMount: "always",
      retry: false,
    })),
  });

  const [recordedVisit, setRecordedVisit] = useState<CollectionLookupRead>();
  const visitChanged = userId !== null && current !== undefined && current !== recordedVisit;
  if (!open && state.unavailable) setPersisted({ ...state, unavailable: false });
  if (visitChanged) {
    setRecordedVisit(current);
    setPersisted({ ...state, owned: distinctRecent([collectionFolder(current), ...state.owned]) });
  }

  const pending =
    open && resolutions.some((query) => query.isFetching || !query.isFetchedAfterMount);
  const visible = open
    ? resolutions.flatMap((query) =>
        query.isFetchedAfterMount && query.isSuccess && !query.isFetching && query.data
          ? [collectionFolder(query.data)]
          : [],
      )
    : [];
  const failures = resolutions.some((query) => query.isError);
  const transient = resolutions.some(
    (query) =>
      query.isError &&
      !(query.error instanceof ApiError && [403, 404].includes(query.error.status)),
  );
  if (open && !pending && !transient && !visitChanged && lookupCandidates.length > 0) {
    const untouched = state.owned.filter(
      (folder) =>
        !lookupCandidates.some(
          (candidate) => candidate.path === folder.path || candidate.id === folder.id,
        ),
    );
    const owned = distinctRecent([...untouched, ...visible]);
    if (!state.reviewedLegacy || JSON.stringify(owned) !== JSON.stringify(state.owned)) {
      setPersisted({ ...state, owned, legacy: [], reviewedLegacy: true, unavailable: failures });
    }
  }

  useEffect(() => {
    if (state.userId === null) return;
    const key = `${IDENTIFIED_KEY}.${state.userId}`;
    try {
      localStorage.setItem(
        key,
        JSON.stringify(state.owned.map(({ id, path, label }) => [id, path, label])),
      );
      if (state.reviewedLegacy) localStorage.setItem(`${key}.reviewed`, "1");
    } catch {
      // The authorized menu remains usable without local storage.
    }
  }, [state.owned, state.reviewedLegacy, state.userId]);

  return {
    folders: visible,
    hasFolders: candidates.some(
      (folder) =>
        current === undefined ||
        (folder.id !== current.collection.id && folder.path !== current.collection.path),
    ),
    pending,
    canRetry: transient,
    unavailable: failures || state.unavailable,
    retry: () =>
      void Promise.all(
        resolutions.filter((query) => query.isError).map((query) => query.refetch()),
      ),
    clear: () =>
      setPersisted({ ...state, owned: [], legacy: [], reviewedLegacy: true, unavailable: false }),
  };
}
