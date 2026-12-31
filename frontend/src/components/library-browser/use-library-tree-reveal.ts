import { useEffect, useState } from "react";
import { useLocation } from "@tanstack/react-router";
import { treeModelFolderHref } from "@/features/library/collection-navigation";
import { libraryReadingSelector } from "@/features/library/reading-position";
import { useRouter } from "@/lib/navigation";
import { DURATION } from "@/lib/overlay";
import type { OutlinerModelRead } from "@/types";
import type { LibraryAddress } from "./use-library-address";
import type { LibraryInspection } from "./use-library-inspection";
import type { LibraryPages } from "./use-library-pages";
import type { LibraryResult } from "./use-library-result";
import type { LibrarySurface } from "./use-library-surface";

/** A Model's card, wherever the virtual list has placed it. */
export function findLibraryCard(content: HTMLElement | null, key: string) {
  const anchor = content?.querySelector<HTMLElement>(libraryReadingSelector(key)) ?? null;
  return { anchor, card: anchor?.closest<HTMLElement>("[data-library-key]") ?? anchor };
}

/**
 * Opening a Model from the tree brings its card into view, reading further pages
 * when needed, then inspects it. In another folder the request travels with the
 * history entry.
 *
 * A mounted card can open while the virtual list is still measuring. The dock can
 * then change the grid's column count and remount that row, so the same card is
 * centered and highlighted again once its final geometry is available.
 */
export function useLibraryTreeReveal(
  address: LibraryAddress,
  { query }: LibraryPages,
  { entry, snapshot, ready, hasMore, listing: { models } }: LibraryResult,
  { content, renderers }: LibrarySurface,
  { intent, open, moving, inspectModel }: LibraryInspection,
) {
  const router = useRouter();
  const historyModelId = useLocation({ select: (location) => location.state.treeModelId });
  const [handledEntry, setHandledEntry] = useState<string | null>(null);
  const [request, setRequest] = useState<{
    id: number;
    entryKey: string;
    opener: HTMLElement;
  } | null>(null);
  const [focus, setFocus] = useState<{ id: number; entryKey: string } | null>(null);
  const localRequest = request?.entryKey === entry.key ? request : null;
  const revealId =
    localRequest?.id ??
    (handledEntry !== entry.key && Number.isSafeInteger(historyModelId)
      ? historyModelId
      : undefined);
  useEffect(() => {
    if (revealId === undefined || !ready || snapshot?.entry !== entry) return;

    function finish() {
      setRequest(null);
      setHandledEntry(entry.key);
    }
    if (!models.some(({ id }) => id === revealId)) {
      if (hasMore && !query.isFetching && !query.isFetchNextPageError) {
        void query.loadMore();
      } else if (!hasMore || query.isFetchNextPageError) {
        const frame = requestAnimationFrame(finish);
        return () => cancelAnimationFrame(frame);
      }
      return;
    }
    const id = revealId;
    const key = `/models/${id}`;
    const element = content.current;
    if (!element) return;
    let frame = 0;
    function reveal() {
      const { anchor, card } = findLibraryCard(element, key);
      if (!card && renderers.current.get("models")?.reveal(key) === "pending") {
        frame = requestAnimationFrame(reveal);
        return;
      }
      if (card) {
        card.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
        const originalOpener = localRequest?.opener;
        const treeOpener = originalOpener?.isConnected
          ? originalOpener
          : document.querySelector<HTMLElement>(
              `[data-collections-pane][data-open="true"] [data-outliner-entry="${CSS.escape(key)}"]`,
            );
        if (treeOpener && document.activeElement === document.body)
          treeOpener.focus({ preventScroll: true });
        inspectModel(id, treeOpener ?? anchor, "collections");
        setFocus({ id, entryKey: entry.key });
      }
      finish();
    }
    frame = requestAnimationFrame(reveal);
    return () => cancelAnimationFrame(frame);
  }, [
    ready,
    entry,
    hasMore,
    inspectModel,
    query,
    revealId,
    snapshot,
    localRequest,
    models,
    content,
    renderers,
  ]);

  useEffect(() => {
    if (focus?.entryKey !== entry.key || focus?.id !== intent?.id || !open || moving) return;
    const key = `/models/${focus.id}`;
    let frame = 0;
    let highlightTimer: number | undefined;
    let highlighted: HTMLElement | undefined;
    function center() {
      const { card } = findLibraryCard(content.current, key);
      if (!card) {
        if (renderers.current.get("models")?.reveal(key) === "pending") {
          frame = requestAnimationFrame(center);
        }
        return;
      }
      card.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
      card.classList.add("library-tree-spotlight");
      highlighted = card;
      highlightTimer = window.setTimeout(() => setFocus(null), DURATION.slow);
    }
    frame = requestAnimationFrame(center);
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(highlightTimer);
      highlighted?.classList.remove("library-tree-spotlight");
    };
  }, [entry.key, intent?.id, moving, open, focus, content, renderers]);

  return function openTreeModel(model: OutlinerModelRead, opener: HTMLElement) {
    opener.focus({ preventScroll: true });
    if (
      address.section === "models" &&
      address.view !== "multipart" &&
      !address.searchQuery &&
      !address.narrowed &&
      model.collection_id === address.collectionId &&
      model.collection === address.collection
    ) {
      setRequest({ id: model.id, entryKey: entry.key, opener });
      return;
    }
    router.push(treeModelFolderHref(model, address), { state: { treeModelId: model.id } });
  };
}
