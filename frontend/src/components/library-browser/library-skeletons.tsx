import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  LibraryCardDetailsPlaceholder,
  LibraryPreviewPlaceholder,
} from "@/components/library-card-placeholder";
import { LibraryItems } from "@/components/library-items";
import { Skeleton } from "@/components/ui/skeleton";
import type { LibraryReadingRenderer } from "@/features/library/reading-position";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { UNMEASURED_PAGE_SIZE, viewportPageSize } from "./library-capacity";

/** Reserve the compact metadata line while the collection snapshot loads. */
export function CollectionHeaderSkeleton({ hasDescription = false }: { hasDescription?: boolean }) {
  useUiLocale();
  return (
    <div
      role="status"
      aria-label={uiText("Loading…")}
      className="library-loading-placeholder w-full min-w-0"
    >
      {hasDescription && (
        <div className="mb-1 flex h-[18px] items-center">
          <Skeleton className="h-3 w-60 max-w-full" />
        </div>
      )}
      <div className="collection-header-meta-placeholder">
        <Skeleton className="h-3 w-60 max-w-full" />
      </div>
    </div>
  );
}

const SKELETON_ROWS = 2;

/**
 * Two full rows of loading cards: a partial last row reads as content, not as
 * loading. They measure how many Models fill the viewport, one frame after the
 * reserved collection strip has settled its columns, so an early nested-folder
 * request still fills it. Hosts without layout, and hidden surfaces, report the
 * bounded fallback instead.
 *
 * `onRetire` receives the last painted positions, because earlier siblings may
 * already have changed layout during the commit that retires the placeholder. One
 * suppressed by a fast load never established a position and reports none, so
 * cards never travel from a stale placeholder.
 */
export function ModelGridSkeleton({
  compact = false,
  onRetire,
  onCapacityChange,
}: {
  compact?: boolean;
  onRetire?: (rects: readonly DOMRect[]) => void;
  onCapacityChange?: (capacity: number, columns: number) => void;
}) {
  useUiLocale();
  const [scrollNode, setScrollNode] = useState<HTMLDivElement | null>(null);
  const scroll = useMemo(() => ({ current: scrollNode }), [scrollNode]);
  const renderers = useRef(new Map<string, LibraryReadingRenderer>());
  const [columns, setColumns] = useState(4);
  const capacityFrame = useRef<number | null>(null);
  const receiveColumns = useCallback(
    (count: number) => {
      setColumns(count);
      if (capacityFrame.current !== null) cancelAnimationFrame(capacityFrame.current);
      capacityFrame.current = requestAnimationFrame(() => {
        if (scrollNode?.isConnected)
          onCapacityChange?.(viewportPageSize(scrollNode, count, "[data-library-key]"), count);
      });
    },
    [onCapacityChange, scrollNode],
  );
  useLayoutEffect(
    () => () => {
      if (capacityFrame.current !== null) cancelAnimationFrame(capacityFrame.current);
    },
    [],
  );
  useLayoutEffect(() => {
    if (scrollNode?.clientWidth === 0) onCapacityChange?.(UNMEASURED_PAGE_SIZE, 0);
  }, [onCapacityChange, scrollNode]);
  const cards = useMemo(
    () => Array.from({ length: columns * SKELETON_ROWS }, (_, index) => index),
    [columns],
  );
  useLayoutEffect(() => {
    if (!scrollNode || !onRetire) return;
    let rects: readonly DOMRect[] = [];
    const measure = () => {
      rects = Array.from(scrollNode.querySelectorAll("[data-library-key]")).map((node) =>
        node.getBoundingClientRect(),
      );
    };
    let tick = requestAnimationFrame(measure);
    const schedule = () => {
      cancelAnimationFrame(tick);
      tick = requestAnimationFrame(measure);
    };
    const observer = "ResizeObserver" in globalThis ? new ResizeObserver(schedule) : null;
    observer?.observe(scrollNode);
    window.addEventListener("scroll", schedule, true);
    return () => {
      cancelAnimationFrame(tick);
      observer?.disconnect();
      window.removeEventListener("scroll", schedule, true);
      const grid = scrollNode.querySelector(".library-loading-placeholder");
      if (!grid || Number(getComputedStyle(grid).opacity) === 0) {
        onRetire([]);
        return;
      }
      onRetire(rects);
    };
  }, [scrollNode, onRetire]);
  return (
    <div
      ref={setScrollNode}
      role="status"
      aria-label={uiText("Loading...")}
      className={compact ? "p-3" : "px-4 pb-4 pt-3 sm:px-6 sm:pb-6"}
    >
      {scrollNode && (
        <LibraryItems
          items={cards}
          onColumnsChange={receiveColumns}
          itemKey={(index) => `skeleton:${index}`}
          scrollRef={scroll}
          readingRenderers={renderers}
          readingId="skeleton"
          layout="grid"
          className="library-loading-placeholder"
          compact={compact}
          virtualize={false}
          renderItem={() => (
            <div
              className="library-model-card flex h-full flex-col overflow-hidden rounded-md border border-border bg-card"
              aria-hidden
            >
              <div className="library-preview">
                <LibraryPreviewPlaceholder />
              </div>
              <LibraryCardDetailsPlaceholder />
            </div>
          )}
        />
      )}
    </div>
  );
}
