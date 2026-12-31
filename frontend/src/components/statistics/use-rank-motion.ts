import { useLayoutEffect, useRef, type RefObject } from "react";

import { durationToken } from "@/lib/css-time";

function still(element: Element) {
  return !("animate" in element) || matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function move(element: Element, from: string) {
  return element.animate([{ transform: from }, { transform: "none" }], {
    duration: durationToken(element, "--duration-slow") * 1000,
    easing: getComputedStyle(element).getPropertyValue("--ease-in-out").trim(),
  });
}

function matrix(element: Element) {
  return new DOMMatrixReadOnly(getComputedStyle(element).transform);
}

/** Rows glide to their new rank: each `data-rank` child moves from where it was last drawn. */
export function useRankGlide<List extends HTMLElement>() {
  const list = useRef<List>(null);
  const places = useRef(new Map<string, number>());
  const moves = useRef(new Map<string, Animation>());
  useLayoutEffect(() => {
    if (!list.current) return;
    const next = new Map<string, number>();
    for (const row of list.current.querySelectorAll<HTMLElement>("[data-rank]")) {
      const key = row.dataset.rank ?? "";
      const top = row.offsetTop;
      next.set(key, top);
      const before = places.current.get(key);
      if (before === undefined || before === top || still(row)) continue;
      const lifted = moves.current.get(key)?.playState === "running" ? matrix(row).m42 : 0;
      moves.current.get(key)?.cancel();
      moves.current.set(key, move(row, `translateY(${before + lifted - top}px)`));
    }
    places.current = next;
  });
  return list;
}

/** A bar grows from its last length by scaling, so nothing around it is laid out again. */
export function useGrowth(bar: RefObject<HTMLElement | null>, length: number) {
  const last = useRef(length);
  const moving = useRef<Animation | null>(null);
  useLayoutEffect(() => {
    const element = bar.current;
    const before = last.current;
    last.current = length;
    if (!element || before === length || before <= 0 || length <= 0 || still(element)) return;
    const scale = matrix(element).m11;
    moving.current?.cancel();
    moving.current = move(element, `scaleX(${(before * scale) / length})`);
  }, [bar, length]);
}
