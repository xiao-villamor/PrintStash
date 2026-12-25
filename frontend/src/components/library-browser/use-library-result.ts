import { useCallback, useEffect, useRef } from "react";
import { useLibraryAuthority } from "@/features/library/authority";
import { useLibraryEntry } from "@/features/library/navigation-state";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryFolders } from "./use-library-folders";
import type { LibraryPages } from "./use-library-pages";
import type { LibraryReader } from "./use-library-reader";
import { useLibraryRefresh, useLibraryRefreshState } from "./use-library-refresh";
import { useLibraryListing, useLibrarySnapshot } from "./use-library-snapshot";

export type LibraryResult = ReturnType<typeof useLibraryResult>;

/**
 * What the reader sees now: the last coherent snapshot, its authority and its
 * read state.
 *
 * Replacing an address with its canonical one creates a Router key, so a visit is
 * published only once that identity is settled, before the reader can establish a
 * position. Until then `collection` and `href` belong to the displayed result,
 * which may still be the departing one.
 *
 * `busy` is background work that intent reads must not compete with.
 * `modelsPending` holds the Models' space when a folder's collections arrive
 * first. A continuation reads after the last card shown, so a catalog change
 * alone (a scan) never sets `continuationBlocked`, because the settle refreshes
 * the rows above; an access change or a refresh replacing the pages does.
 */
export function useLibraryResult(
  address: LibraryAddress,
  destination: LibraryDestination,
  pages: LibraryPages,
  folders: LibraryFolders,
  refreshAuth: LibraryReader["refreshAuth"],
) {
  const startup = useLibraryStartup();
  const { query } = pages;
  const { collection } = destination;
  const projectionReady =
    destination.isCanonical &&
    (address.collection === null ||
      (collection !== null && address.collectionId === collection.id)) &&
    folders.descriptionReady &&
    folders.settled &&
    query.data !== undefined &&
    !query.isPlaceholderData;
  const entry = useLibraryEntry(destination.destinationHref, projectionReady);
  const refreshState = useLibraryRefreshState(entry);
  const { current: refreshing } = refreshState;
  const denied = refreshing?.status === "denied";
  const ready = projectionReady && refreshing === null;
  const { snapshot, items, unavailable } = useLibrarySnapshot(entry, ready, denied, address, {
    destination,
    pages,
    folders,
  });
  const onAuthorityRetired = useCallback(() => {
    const session = getSessionVersion();
    void refreshAuth().catch((error) => {
      if (session === getSessionVersion()) toast.error(error);
    });
  }, [refreshAuth]);
  const quietRefresh = useRef<(() => Promise<void>) | null>(null);
  const bindQuietRefresh = useCallback((refreshQuietly: () => Promise<void>) => {
    quietRefresh.current = refreshQuietly;
    return () => {
      quietRefresh.current = null;
    };
  }, []);
  const firstPage = ready ? (query.data?.pages[0] ?? null) : null;
  const authority = useLibraryAuthority(firstPage, {
    eventsReady: startup.canLoad("activity"),
    onRefresh: () => quietRefresh.current?.(),
    onAuthorityRetired,
  });
  const refresh = useLibraryRefresh(
    refreshState,
    address,
    destination,
    pages.params,
    authority.authorizationChanged,
  );
  const listing = useLibraryListing(snapshot);

  const pageError = query.refreshRequired ? null : query.error?.message;
  const error =
    (refreshing?.status === "failed" || refreshing?.status === "denied"
      ? refreshing.error
      : null) ??
    pageError ??
    (address.collection !== null ? destination.lookup.error?.message : null) ??
    folders.pages.error?.message ??
    null;
  const failedReads = [
    ...[query, folders.pages].filter((read) => read.isError && !read.isFetchNextPageError),
    ...[destination.lookup].filter((read) => read.isError),
  ];
  const loading = snapshot === null && !ready && error === null;
  const { settle } = startup;
  useEffect(() => {
    if (ready) settle("cards", "ready");
    else if (error !== null) settle("cards", "failed");
  }, [ready, error, settle]);

  const total = unavailable || denied ? undefined : pages.page?.total;
  return {
    entry,
    snapshot,
    listing,
    collection: snapshot?.collection ?? null,
    ready,
    firstPage,
    unavailable,
    refused: destination.refused,
    authority,
    onAuthorityRetired,
    refresh,
    refreshing,
    bindQuietRefresh,
    error,
    failedReads,
    loading,
    busy:
      refreshing?.status === "pending" ||
      (!loading &&
        !error &&
        !query.refreshRequired &&
        (!ready || (query.isFetching && !query.isFetchingNextPage))),
    modelsPending:
      !loading &&
      error === null &&
      !ready &&
      !address.favorites &&
      (snapshot?.items.length ?? 0) === 0,
    hasMore: snapshot?.hasMore ?? false,
    continuationBlocked:
      query.refreshRequired || refreshing !== null || authority.authorizationChanged,
    total,
    hasMultipart: total !== undefined && items.some((item) => item.kind === "multipart"),
    href: snapshot?.entry.href ?? destination.destinationHref,
  };
}
