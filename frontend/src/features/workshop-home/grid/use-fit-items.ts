import { useLayoutEffect, type RefObject } from "react";
import { PANE_SETTLED_EVENT } from "@/components/use-collections-pane-motion";

/** List rows, grid cards and table rows that a widget body may hold. */
const ITEMS = ":scope ul > li, :scope ol > li, :scope tbody > tr";

/**
 * Show only the entries that fit the box whole. A Home widget has the height
 * its cell gives it, so a list never scrolls inside the cell or shows half a
 * row: it ends on the last entry that fits, and grows back when the cell does.
 */
export function useFitItems(ref: RefObject<HTMLElement | null>) {
  useLayoutEffect(() => {
    const box = ref.current;
    if (!box) return;
    const fit = () => {
      if ("paneMoving" in document.documentElement.dataset) {
        window.addEventListener(PANE_SETTLED_EVENT, fit, { once: true });
        return;
      }
      const items = [...box.querySelectorAll<HTMLElement>(ITEMS)];
      for (const item of items) item.style.display = "";
      const limit =
        box.getBoundingClientRect().bottom - parseFloat(getComputedStyle(box).paddingBottom);
      for (const item of items) {
        if (item.getBoundingClientRect().bottom > limit + 0.5) item.style.display = "none";
      }
    };
    fit();
    const resized = new ResizeObserver(fit);
    resized.observe(box);
    // Entries arrive after the first paint, when each widget's read answers.
    const changed = new MutationObserver((records) => {
      if (records.some((record) => record.type === "childList")) fit();
    });
    changed.observe(box, { childList: true, subtree: true });
    return () => {
      window.removeEventListener(PANE_SETTLED_EVENT, fit);
      resized.disconnect();
      changed.disconnect();
    };
  }, [ref]);
}
