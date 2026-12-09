"use client";

import { useCallback, useState } from "react";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { useAuthenticatedAssetUrl } from "@/lib/use-authenticated-asset-url";

type AdmissionGroup = {
  callbacks: Map<Element, Set<() => void>>;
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
    const callbacks = new Map<Element, Set<() => void>>();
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
          for (const callback of accept ?? []) callback();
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
  // A node can wait for admission and for sight at once; during startup both
  // watch the same margin.
  let waiting = callbacks.get(node);
  if (!waiting) {
    waiting = new Set();
    callbacks.set(node, waiting);
    observer.observe(node);
  }
  const own = waiting;
  own.add(admit);
  return () => {
    own.delete(admit);
    if (own.size > 0 || callbacks.get(node) !== own) return;
    callbacks.delete(node);
    observer.unobserve(node);
    if (callbacks.size === 0) retire();
  };
}

/** Once admitted, a mounted image keeps its lease even when scrolled out of view.
 * `watch: false` observes nothing, so a consumer with nothing to load never
 * renders again for its admission. */
export function useViewportAdmission(watch = true) {
  const { complete } = useLibraryStartup();
  // After startup, admit a screen ahead so a scrolled-to card's image has
  // already arrived; during startup the first viewport keeps every slot.
  const margin = complete ? "100% 0px" : "0px";
  const [admitted, setAdmitted] = useState(false);
  // Attach during commit: storing the node in state required another render
  // before intersection observation could even begin.
  const ref = useCallback(
    (node: HTMLElement | null) => {
      if (!node || admitted || !watch) return;
      return admitNearViewport(node, () => setAdmitted(true), margin);
    },
    [admitted, margin, watch],
  );
  return { ref, admitted };
}

/** Calls `onSight` once the node first shows inside its scroll surface. */
export function useFirstSight(onSight: (() => void) | null) {
  return useCallback(
    (node: HTMLElement | null) => {
      if (!node || !onSight) return;
      return admitNearViewport(node, onSight, "0px");
    },
    [onSight],
  );
}

/** Attach ref to a persistent thumbnail frame, preserving its existing semantics. */
export function useViewportAssetUrl(path: string | null | undefined) {
  const { ref, admitted } = useViewportAdmission();
  const url = useAuthenticatedAssetUrl(path, admitted);
  return { ref, url };
}
