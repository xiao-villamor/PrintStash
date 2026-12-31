import { useQueryClient } from "@tanstack/react-query";
import { libraryBrowseOptions } from "@/features/library/browse";
import { rememberLibraryView } from "@/features/library/collection-navigation";
import { useLibraryNavigationReads } from "@/features/library/navigation-reads";
import type { LibraryViewMode } from "@/features/library/url";
import { useRouter } from "@/lib/navigation";
import { historyKeys } from "@/lib/search-filters";
import type { ReadyFilter } from "@/types/ready-filter";
import { useIntentPrefetch } from "@/lib/use-intent-prefetch";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryPages } from "./use-library-pages";
import type { LibrarySelection } from "./use-library-selection";

const FILTER_PARAMS = [
  "tag",
  "printer_id",
  "printer_presence",
  "favorites",
  "file_type",
  "material_type",
  "slicer_name",
  "printer_model",
  "revision_status",
  "print_outcome",
  "storage",
  "printed",
  "has_similar_candidates",
  "uploaded_after",
  "uploaded_before",
  "ready",
  "ready_within",
  ...historyKeys,
];

export type LibraryNavigation = ReturnType<typeof useLibraryNavigation>;

/** Moves that leave the current listing behind, so its selected items go with it. */
export function useLibraryNavigation(
  address: LibraryAddress,
  { lookup }: LibraryDestination,
  { paramsFor }: LibraryPages,
  { clearItems }: LibrarySelection,
  readsIntent: boolean,
) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const startReads = useLibraryNavigationReads();
  const prefetchFolder = useIntentPrefetch((path, signal) => {
    if (path === address.collection) return;
    const options = libraryBrowseOptions(paramsFor(path));
    const cancel = () => {
      const query = queryClient.getQueryCache().find({ queryKey: options.queryKey, exact: true });
      if (query && query.getObserversCount() === 0)
        void queryClient.cancelQueries({ queryKey: options.queryKey, exact: true });
    };
    signal.addEventListener("abort", cancel, { once: true });
    void queryClient
      .prefetchInfiniteQuery(options)
      .finally(() => signal.removeEventListener("abort", cancel));
  }, readsIntent);
  return {
    prefetchFolder,
    openCollection(path: string | null, id: number | null = null) {
      if (
        path === address.collection &&
        !lookup.isError &&
        (id === null || id === address.collectionId)
      )
        return;
      startReads(path, paramsFor(path), id);
      clearItems();
      router.push(address.folderHref(path, id));
    },
    changeView(view: LibraryViewMode) {
      rememberLibraryView(view);
      clearItems();
      address.setView(view);
    },
    changeReady(ready: ReadyFilter | null) {
      clearItems();
      address.setReady(ready);
    },
    clearFilters({ keepSearch = false }: { keepSearch?: boolean } = {}) {
      clearItems();
      address.rewrite((params) => {
        for (const key of FILTER_PARAMS) params.delete(key);
        if (keepSearch) return;
        params.delete("q");
        if (address.view === "multipart") params.set("type", "all");
      });
    },
  };
}
