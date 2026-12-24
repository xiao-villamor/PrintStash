import type { CSSProperties } from "react";

import { useChartEntrance } from "@/lib/use-chart-entrance";
import { cn } from "@/lib/utils";

/** A plain bar on a track of its own, growing from its start edge when first drawn. */
export function ChartBar({ className, style }: { className: string; style: CSSProperties }) {
  const entrance = useChartEntrance("chart-grow");
  return (
    <span
      aria-hidden
      className={cn("block origin-left rtl:origin-right", className, entrance.className)}
      style={style}
      onAnimationEnd={entrance.onAnimationEnd}
    />
  );
}
