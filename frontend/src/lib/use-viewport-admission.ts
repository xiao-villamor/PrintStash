"use client";

import { use, useCallback, useState } from "react";
import { LibraryStartupContext } from "@/lib/library-startup-context";
import { useAuthenticatedAssetUrl } from "@/lib/use-authenticated-asset-url";

type AdmissionGroup = {
  callbacks: Map<Element, () => void>;
  observer: IntersectionObserver;
  retire: () => void;
};
// One observer per scroll root and margin.
const groups = new Map<Element | null, Map<string, AdmissionGroup>>();

/**
 * The surface a card scrolls in. Library content scrolls inside `<main>`, not
 * the document: against the viewport, a card below the fold is clipped by
 * `<main>` and never counts as near, so the margin would admit nothing early.
 */
function scrollRoot(node: Element): Element | null {
  return node.closest("main");
}

function admitNearViewport(node: Element, admit: () => void, rootMargin: string): () => void {
  if (globalThis.IntersectionObserver === undefined) {
    admit();
    return () => {};
  }
  const root = scrollRoot(node);
  let byMargin = groups.get(root);
  if (!byMargin) {
    byMargin = new Map();
    groups.set(root, byMargin);
  }
  const margins = byMargin;
  let group = margins.get(rootMargin);
  if (!group) {
    const callbacks = new Map<Element, () => void>();
    const retire = () => {
      observer.disconnect();
      if (margins.get(rootMargin) === created) margins.delete(rootMargin);
      if (margins.size === 0 && groups.get(root) === margins) groups.delete(root);
    };
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const accept = callbacks.get(entry.target);
          callbacks.delete(entry.target);
          observer.unobserve(entry.target);
          accept?.();
        }
        if (callbacks.size === 0) retire();
      },
      { root, rootMargin },
    );
    const created: AdmissionGroup = { callbacks, observer, retire };
    group = created;
    margins.set(rootMargin, created);
  }
  const { callbacks, observer, retire } = group;
  callbacks.set(node, admit);
  observer.observe(node);
  return () => {
    callbacks.delete(node);
    observer.unobserve(node);
    if (callbacks.size === 0) retire();
  };
}

/** Once admitted, a mounted image keeps its lease even when scrolled out of view.
 * `watch: false` observes nothing, so a consumer with nothing to load never
 * renders again for its admission. */
export function useViewportAdmission(watch = true) {
  const [admitted, setAdmitted] = useState(false);
  const waiting = watch && !admitted;
  // Only waiting previews need startup updates. Reading the context with
  // use() here lets idle and already visible cards skip each readiness change.
  const ahead = waiting && use(LibraryStartupContext).complete;
  const margin = ahead ? "100% 0px" : "0px";
  // Attach during commit: storing the node in state required another render
  // before intersection observation could even begin.
  const ref = useCallback(
    (node: HTMLElement | null) => {
      if (!node || !waiting) return;
      return admitNearViewport(node, () => setAdmitted(true), margin);
    },
    [waiting, margin],
  );
  return { ref, admitted };
}

/** Attach ref to a persistent thumbnail frame, preserving its existing semantics. */
export function useViewportAssetUrl(path: string | null | undefined) {
  const { ref, admitted } = useViewportAdmission();
  const url = useAuthenticatedAssetUrl(path, admitted);
  return { ref, url };
}
