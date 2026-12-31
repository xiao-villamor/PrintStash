import { useCallback, useEffect, useRef, useState } from "react";
import { LibraryFindBar } from "@/components/library-find-bar";
import { modalOverlayOpen } from "@/lib/keyboard-commands";
import type { ModelListItem } from "@/types";
import type { LibrarySurface } from "./use-library-surface";
import { findLibraryCard } from "./use-library-tree-reveal";

/**
 * Find within the loaded Models, opened with the browser's own shortcut.
 *
 * The list is virtual, so a match far down is first scrolled into existence and
 * then located. The ring goes on the rounded card, not on the grid cell around
 * it. Closing the bar returns focus to where it was, unless that was the
 * collection itself: ringing the whole collection helps nobody.
 */
export function LibraryFind({
  models,
  available,
  surface: { content, renderers },
}: {
  models: ModelListItem[];
  available: boolean;
  surface: LibrarySurface;
}) {
  const [open, setOpen] = useState(false);
  const highlight = useRef<HTMLElement | null>(null);
  const frame = useRef(0);
  const opener = useRef<HTMLElement | null>(null);
  const reveal = useCallback(
    (id: number | null) => {
      cancelAnimationFrame(frame.current);
      highlight.current?.classList.remove("library-find-current");
      highlight.current = null;
      if (id === null) return;
      const key = `/models/${id}`;
      let attempts = 0;
      function locate() {
        const { card } = findLibraryCard(content.current, key);
        if (card) {
          card.scrollIntoView({ block: "center", inline: "nearest", behavior: "instant" });
          const ringed = card.matches(".library-model-card")
            ? card
            : (card.querySelector<HTMLElement>(".library-model-card") ?? card);
          ringed.classList.add("library-find-current");
          highlight.current = ringed;
          return;
        }
        attempts += 1;
        if (attempts > 60) return;
        renderers.current.get("models")?.reveal(key);
        frame.current = requestAnimationFrame(locate);
      }
      locate();
    },
    [content, renderers],
  );
  useEffect(() => {
    function keydown(event: KeyboardEvent) {
      if (
        event.defaultPrevented ||
        event.isComposing ||
        event.key.toLowerCase() !== "f" ||
        !(event.metaKey || event.ctrlKey) ||
        event.shiftKey ||
        event.altKey ||
        modalOverlayOpen()
      )
        return;
      event.preventDefault();
      setOpen((current) => {
        if (!current)
          opener.current =
            document.activeElement instanceof HTMLElement &&
            document.activeElement !== document.body
              ? document.activeElement
              : null;
        return true;
      });
    }
    window.addEventListener("keydown", keydown);
    return () => window.removeEventListener("keydown", keydown);
  }, []);
  if (!open || !available) return null;
  return (
    <LibraryFindBar
      models={models}
      onReveal={reveal}
      onClose={() => {
        setOpen(false);
        const previous = opener.current;
        opener.current = null;
        if (previous?.isConnected && previous !== content.current)
          previous.focus({ preventScroll: true });
      }}
    />
  );
}
