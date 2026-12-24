import { useState } from "react";

type ChartEntrance = "chart-draw" | "chart-rise" | "chart-grow" | "chart-sweep" | "chart-note";

/**
 * Plays a chart entrance once, when the mark is first drawn. The class leaves
 * with the animation: a row the browser moves to a new rank would replay it.
 */
export function useChartEntrance(name: ChartEntrance) {
  const [arriving, setArriving] = useState(true);
  return { className: arriving ? name : "", onAnimationEnd: () => setArriving(false) };
}
