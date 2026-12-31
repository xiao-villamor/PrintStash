import { useCallback, useRef, useState } from "react";
import type { MultipartModelListItem } from "@/types";
import type { SelectedMultipart } from "@/types/library-browse";
import type { LibraryAddress } from "./use-library-address";

/** The multipart sets picked in one folder, view or section; another one starts empty. */
export function useMultipartSelection(
  address: LibraryAddress,
  multipartModels: MultipartModelListItem[],
) {
  const [multipartRows, setMultipartRows] = useState<ReadonlyMap<number, SelectedMultipart>>(
    new Map(),
  );
  const lastMultipart = useRef<number | null>(null);
  const multipartIdentity = JSON.stringify([
    address.view,
    address.collection,
    address.collectionId,
    address.section,
  ]);
  const [multipartScope, setMultipartScope] = useState(multipartIdentity);
  if (multipartScope !== multipartIdentity) {
    setMultipartScope(multipartIdentity);
    if (multipartRows.size > 0) setMultipartRows(new Map());
  }

  function toggleMultipart(id: number, range = false) {
    const anchor = lastMultipart.current;
    const from = anchor === null ? -1 : multipartModels.findIndex((item) => item.id === anchor);
    const to = multipartModels.findIndex((item) => item.id === id);
    const rows =
      range && from >= 0 && to >= 0
        ? multipartModels.slice(Math.min(from, to), Math.max(from, to) + 1)
        : multipartModels.filter((item) => item.id === id);
    lastMultipart.current = id;
    setMultipartRows((current) => {
      const next = new Map(current);
      if (!range && next.has(id)) next.delete(id);
      else for (const row of rows) next.set(row.id, row);
      return next;
    });
  }

  const clear = useCallback(() => {
    setMultipartRows(new Map());
    lastMultipart.current = null;
  }, []);
  const clearItems = useCallback(() => {
    setMultipartRows((current) => (current.size === 0 ? current : new Map()));
  }, []);
  return {
    multipartRows,
    toggleMultipart,
    clear,
    clearItems,
    keepMultipart: setMultipartRows,
    select: (items: SelectedMultipart[]) =>
      setMultipartRows(new Map(items.map((item) => [item.id, item]))),
  };
}
