import { type RefObject, useEffect, useRef, useState } from "react";

/** The --duration-* scale from styles.css, in milliseconds. */
export const DURATION = { press: 150, fast: 200, slow: 300 } as const;

export const bottomSheetMotion =
  "transition-transform duration-slow ease-settle data-[state=closed]:translate-y-full motion-reduce:transition-opacity motion-reduce:data-[state=closed]:translate-y-0 motion-reduce:data-[state=closed]:opacity-0";

/**
 * Keeps an overlay mounted during its exit transition. `state` drives
 * data-state CSS; opening is deferred so the browser paints the closed styles.
 *
 * Both outputs are derived from `open` during render, so an overlay mounts in
 * the same commit that opens it. The two pieces of state are the transitions
 * themselves — the frame the enter styles land on, and the exit window that
 * outlives `open` — and only their timer callbacks write them.
 *
 * `continues` starts an overlay mounted open as already entered, for one that
 * replaces an overlay on screen. Later openings play the entrance.
 */
export function useMountTransition(open: boolean, exitMs: number, continues = false) {
  const [entered, setEntered] = useState(open && continues);
  const [exiting, setExiting] = useState(false);
  const [previousOpen, setPreviousOpen] = useState(open);

  if (previousOpen !== open) {
    setPreviousOpen(open);
    // Re-arm the enter transition on open; hold the panel in the tree while the
    // exit transition plays on close.
    setEntered(false);
    setExiting(!open);
  }

  useEffect(() => {
    if (!open) return;
    const raf = requestAnimationFrame(() => requestAnimationFrame(() => setEntered(true)));
    return () => cancelAnimationFrame(raf);
  }, [open]);

  useEffect(() => {
    if (open || !exiting) return;
    const timer = window.setTimeout(() => setExiting(false), exitMs);
    return () => window.clearTimeout(timer);
  }, [open, exiting, exitMs]);

  return { mounted: open || exiting, state: open && entered ? "open" : "closed" } as const;
}

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

type OverlayLayer = { panel: HTMLElement | null };
const layers: OverlayLayer[] = [];
let previousBodyOverflow = "";

/**
 * Shared dialog behavior: Escape closes, Tab is trapped inside the panel,
 * body scroll locks, and focus returns to the opener on close.
 */
export function useOverlayBehavior(
  open: boolean,
  onClose: () => void,
  panelRef: RefObject<HTMLElement | null>,
) {
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  }, [onClose]);

  useEffect(() => {
    if (!open) return;
    const restoreTo = document.activeElement;
    const panel = panelRef.current;
    const layer = { panel };
    if (layers.length === 0) {
      previousBodyOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";
    }
    layers.push(layer);
    const initial = panel?.querySelector<HTMLElement>("[autofocus], [data-autofocus]") ?? panel;
    initial?.focus({ preventScroll: true });

    function onKey(e: KeyboardEvent) {
      if (layers.at(-1) !== layer || e.defaultPrevented) return;
      if (e.key === "Escape") {
        // An open native select owns this Escape; closing it keeps the dialog open.
        if (CSS.supports("selector(:open)") && panel?.querySelector("select:open")) return;
        e.preventDefault();
        e.stopPropagation();
        close.current();
        return;
      }
      if (e.key !== "Tab") return;
      const items = panel?.querySelectorAll<HTMLElement>(FOCUSABLE);
      if (!items || items.length === 0) {
        e.preventDefault();
        return;
      }
      const first = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (e.shiftKey && (active === first || active === panel || !panel?.contains(active))) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && (active === last || !panel?.contains(active))) {
        e.preventDefault();
        first.focus();
      }
    }

    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
      const wasTop = layers.at(-1) === layer;
      const index = layers.indexOf(layer);
      if (index !== -1) layers.splice(index, 1);
      if (layers.length === 0) document.body.style.overflow = previousBodyOverflow;
      const remaining = layers.at(-1)?.panel;
      if (
        wasTop &&
        restoreTo instanceof HTMLElement &&
        restoreTo.isConnected &&
        (!remaining || remaining.contains(restoreTo))
      ) {
        // Rotation can move the trigger into a different scroll container.
        // Let the browser reveal it when returning keyboard focus.
        restoreTo.focus();
      }
    };
  }, [open, panelRef]);
}
