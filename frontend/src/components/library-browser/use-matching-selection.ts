import { useCallback, useEffect, useRef, useState } from "react";
import {
  MATCHING_ITEMS_LIMIT,
  MatchingItems,
  TooManyMatchingItems,
} from "@/features/library/matching-items";
import type { LibraryEntry } from "@/features/library/navigation-state";
import { isUnknownOutcome } from "@/lib/errors";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { LibraryPages } from "./use-library-pages";

export interface MatchingRead {
  status: "reading" | "interrupted";
  count: number;
  total: number | null;
}

/**
 * Selects every item of the current filters. The read belongs to the visit that
 * asked: leaving it or cancelling drops the answer, and a lost connection keeps
 * what has arrived so the same read can go on.
 */
export function useMatchingSelection(
  entry: LibraryEntry,
  params: LibraryPages["params"],
  onMatches: (matches: MatchingItems) => void,
) {
  const [state, setState] = useState<{ entry: LibraryEntry; read: MatchingRead } | null>(null);
  const active = useRef<{ items: MatchingItems; controller: AbortController } | null>(null);
  const cancelMatching = useCallback(() => {
    active.current?.controller.abort();
    active.current = null;
    setState(null);
  }, []);
  useEffect(() => cancelMatching, [entry, cancelMatching]);

  async function read(items: MatchingItems) {
    const controller = new AbortController();
    active.current?.controller.abort();
    active.current = { items, controller };
    const isCurrent = () => !controller.signal.aborted && entry.session === getSessionVersion();
    const show = (status: MatchingRead["status"]) =>
      setState({ entry, read: { status, count: items.count, total: items.total } });
    show("reading");
    try {
      await items.readOn(controller.signal, () => {
        if (isCurrent()) show("reading");
      });
      if (!isCurrent()) return;
      cancelMatching();
      onMatches(items);
      toast.info(uiText("library.matchingSelected", { count: items.count }));
    } catch (error) {
      if (!isCurrent()) return;
      if (error instanceof TooManyMatchingItems) {
        cancelMatching();
        toast.error(
          uiText("library.tooManyMatching", {
            count: formatNumber(error.total),
            limit: formatNumber(MATCHING_ITEMS_LIMIT),
          }),
        );
        return;
      }
      if (isUnknownOutcome(error)) show("interrupted");
      else cancelMatching();
      toast.error(error);
    }
  }
  return {
    matchingRead: state?.entry === entry ? state.read : null,
    selectMatching: () => read(new MatchingItems(params)),
    resumeMatching: () => read(active.current?.items ?? new MatchingItems(params)),
    cancelMatching,
  };
}
