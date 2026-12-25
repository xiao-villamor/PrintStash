import { useState } from "react";
import type { CollectionNodeRead, ModelListItem } from "@/types";

export type MultipartDraft = ReturnType<typeof useMultipartDraft>;

/**
 * A new multipart set keeps the folder, parts and return address it was opened
 * with, even while the background lookup is unsettled.
 */
export function useMultipartDraft(collection: CollectionNodeRead | null, returnTo: string) {
  const [draft, setDraft] = useState<{
    open: boolean;
    intent: number;
    collection: CollectionNodeRead | null;
    models: ModelListItem[];
    returnTo: string;
  } | null>(null);
  return {
    draft,
    start(models: ModelListItem[] = []) {
      setDraft((previous) => ({
        open: true,
        intent: (previous?.intent ?? 0) + 1,
        collection,
        models,
        returnTo,
      }));
    },
    close() {
      setDraft((current) => (current ? { ...current, open: false } : null));
    },
  };
}
