import { useState } from "react";
import { FOLDER_ENTRANCE_MS } from "@/lib/folder-transition";
import { useEntranceWindow } from "@/lib/entrance-window";
import { arrivingKeys } from "@/lib/library-arrivals";
import { DURATION } from "@/lib/overlay";
import type { LibraryResult } from "./use-library-result";

const NO_ARRIVALS: ReadonlySet<string> = new Set();

export type LibraryArrivals = ReturnType<typeof useLibraryArrivals>;

/**
 * What turned up since this view was last read eases in once; everything already
 * on screen keeps its place. A different folder, filter or sort starts a new
 * reading: its results settle in together instead, including cached visits.
 *
 * A card that later remounts (scrolled back into view, or a reflowed row) is not
 * an arrival and keeps its place.
 */
export function useLibraryArrivals({ snapshot, listing: { shownKeys } }: LibraryResult) {
  const href = snapshot?.entry.href ?? null;
  const identity = `${href ?? ""}:${snapshot?.items.length ? "populated" : "empty"}`;
  const entrance = useEntranceWindow(identity, snapshot ? true : null, FOLDER_ENTRANCE_MS);
  const [arrival, setArrival] = useState<{
    href: string | null;
    keys: ReadonlySet<string>;
    arriving: ReadonlySet<string> | null;
  }>(() => ({ href, keys: new Set(shownKeys), arriving: null }));
  if (href !== null) {
    if (arrival.href !== href) {
      setArrival({ href, keys: new Set(shownKeys), arriving: null });
    } else if (
      shownKeys.length !== arrival.keys.size ||
      shownKeys.some((key) => !arrival.keys.has(key))
    ) {
      const arriving = arrivingKeys(arrival.keys, shownKeys);
      setArrival({
        href,
        keys: new Set(shownKeys),
        arriving: arriving.size > 0 ? arriving : null,
      });
    }
  }
  const arriving = useEntranceWindow(arrival, arrival.arriving, DURATION.fast) ?? NO_ARRIVALS;
  return { identity, entering: entrance !== null, arriving };
}
