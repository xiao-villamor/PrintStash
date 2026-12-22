import { useLibraryStartup } from "@/lib/library-startup-context";
import { useModelFacets, usePrinters, useTags } from "@/lib/queries";
import type { PrinterRead } from "@/types";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryPages, LibraryScope } from "./use-library-pages";

export type LibraryCatalogs = ReturnType<typeof useLibraryCatalogs>;
export type LibraryFacets = ReturnType<typeof useLibraryFacets>;

/**
 * Tags and printers offered as filters. Both share their cache entry with the
 * other screens that read them, and wait until the Library shows its cards.
 * Only administrators may list printers.
 */
export function useLibraryCatalogs(isAdmin: boolean, initialPrinters: PrinterRead[] = []) {
  const startup = useLibraryStartup();
  const enabled = startup.canLoad("filters");
  const tagsQuery = useTags({ enabled });
  const printers = usePrinters({ enabled: enabled && isAdmin }).data ?? initialPrinters;
  return {
    enabled,
    request: () => startup.request("filters"),
    tags: tagsQuery.data ?? [],
    tagsQuery,
    printers,
  };
}

/**
 * Options and counts describe the whole subtree, so a folder that holds only
 * subfolders still offers every filter that would match inside it.
 */
export function useLibraryFacets(scope: LibraryScope, enabled: boolean) {
  return useModelFacets({ ...scope.filtersFor(), direct: false }, { enabled });
}

/**
 * Revision-status counts for the displayed scope, reusing the subtree's facets
 * when they match. Counts belong to a known total; a pending or refused read
 * shows none.
 */
export function useLibraryStatusCounts(
  address: LibraryAddress,
  scope: LibraryScope,
  { page, effectiveDirect }: LibraryPages,
  { facets, enabled }: { facets: LibraryFacets; enabled: boolean },
) {
  const filtering = address.structured.revision_status.length > 0;
  const reusesFacets = effectiveDirect === false && !filtering;
  const own = useModelFacets(
    { ...scope.filtersFor(), direct: effectiveDirect, revision_status: undefined },
    { enabled: enabled && address.section === "models" && !!page && !reusesFacets },
  );
  const source = reusesFacets ? facets : own;
  return (total: number | undefined) => {
    const counts = total !== undefined && !source.isPlaceholderData ? source.data : undefined;
    return {
      counts: counts?.revision_status,
      total: filtering ? counts?.printed.reduce((sum, item) => sum + item.count, 0) : total,
    };
  };
}
