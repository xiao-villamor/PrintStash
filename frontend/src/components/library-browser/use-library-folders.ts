import { useCallback } from "react";
import { useCollectionReadmeRenderer } from "@/components/use-collection-readme-renderer";
import { useCollectionChildren, useCollectionReadme, useCollectionSearch } from "@/lib/queries";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryDestination } from "./use-library-destination";
import type { LibraryPages } from "./use-library-pages";

export type LibraryFolders = ReturnType<typeof useLibraryFolders>;

/**
 * The folder's own children and description, or the folders matching a search. A
 * filter's matches come from the whole subtree, so its folders are `hidden` from
 * the result.
 *
 * The description is read alongside the folder page, before the destination
 * commits: inserted after its cards, it would move the whole browsing surface. A
 * destination named by id also reads its children alongside the lookup; the
 * server authorizes the child page itself, and nothing renders until the lookup
 * confirms the destination (`ready`).
 *
 * The Model area is measured once the collection strip above it is reserved. The
 * authorized lookup is enough for that, except where a search or a description
 * needs its actual content first.
 */
export function useLibraryFolders(
  { collection: path, collectionId, searchQuery, narrowed }: LibraryAddress,
  destination: LibraryDestination,
  measure: LibraryPages["measure"],
) {
  const folder = destination.collection;
  const described = folder?.has_readme ?? false;
  const readme = useCollectionReadme(folder?.id ?? null, { enabled: described });
  const readmeRenderer = useCollectionReadmeRenderer(described);
  const searching = searchQuery !== undefined;
  const matches = useCollectionSearch(searchQuery ?? "", "view", { enabled: searching });
  const parentId = path === null ? null : (folder?.id ?? collectionId);
  const children = useCollectionChildren(parentId, {
    enabled: !searching && (path === null || parentId !== null),
  });
  const pages = searching ? matches : children;
  const settled = pages.data !== undefined && !pages.isPlaceholderData;
  const ready = settled && (searching || path === null || folder !== null);
  const capacityReady =
    ready || (!searching && destination.resolved !== undefined && !destination.resolved.has_readme);
  const receiveCapacity = useCallback(
    (capacity: number, columns: number) => {
      if (capacityReady) measure(capacity, columns);
    },
    [capacityReady, measure],
  );
  return {
    pages,
    settled,
    ready,
    hidden: narrowed,
    descriptionReady: !described || (!readme.isPending && !readmeRenderer.isPending),
    capacityReady,
    receiveCapacity,
  };
}
