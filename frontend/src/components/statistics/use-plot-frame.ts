import { useLayoutEffect, useRef, useState } from "react";

import {
  betweenFrames,
  restFrame,
  type PlotFrame,
  type PlotTarget,
} from "@/components/statistics/plot-frame";
import { DURATION } from "@/lib/overlay";

function ease(p: number) {
  return p < 0.5 ? 8 * p ** 4 : 1 - (-2 * p + 2) ** 4 / 2;
}

/** The layout on screen now. A second change starts from it, never from the one before. */
export function useFrame(target: PlotTarget, width: number): PlotFrame {
  const [frame, setFrame] = useState(() => restFrame(target));
  const shown = useRef(frame);
  const key = JSON.stringify(target);
  const drawn = useRef({ key, width });
  const goal = useRef(target);
  useLayoutEffect(() => {
    goal.current = target;
  });
  useLayoutEffect(() => {
    const before = drawn.current;
    if (before.key === key && before.width === width) return;
    drawn.current = { key, width };
    const from = shown.current;
    const to = restFrame(goal.current);
    const show = (next: PlotFrame) => {
      shown.current = next;
      setFrame(next);
    };
    if (before.width !== width || matchMedia("(prefers-reduced-motion: reduce)").matches) {
      show(to);
      return;
    }
    let request = 0;
    let start: number | null = null;
    const move = (now: number) => {
      start ??= now;
      const p = Math.min(1, (now - start) / DURATION.slow);
      show(p === 1 ? to : betweenFrames(from, to, ease(p)));
      if (p < 1) request = requestAnimationFrame(move);
    };
    request = requestAnimationFrame(move);
    return () => cancelAnimationFrame(request);
  }, [key, width]);
  return frame;
}
