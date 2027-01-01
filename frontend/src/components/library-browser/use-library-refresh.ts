import { useLayoutEffect, useRef, useState } from "react";
import { isCancelledError, useQueryClient } from "@tanstack/react-query";
import { libraryBrowseKeys } from "@/features/library/browse";
import { refreshCardRevisions } from "@/features/library/card-revisions";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { listCollectionChildren, searchCollections } from "@/lib/api";
import { parseApiError, userMessage } from "@/lib/errors";
import { queryKeys } from "@/lib/query-client";
import { getSessionVersion } from "@/lib/session-transport";
import type { CollectionPage } from "@/types";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryPages } from "./use-library-pages";

type LibraryRefreshState = { entry: LibraryEntry } & (
  | { status: "pending" | "stale" }
  | { status: "failed" | "denied"; error: string }
);

/** The refresh in progress for this visit; one started on another visit no longer counts. */
export function useLibraryRefreshState(entry: LibraryEntry) {
  const [state, setState] = useState<LibraryRefreshState | null>(null);
  const scope = useRef({ entry, sequence: 0 });
  useLayoutEffect(() => {
    const active = scope.current;
    active.entry = entry;
    return () => {
      active.sequence++;
    };
  }, [entry]);
  function begin() {
    const active = scope.current;
    const sequence = ++active.sequence;
    return () => active.entry === entry && active.sequence === sequence;
  }
  return { entry, current: state?.entry === entry ? state : null, setState, begin };
}

/**
 * Reread every loaded page of the displayed view and swap them in together. A
 * reset would drop the grid to its first page while the rest arrive, collapsing
 * the scroll range under a reading viewer.
 *
 * The saved identity is resolved before its current children, whose new parent
 * key may have no observer yet, so that entry is fetched explicitly. So are the
 * pages: their query stays disabled until a render after the lookup, and
 * `refetchQueries` would skip it, ending the refresh on the page it replaces. Other
 * metadata is only marked stale, without starting duplicate reads of this view.
 *
 * The cards on screen read their revisions again after the swap, so a finished
 * print shows in an open tab.
 *
 * Ingest completion replaces ongoing reads, and further catalog writes can reject
 * both first-page attempts. Such a refresh ends as "stale": the displayed
 * snapshot and reading anchor stay, and the settling timer retries it.
 */
export function useLibraryRefresh(
  { entry, current, setState, begin }: ReturnType<typeof useLibraryRefreshState>,
  { collection, collectionId, searchQuery }: LibraryAddress,
  destination: LibraryDestination,
  params: LibraryPages["params"],
  authorizationChanged: boolean,
) {
  const queryClient = useQueryClient();
  const folderKeyOf = (parentId: number | null) =>
    searchQuery === undefined
      ? queryKeys.collectionChildren(parentId)
      : queryKeys.collectionSearch(searchQuery, "view");

  async function rereadFolders(parentId: number | null, isCurrent: () => boolean) {
    const folderKey = folderKeyOf(parentId);
    await queryClient.resetQueries({ queryKey: folderKey, exact: true }, { throwOnError: true });
    if (!isCurrent()) return;
    await queryClient.fetchInfiniteQuery<
      CollectionPage,
      Error,
      CollectionPage,
      typeof folderKey,
      string | null
    >({
      queryKey: folderKey,
      queryFn: ({ pageParam, signal }) =>
        searchQuery === undefined
          ? listCollectionChildren(parentId, pageParam, undefined, { signal })
          : searchCollections(searchQuery, "view", pageParam, undefined, { signal }),
      initialPageParam: null,
      getNextPageParam: (page: CollectionPage) => page.next_cursor,
      staleTime: Infinity,
    });
  }

  async function rereadPages(addressed: boolean) {
    const pages = queryClient
      .getQueryCache()
      .find({ queryKey: libraryBrowseKeys.pages(params), exact: true });
    if (!pages || (pages.isDisabled() && !(addressed && pages.isFetched()))) return;
    await pages.fetch(undefined, { cancelRefetch: true });
  }

  return async function refresh() {
    const session = getSessionVersion();
    if (entry.session !== session || authorizationChanged || current?.status === "pending") return;
    const isLatest = begin();
    const isCurrent = () => getSessionVersion() === session && isLatest();
    for (const queryKey of [queryKeys.models, queryKeys.collections])
      void queryClient.invalidateQueries({ queryKey, refetchType: "none" });
    void queryClient.invalidateQueries({ queryKey: queryKeys.vaultStats });
    setState({ entry, status: "pending" });
    let lookupPending = collection !== null;
    try {
      await Promise.all([
        queryClient.cancelQueries({ queryKey: libraryBrowseKeys.all }),
        queryClient.cancelQueries({
          queryKey: folderKeyOf(destination.collection?.id ?? null),
          exact: true,
        }),
        queryClient.cancelQueries({
          queryKey:
            collectionId === null
              ? queryKeys.collectionLookup(collection)
              : queryKeys.collectionLookupById(collectionId),
          exact: true,
        }),
      ]);
      if (!isCurrent()) return;
      await queryClient.invalidateQueries({ queryKey: libraryBrowseKeys.all, refetchType: "none" });
      if (!isCurrent()) return;
      let parentId: number | null = null;
      let addressed = true;
      if (collection !== null) {
        const lookup = await destination.lookup.refetch({ throwOnError: true });
        if (!isCurrent()) return;
        if (!lookup.data) throw new Error("Collection refresh returned no lookup");
        parentId = lookup.data.collection.id;
        addressed = lookup.data.collection.path === collection;
      }
      lookupPending = false;
      await queryClient.cancelQueries({ queryKey: folderKeyOf(parentId), exact: true });
      if (!isCurrent()) return;
      await Promise.all([
        rereadPages(addressed),
        rereadFolders(parentId, isCurrent),
        queryClient.invalidateQueries({ queryKey: queryKeys.multipartModels }),
        queryClient.invalidateQueries({ queryKey: queryKeys.tags }),
      ]);
      if (!isCurrent()) return;
      void refreshCardRevisions(queryClient);
      setState(null);
    } catch (error) {
      if (!isCurrent()) return;
      const interrupted = isCancelledError(error);
      const failure = parseApiError(error);
      if (interrupted || (failure.status === 409 && failure.code === "browse_refresh_required")) {
        setState({ entry, status: "stale" });
        return;
      }
      const denied = lookupPending && failure.status === 404;
      setState({ entry, status: denied ? "denied" : "failed", error: userMessage(error) });
    }
  };
}
