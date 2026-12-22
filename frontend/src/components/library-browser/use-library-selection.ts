import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { getSessionVersion } from "@/lib/session-transport";
import type { CollectionNodeRead } from "@/types";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryPages } from "./use-library-pages";
import type { LibraryListing } from "./use-library-snapshot";
import { useMatchingSelection } from "./use-matching-selection";
import { useModelSelection } from "./use-model-selection";
import { useMultipartSelection } from "./use-multipart-selection";

export type LibrarySelection = ReturnType<typeof useLibrarySelection>;

/**
 * Multi-select for batch actions. The selected set is view-independent so it
 * survives load-more and search; backend per-model RBAC makes cross-collection
 * selections safe. Opening another folder clears its Models, so a hidden
 * off-screen selection doesn't linger. Selected folders are kept as the rows they
 * were picked from: they may leave the view and still need their names and paths.
 *
 * `displays` tells whether the visit a command started from is still on screen.
 */
export function useLibrarySelection(
  entry: LibraryEntry,
  address: LibraryAddress,
  listing: LibraryListing,
  params: LibraryPages["params"],
) {
  const { models, multipartModels, collections } = listing;
  const [collectionRows, setCollectionRows] = useState<ReadonlyMap<number, CollectionNodeRead>>(
    new Map(),
  );
  const [started, setStarted] = useState(false);
  const {
    clear: clearModels,
    clearItems: clearModelItems,
    dropImplied,
    select: selectModels,
    ...pickedModels
  } = useModelSelection(listing, collectionRows, setCollectionRows);
  const {
    clear: clearMultipart,
    clearItems: clearMultipartItems,
    select: selectMultipart,
    ...pickedMultipart
  } = useMultipartSelection(address, multipartModels);
  const displayedEntry = useRef<LibraryEntry | null>(entry);
  useLayoutEffect(() => {
    displayedEntry.current = entry;
    return () => {
      displayedEntry.current = null;
    };
  }, [entry]);
  const displays = (origin: LibraryEntry) => displayedEntry.current === origin;
  const matching = useMatchingSelection(
    params,
    () => displays(entry) && entry.session === getSessionVersion(),
    (matches, multipart) => {
      selectModels(matches, collectionRows.values());
      selectMultipart(multipart);
    },
  );

  const start = useCallback(() => setStarted(true), []);
  const clear = useCallback(() => {
    clearModels();
    clearMultipart();
    setCollectionRows(new Map());
    setStarted(false);
  }, [clearModels, clearMultipart]);
  const clearItems = useCallback(() => {
    clearModelItems();
    clearMultipartItems();
  }, [clearModelItems, clearMultipartItems]);

  function toggleCollection(id: number) {
    const row = collections.find((collection) => collection.id === id);
    if (row && !collectionRows.has(id)) dropImplied(row);
    setCollectionRows((previous) => {
      const next = new Map(previous);
      if (next.has(id)) next.delete(id);
      else if (row) next.set(id, row);
      return next;
    });
  }
  function selectVisible() {
    selectMultipart(multipartModels);
    selectModels(models, collections);
    setCollectionRows(new Map(collections.map((collection) => [collection.id, collection])));
  }

  const selectedCollections = useMemo(() => [...collectionRows.values()], [collectionRows]);
  const count =
    pickedModels.modelIds.size + collectionRows.size + pickedMultipart.multipartRows.size;
  return {
    ...pickedModels,
    ...pickedMultipart,
    ...matching,
    active: started || count > 0,
    count,
    collectionRows,
    selectedCollections,
    displays,
    start,
    clear,
    clearItems,
    toggleCollection,
    selectVisible,
    keepCollections: setCollectionRows,
  };
}
