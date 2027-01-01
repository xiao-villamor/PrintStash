import { useCallback, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { libraryBrowseKeys, useLibraryBrowse } from "@/features/library/browse";
import type { ModelListFilters } from "@/lib/queries";
import type { LibraryBrowseParams } from "@/types/library-browse";
import { UNMEASURED_PAGE_SIZE } from "./library-capacity";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";

export type LibraryScope = ReturnType<typeof useLibraryScope>;
export type LibraryPages = ReturnType<typeof useLibraryPages>;

/**
 * Model scope: "here" lists only this folder's own models, "all" its whole
 * subtree. Unset follows the folder: one with no models of its own shows its
 * subtree, so models are never hidden behind folder cards. A chosen scope also
 * bounds a search or a filter, because the toolbar keeps naming it.
 *
 * `filtersFor` builds every folder-scoped query, shared by the live queries and
 * the hover prefetch so a warmed folder fills exactly the entries it will read.
 * Without a choice, a search or a filter spans the whole subtree; an unfiltered folder view lists
 * only its direct children so subfolders' models don't leak into the parent
 * (#30).
 */
export function useLibraryScope(address: LibraryAddress) {
  const folderKey = address.collection ?? "";
  const [subtreeOf, setSubtreeOf] = useState<string | null>(null);
  const subtreeRequested =
    address.scope === "all" || (address.scope !== "here" && subtreeOf === folderKey);
  const browsesFolder = !address.searchQuery && !address.narrowed;
  return {
    subtreeRequested,
    openSubtree() {
      if (subtreeOf !== folderKey) setSubtreeOf(folderKey);
    },
    filtersFor(
      collection: string | null = address.collection,
    ): ModelListFilters & Pick<LibraryBrowseParams, "auto_scope"> {
      return {
        ...address.baseFilters,
        collection: collection ?? undefined,
        direct: address.scope === "here" || (!subtreeRequested && browsesFolder),
        auto_scope: address.scope === null && browsesFolder,
        q: address.searchQuery,
      };
    },
  };
}

/**
 * The paginated items of the addressed folder. `keepPreviousData` (in the query)
 * holds the current page on screen while a new search or folder loads, and
 * results are cached per filter set.
 *
 * The loading cards are measured before the first browse request, and that size
 * stays with the mounted view so resizing cannot replace its accepted cursors.
 * A folder is confirmed before its first read. Confirming it again, as a refresh
 * does, keeps the loaded pages enabled: `refetchQueries` skips a disabled query, and
 * the refresh would end on the pages it came to replace.
 * Documents still need the collection snapshot but have no Model placeholder to
 * measure, so they keep a bounded read.
 */
export function useLibraryPages(
  address: LibraryAddress,
  destination: LibraryDestination,
  scope: LibraryScope,
) {
  const [pageSize, setPageSize] = useState<number | null>(null);
  const [firstRowSize, setFirstRowSize] = useState(0);
  if (pageSize === null && address.section === "docs") setPageSize(UNMEASURED_PAGE_SIZE);
  const measure = useCallback((capacity: number, columns: number) => {
    setPageSize((current) => current ?? capacity);
    setFirstRowSize(columns);
  }, []);
  const limit = pageSize ?? UNMEASURED_PAGE_SIZE;
  const paramsFor = (collection: string | null = address.collection) => ({
    ...scope.filtersFor(collection),
    view: address.view,
    limit,
    sort: address.sort,
  });
  const params = paramsFor();
  const { lookup, resolved } = destination;
  const loaded = useQueryClient().getQueryData(libraryBrowseKeys.pages(params)) !== undefined;
  const folder = loaded && !lookup.error ? lookup.data?.collection : resolved;
  const query = useLibraryBrowse(
    params,
    pageSize !== null && (address.collectionId === null || folder?.path === address.collection),
    firstRowSize,
  );
  const page = query.isPlaceholderData ? undefined : query.data?.pages[0];
  const effectiveDirect = page?.effective_direct ?? params.direct;
  return {
    query,
    page,
    params,
    paramsFor,
    limit,
    measure,
    effectiveDirect,
    includeSubfolders: scope.subtreeRequested || effectiveDirect === false,
  };
}
