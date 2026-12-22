import { useMemo, useState } from "react";
import { uniqueEntries } from "@/features/library/browse";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { entryKeys } from "@/lib/library-arrivals";
import type { ModelListItem, MultipartModelListItem } from "@/types";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryFolders } from "./use-library-folders";
import type { LibraryPages } from "./use-library-pages";

export type LibraryItem =
  | { kind: "model"; value: ModelListItem }
  | { kind: "multipart"; value: MultipartModelListItem };

export type LibrarySnapshot = NonNullable<ReturnType<typeof useLibrarySnapshot>["snapshot"]>;
export type LibraryListing = ReturnType<typeof useLibraryListing>;

/**
 * Commit one coherent browsing result. Independent requests may settle in any
 * order; neither placeholder models nor a cached root folder page belongs to a
 * destination whose lookup/children have not completed yet.
 */
export function useLibrarySnapshot(
  entry: LibraryEntry,
  ready: boolean,
  denied: boolean,
  address: LibraryAddress,
  {
    destination,
    pages,
    folders,
  }: { destination: LibraryDestination; pages: LibraryPages; folders: LibraryFolders },
) {
  const { data, hasNextPage } = pages.query;
  const { limit, includeSubfolders } = pages;
  const { data: folderData, hasNextPage: moreFolderPages } = folders.pages;
  const { hidden } = folders;
  const { collection, lookup } = destination;
  const { favorites, searchQuery, view, sort, collection: path } = address;
  const items = useMemo<LibraryItem[]>(
    () =>
      uniqueEntries(data?.pages ?? []).map((item): LibraryItem =>
        item.kind === "model"
          ? { kind: "model", value: item.model }
          : { kind: "multipart", value: item.multipart },
      ),
    [data],
  );
  const next = useMemo(() => {
    if (!ready) return null;
    const firstPage = data?.pages[0];
    return {
      entry,
      favorites,
      items,
      previewSource:
        firstPage && !hidden && !searchQuery && view === "all" && sort === "date-desc"
          ? {
              page: firstPage,
              params: {
                view: "all" as const,
                sort: "date-desc" as const,
                limit,
                collection: path ?? undefined,
                direct: !includeSubfolders,
              },
            }
          : undefined,
      authorizationRevision: firstPage?.authorization_revision,
      modelPages: data?.pages.length ?? 0,
      folderPages: hidden ? 0 : (folderData?.pages.length ?? 0),
      collections: hidden ? [] : (folderData?.pages.flatMap((page) => page.items) ?? []),
      collection,
      breadcrumbs: collection && lookup.data ? [...lookup.data.ancestors, collection] : [],
      hasMore: hasNextPage ?? false,
      moreFolders: hidden ? false : (moreFolderPages ?? false),
    };
  }, [
    ready,
    searchQuery,
    view,
    sort,
    limit,
    path,
    includeSubfolders,
    entry,
    favorites,
    items,
    hidden,
    folderData,
    moreFolderPages,
    collection,
    lookup.data,
    hasNextPage,
    data,
  ]);
  const [settled, setSettled] = useState(next);
  const unavailable =
    path !== null &&
    lookup.isError &&
    (destination.refused || settled === null || settled.entry.href !== destination.destinationHref);
  if ((unavailable || denied) && settled !== null) setSettled(null);
  if (next !== null && next !== settled) setSettled(next);
  return {
    items,
    unavailable,
    snapshot: unavailable || denied ? null : (next ?? settled),
  };
}

/**
 * Keep the loaded order and positions with the browse result. Toggling a card
 * or opening a menu must not rebuild them for every page loaded so far.
 */
export function useLibraryListing(snapshot: LibrarySnapshot | null) {
  return useMemo(() => {
    const items = snapshot?.items ?? [];
    const collections = snapshot?.collections ?? [];
    const models: ModelListItem[] = [];
    const multipartModels: MultipartModelListItem[] = [];
    const modelPositions = new Map<number, number>();
    for (const item of items) {
      if (item.kind === "model") {
        modelPositions.set(item.value.id, models.length);
        models.push(item.value);
      } else {
        multipartModels.push(item.value);
      }
    }
    return {
      items,
      collections,
      models,
      multipartModels,
      modelPositions,
      shownKeys: entryKeys(collections, items),
    };
  }, [snapshot]);
}
