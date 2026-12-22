import { useState } from "react";
import { listLibraryPage } from "@/lib/api/library-browse";
import { uiText } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { ModelListItem, MultipartModelListItem } from "@/types";
import type { LibraryPages } from "./use-library-pages";

/** Reads every page of the current filters, and drops the answer once its visit has ended. */
export function useMatchingSelection(
  params: LibraryPages["params"],
  isCurrent: () => boolean,
  onMatches: (models: ModelListItem[], multipart: MultipartModelListItem[]) => void,
) {
  const [selectingMatches, setSelectingMatches] = useState(false);
  async function selectMatching() {
    setSelectingMatches(true);
    try {
      const matches: ModelListItem[] = [];
      const multipart: MultipartModelListItem[] = [];
      let cursor: string | undefined;
      do {
        const page = await listLibraryPage({ ...params, cursor });
        if (!isCurrent()) return;
        multipart.push(
          ...page.items.flatMap((item) => (item.kind === "multipart" ? [item.multipart] : [])),
        );
        matches.push(...page.items.flatMap((item) => (item.kind === "model" ? [item.model] : [])));
        cursor = page.next_cursor ?? undefined;
      } while (cursor !== undefined);
      onMatches(matches, multipart);
      toast.info(uiText("library.matchingSelected", { count: matches.length + multipart.length }));
    } catch (error) {
      if (isCurrent()) toast.error(error);
    } finally {
      if (isCurrent()) setSelectingMatches(false);
    }
  }
  return { selectingMatches, selectMatching };
}
