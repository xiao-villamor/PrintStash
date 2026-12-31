import { useLocation } from "@tanstack/react-router";
import { useEffect, useRef } from "react";

import { findGuideAnchor, guideAnchorId } from "@/lib/guide-anchors";

function scroller(element: HTMLElement): HTMLElement | null {
  let parent = element.parentElement;
  while (parent && parent.scrollHeight <= parent.clientHeight) parent = parent.parentElement;
  return parent;
}

function anchorsIn(root: HTMLElement): string[] {
  const prefix = guideAnchorId("");
  return Array.from(root.querySelectorAll(`[id^="${prefix}"]`), ({ id }) =>
    id.slice(prefix.length),
  );
}

/** Keeps the scroll place of a guide in step with the heading and history entry of the address. */
export function useGuidePlace(source: string) {
  const root = useRef<HTMLDivElement>(null);
  const { hash, entry } = useLocation({
    select: (location) => ({ hash: location.hash, entry: location.state.__TSR_key ?? "" }),
    structuralSharing: true,
  });
  const visited = useRef({ entry, positions: new Map<string, number>(), top: 0 });

  useEffect(() => {
    const view = visited.current;
    const area = root.current && scroller(root.current);
    if (!root.current) return;
    if (view.entry !== entry) view.positions.set(view.entry, view.top);
    const returned = view.entry === entry ? undefined : view.positions.get(entry);
    const moved = view.entry !== entry;
    view.entry = entry;
    if (returned !== undefined) {
      area?.scrollTo({ top: returned, behavior: "instant" });
      return;
    }
    const anchor = hash && findGuideAnchor(hash, anchorsIn(root.current));
    if (!anchor) {
      if (moved) area?.scrollTo({ top: 0, behavior: "instant" });
      return;
    }
    const heading = document.getElementById(guideAnchorId(anchor));
    if (!heading) return;
    heading.tabIndex = -1;
    heading.scrollIntoView({ block: "start", behavior: "instant" });
    heading.focus({ preventScroll: true });
  }, [entry, hash, source]);

  useEffect(() => {
    function track(event: Event) {
      const area = root.current && scroller(root.current);
      if (area && event.target === area) visited.current.top = area.scrollTop;
    }
    document.addEventListener("scroll", track, true);
    return () => document.removeEventListener("scroll", track, true);
  }, []);

  return root;
}
