import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Localized } from "@/components/ui/localized";
import { useCollectionsPaneOpen } from "@/lib/collections-pane-context";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import type { LibraryFolders } from "./use-library-folders";
import type { LibraryPages } from "./use-library-pages";
import type { LibraryResult } from "./use-library-result";

function LoadMore({
  hasMore,
  loading,
  failed = false,
  paused = false,
  onClick,
  folders = false,
}: {
  hasMore: boolean;
  paused?: boolean;
  loading: boolean;
  failed?: boolean;
  onClick: () => void;
  folders?: boolean;
}) {
  useUiLocale();
  const paneOpen = useCollectionsPaneOpen();
  const layoutKey = paneOpen ?? true;
  const sentinel = useRef<HTMLDivElement>(null);
  const load = useRef(onClick);
  useLayoutEffect(() => {
    load.current = onClick;
  });
  const [awaitScroll, setAwaitScroll] = useState(true);
  const [readingLayout, setReadingLayout] = useState(layoutKey);
  if (readingLayout !== layoutKey) {
    setReadingLayout(layoutKey);
    setAwaitScroll(true);
  }
  if (paused && !awaitScroll) setAwaitScroll(true);
  useEffect(() => {
    if (!awaitScroll || paused) return;
    const main = sentinel.current?.closest("main");
    if (!main) return;
    const resume = (event: Event) => {
      if (event instanceof KeyboardEvent && !["PageDown", "End", "ArrowDown"].includes(event.key))
        return;
      setAwaitScroll(false);
    };
    main.addEventListener("wheel", resume, { passive: true });
    main.addEventListener("touchmove", resume, { passive: true });
    main.addEventListener("scroll", resume, { capture: true, passive: true });
    main.addEventListener("keydown", resume);
    return () => {
      main.removeEventListener("wheel", resume);
      main.removeEventListener("touchmove", resume);
      main.removeEventListener("scroll", resume, true);
      main.removeEventListener("keydown", resume);
    };
  }, [awaitScroll, paused]);
  const automatic = "IntersectionObserver" in globalThis && !failed && !paused && !awaitScroll;
  const mayLoad = useRef(false);
  useLayoutEffect(() => {
    mayLoad.current = automatic && hasMore && !loading;
  });
  useEffect(() => {
    const main = sentinel.current?.closest("main");
    if (!main || !hasMore || loading || failed || paused || !awaitScroll) return;
    let filling = false;
    const fill = () => {
      const table = main.querySelector<HTMLElement>("[data-library-list]");
      const tableScrollable = table !== null && table.scrollHeight > table.clientHeight + 1;
      if (
        !filling &&
        !tableScrollable &&
        main.clientHeight > 0 &&
        main.scrollHeight <= main.clientHeight + 1
      ) {
        filling = true;
        load.current();
      }
    };
    fill();
    if (!("ResizeObserver" in globalThis)) return;
    const observer = new ResizeObserver(fill);
    observer.observe(main);
    return () => observer.disconnect();
  }, [awaitScroll, failed, hasMore, loading, paused, layoutKey]);
  useEffect(() => {
    const element = sentinel.current;
    if (!automatic || !hasMore || loading || element === null) return;
    const observer = new IntersectionObserver((entries) => {
      if (mayLoad.current && entries.some((entry) => entry.isIntersecting)) {
        mayLoad.current = false;
        load.current();
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [automatic, hasMore, loading]);
  if (!hasMore) return null;
  return (
    <Localized>
      <div
        data-library-pagination={folders ? "folders" : "models"}
        className="relative flex justify-center mt-6 pb-6"
      >
        {"IntersectionObserver" in globalThis && (
          <div
            ref={sentinel}
            data-load-more-sentinel
            aria-hidden
            className="library-load-more-sentinel pointer-events-none absolute bottom-0 w-full"
          />
        )}
        <div className="flex h-9 items-center justify-center">
          {loading ? (
            <span role="status" className="text-xs text-muted-foreground">
              {uiText("Loading...")}
            </span>
          ) : failed ? (
            <Button variant="outline" onClick={onClick}>
              {uiText("Retry")}
            </Button>
          ) : null}
        </div>
      </div>
    </Localized>
  );
}

/**
 * The foot of the grid: the next page of folders and the next page of Models.
 *
 * A page loads as the list is scrolled toward its end: a sentinel reaching 600px
 * above the end starts the read before the reader gets there. Observing reports
 * the current state at once, so a list shorter than the reach keeps loading until
 * it fills it. A failed read retires the observer and offers an explicit retry,
 * so a sentinel still in view cannot retry without end.
 *
 * The measured first batch already fills the viewport, so later pages wait for
 * the reader to scroll; a restored near-end sentinel cannot fetch an unvisited
 * cursor on its own. Any scroll counts, captured from inner scrollers too,
 * because scrollbar dragging and assistive scrolling send no wheel or key event.
 * A short first page has no scrollbar to move: only that viewport is filled
 * without scrolling.
 *
 * The foot keeps one height for idle, loading and retry, and a blocked
 * continuation pauses instead of unmounting, so nothing moves through a refresh.
 */
export function LibraryPagination({
  result: { snapshot, ready, hasMore, refreshing, continuationBlocked },
  pages: { query },
  folders: { pages: folderPages },
  restoring,
}: {
  result: LibraryResult;
  pages: LibraryPages;
  folders: LibraryFolders;
  restoring: boolean;
}) {
  const paused = restoring || !ready;
  const loading = query.isFetchingNextPage || !ready;
  return (
    <>
      <LoadMore
        paused={paused}
        hasMore={snapshot?.moreFolders ?? false}
        loading={folderPages.isFetchingNextPage || refreshing !== null}
        failed={folderPages.isFetchNextPageError}
        onClick={() => {
          if (refreshing === null) void folderPages.fetchNextPage();
        }}
        folders
      />
      <LoadMore
        paused={paused || continuationBlocked}
        hasMore={hasMore}
        loading={loading}
        failed={query.isFetchNextPageError}
        onClick={() => {
          if (hasMore && !loading && !continuationBlocked) void query.loadMore();
        }}
      />
    </>
  );
}
