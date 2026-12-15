import { useEffect, useEffectEvent, useRef } from "react";

import { Skeleton } from "@/components/ui/skeleton";

/**
 * The nearest ancestor that scrolls (the page container on Statistics), or
 * the viewport. Against the viewport, content inside a scrolling box is
 * clipped by that box, so the look-ahead margin would admit nothing early.
 */
function scroller(node: Element): Element | null {
  for (let at = node.parentElement; at; at = at.parentElement) {
    if (/(auto|scroll)/.test(getComputedStyle(at).overflowY)) return at;
  }
  return null;
}

/**
 * Sits after a partly drawn list and calls `onReach` once it scrolls within 400px
 * of the bottom of the view. The watch restarts after every reveal, so
 * a view tall enough to show the next batch keeps revealing until the
 * sentinel is out of reach or the list is whole. Without an observer (tests,
 * old browsers) it reveals at once.
 */
export function RevealMore({ shown, onReach }: { shown: number; onReach: () => void }) {
  const node = useRef<HTMLDivElement>(null);
  const reach = useEffectEvent(onReach);
  useEffect(() => {
    const target = node.current;
    if (!target) return;
    if (globalThis.IntersectionObserver === undefined) {
      reach();
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          observer.disconnect();
          reach();
        }
      },
      { root: scroller(target), rootMargin: "0px 0px 400px 0px" },
    );
    observer.observe(target);
    return () => observer.disconnect();
  }, [shown]);
  return (
    <div ref={node} aria-hidden className="grid gap-4 lg:grid-cols-3">
      <Skeleton className="h-40 lg:col-span-2" />
      <Skeleton className="h-40" />
    </div>
  );
}
