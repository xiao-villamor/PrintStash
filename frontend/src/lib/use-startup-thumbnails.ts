import { useEffect, type RefObject } from "react";
import { markStartup } from "@/lib/startup-timing";
import { useLibraryStartup } from "@/lib/library-startup-context";

/** Observe the current content only; an absent derivative is a deliberate placeholder. */
export function useStartupThumbnails(
  root: RefObject<HTMLElement | null>,
  ready: boolean,
  hasMedia = false,
) {
  const { settle } = useLibraryStartup();
  useEffect(() => {
    const element = root.current;
    if (!element || !ready) return;
    let frame = 0;
    // Startup readiness, not a running watch: once the first row and the visible
    // media have settled for this destination, stop scanning every mounted card
    // on each image load (a long scroll mounts and loads hundreds).
    let primarySettled = false;
    const stop = () => {
      observer.disconnect();
      element.removeEventListener("load", check, true);
      element.removeEventListener("error", check, true);
      window.removeEventListener("resize", check);
      cancelAnimationFrame(frame);
    };
    const check = () => {
      if (frame) return;
      frame = requestAnimationFrame(() => {
        frame = 0;
        const visibleTop = (node: Element) => {
          const bounds = node.getBoundingClientRect();
          return bounds.width > 0 &&
            bounds.height > 0 &&
            bounds.top < innerHeight &&
            bounds.bottom > 0 &&
            bounds.left < innerWidth &&
            bounds.right > 0
            ? bounds.top
            : null;
        };
        const inViewport = (node: Element) => visibleTop(node) !== null;
        // Hold secondary reads behind the first visible Model row. Measure
        // each card once and retire the row check as soon as it settles.
        if (!primarySettled) {
          const cards = element.querySelectorAll(
            '[data-library-key^="/models/"], [data-library-key^="/multipart-models/"]',
          );
          const visibleCards = [...cards].flatMap((card) => {
            const top = visibleTop(card);
            return top === null ? [] : [{ card, top }];
          });
          const first = Math.min(...visibleCards.map(({ top }) => top));
          if (
            visibleCards.every(({ card, top }) => {
              if (top - first >= 1) return true;
              const thumbnail = card.querySelector("[data-library-thumbnail]");
              const status = thumbnail?.getAttribute("data-library-thumbnail");
              // A missing/failed derivative must not strand the remaining reads.
              if (status === "missing" || status === "failed") return true;
              const image = thumbnail?.querySelector("img");
              return status === "ready" && image?.complete && image.naturalWidth > 0;
            })
          ) {
            settle("primary-media", "ready");
            primarySettled = true;
          }
        }
        const thumbnails = [...element.querySelectorAll("[data-library-thumbnail]")];
        if (hasMedia && thumbnails.length === 0) return;
        // Collection images do not exist until their bounded preview read resolves.
        // Keep secondary requests behind that read as well as the image bytes.
        const previews = [...element.querySelectorAll("[data-library-preview]")].filter(inViewport);
        if (previews.some((preview) => preview.getAttribute("data-library-preview") === "failed")) {
          settle("media", "failed");
          return;
        }
        if (previews.some((preview) => preview.getAttribute("data-library-preview") === "pending"))
          return;
        const visible = thumbnails.filter(inViewport);
        if (
          visible.some((thumbnail) => thumbnail.getAttribute("data-library-thumbnail") === "failed")
        ) {
          settle("media", "failed");
          return;
        }
        const complete = visible.every((thumbnail) => {
          const status = thumbnail.getAttribute("data-library-thumbnail");
          if (status === "missing") return true;
          const image =
            thumbnail instanceof HTMLImageElement ? thumbnail : thumbnail.querySelector("img");
          if (status !== "ready" || !image?.complete || image.naturalWidth <= 0) return false;
          // ProtectedThumbnail publishes ready only after decoding this source.
          // Decoding again here made every() serialize images across animation
          // frames, although their bytes were already ready for painting.
          return true;
        });
        if (complete) {
          settle("media", "ready");
          if (
            visible.every(
              (thumbnail) => thumbnail.getAttribute("data-library-thumbnail") === "ready",
            )
          )
            markStartup("library-thumbnails");
          if (primarySettled) stop();
        }
      });
    };
    const observer = new MutationObserver(check);
    observer.observe(element, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["data-library-thumbnail", "data-library-preview", "src"],
    });
    element.addEventListener("load", check, true);
    element.addEventListener("error", check, true);
    window.addEventListener("resize", check);
    check();
    return stop;
  }, [root, ready, hasMedia, settle]);
}
