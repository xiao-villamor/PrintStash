import type { LibraryAccess } from "./use-library-access";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryFolders } from "./use-library-folders";
import type { LibraryPages } from "./use-library-pages";
import type { LibraryReader } from "./use-library-reader";
import type { LibraryResult } from "./use-library-result";

/**
 * Which of the folder's regions are shown, and which hold their place while it
 * loads.
 *
 * `overview` is the large folder view, only for folders whose subtree holds no
 * models yet. While `awaiting`, phones expose neither Create nor the model
 * toolbar: the collection count decides where they belong, and a temporary
 * position would move them under a tap. `parentPath` is the folder whose header
 * and create row are shown until the destination commits.
 */
export interface LibraryFolderLayout {
  overview: boolean;
  reservedCollections: number;
  awaiting: boolean;
  showsScopeToggle: boolean;
  parentPath: string | null;
  showsCreateCard: boolean;
  compactHeader: boolean;
}

/** An unset scope opens the subtree of a folder whose models all live deeper. */
export function describeOnlyFolders(
  address: LibraryAddress,
  pages: LibraryPages,
  { ready, loading, hasMore, total, listing, collection }: LibraryResult,
) {
  const onlyFolders =
    !address.favorites &&
    address.section === "models" &&
    ready &&
    !loading &&
    !pages.includeSubfolders &&
    listing.collections.length > 0 &&
    total === 0 &&
    !hasMore &&
    !address.hasActiveFilters;
  const subtreeHasModels = (collection?.model_count ?? 1) > 0;
  return {
    overview: onlyFolders && !subtreeHasModels,
    opensSubtree: onlyFolders && subtreeHasModels && address.scope !== "here",
  };
}

/**
 * Derive the regions from the displayed snapshot, or from the destination on a
 * first load.
 *
 * Only the initial destination's known children are reserved: during navigation
 * the displayed snapshot owns its geometry until the next one commits, and a
 * disabled root query can still return cached data while a leaf lookup runs. For
 * the same reason a pending lookup never moves the create action.
 */
export function libraryFolderLayout(
  overview: boolean,
  address: LibraryAddress,
  destination: LibraryDestination,
  folders: LibraryFolders,
  { snapshot, collection, listing, loading }: LibraryResult,
  { access, reader }: { access: LibraryAccess; reader: LibraryReader },
): LibraryFolderLayout {
  const reservedCollections =
    !folders.hidden && !overview && loading
      ? ((folders.ready ? folders.pages.data?.pages[0]?.items.length : undefined) ??
        destination.resolved?.child_count ??
        0)
      : 0;
  const hasCollections = listing.collections.length > 0 || reservedCollections > 0;
  const browsing = address.section === "models";
  const awaiting = loading && !folders.capacityReady && !folders.hidden && browsing;
  const parentPath = snapshot ? (collection?.path ?? null) : address.collection;
  const showsCreateCard =
    hasCollections && (snapshot ? reader.canAdminister(collection) : access.canCreateCollection);
  return {
    overview,
    reservedCollections,
    awaiting,
    showsScopeToggle:
      !address.favorites &&
      browsing &&
      (address.scope !== null || (!address.searchQuery && hasCollections)),
    parentPath,
    showsCreateCard,
    compactHeader:
      parentPath === null &&
      (awaiting || showsCreateCard || !access.canCreateCollection || !access.canCreateMultipart),
  };
}
