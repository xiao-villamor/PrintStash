import { printableSections, usePrintable } from "@/features/library/printable";
import { ANY_READY } from "@/features/library/ready-filter";
import type { PrintableGroup } from "@/types/printable";
import type { LibraryAddress } from "./use-library-address";

const PAGE = 30;

export type LibraryReady = ReturnType<typeof useLibraryReady>;

/**
 * What a free printer can start under the Library's folder, search and filters.
 * It reads only while the filter is on, and like every other filter it covers
 * the folder's whole subtree.
 */
export function useLibraryReady(address: LibraryAddress) {
  const active = address.ready !== null && address.section === "models";
  const params = (group: PrintableGroup) => ({
    ...address.baseFilters,
    collection: address.collection ?? undefined,
    q: address.searchQuery,
    sort: address.sort,
    limit: PAGE,
    ready: address.ready ?? ANY_READY,
    group,
  });
  const ready = usePrintable(params("ready"), active);
  const check = usePrintable(params("check"), active);
  return { active, ready, check, sections: printableSections(ready.items, check.items) };
}
