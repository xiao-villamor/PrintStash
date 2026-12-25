import { useEffect, useLayoutEffect, useRef } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  QUIET_CADENCE,
  afterSettle,
  scrollQuietWait,
  settleDelay,
} from "@/features/library/authority";
import { queryKeys } from "@/lib/query-client";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

/**
 * Reconcile changed pages in the background, including stale continuations.
 * Reading-position recovery reloads only the previously visited pages and
 * restores the visible anchor. Selection postpones reordering until it ends.
 *
 * Replacing the pages renders every card, so the swap waits for the reader to
 * stop scrolling. The timer survives renders by reading the latest refresh
 * through a ref. A refresh can fail into "stale" before React commits its
 * "pending" state, so each stale attempt re-arms the timer rather than relying on
 * the flag toggling.
 */
export function useLibrarySettling(
  { entry, snapshot, authority, refreshing, refresh, bindQuietRefresh }: LibraryResult,
  { content, reading }: LibrarySurface,
  { pagesStale, selecting }: { pagesStale: boolean; selecting: boolean },
) {
  const queryClient = useQueryClient();
  const settlesByItself =
    !selecting &&
    !authority.authorizationChanged &&
    ((refreshing === null && (authority.refreshRequired || pagesStale)) ||
      refreshing?.status === "stale");
  const staleRefresh = refreshing?.status === "stale" ? refreshing : null;
  const settleCadence = useRef(QUIET_CADENCE);
  const settleNow = useRef<() => void>(() => undefined);
  useLayoutEffect(() => {
    settleNow.current = () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.outliner });
      void (snapshot?.entry === entry ? reading.refresh(refresh) : refresh());
    };
  });
  useEffect(() => {
    if (!settlesByItself) return;
    const { interval, wait } = settleDelay(settleCadence.current, Date.now());
    const main = content.current;
    let scrolledAt = Number.NEGATIVE_INFINITY;
    const onScroll = () => {
      scrolledAt = Date.now();
    };
    main?.addEventListener("scroll", onScroll, { capture: true, passive: true });
    let timer: ReturnType<typeof setTimeout>;
    const settle = () => {
      const quiet = scrollQuietWait(scrolledAt, Date.now());
      if (quiet > 0) {
        timer = setTimeout(settle, quiet);
        return;
      }
      settleCadence.current = afterSettle(interval, Date.now());
      settleNow.current();
    };
    timer = setTimeout(settle, wait);
    return () => {
      clearTimeout(timer);
      main?.removeEventListener("scroll", onScroll, true);
    };
  }, [settlesByItself, staleRefresh, content]);

  useLayoutEffect(() => bindQuietRefresh(() => reading.refresh(refresh)));
}
