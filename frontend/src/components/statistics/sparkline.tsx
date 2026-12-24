import { useChartEntrance } from "@/lib/use-chart-entrance";
import { useId } from "react";

import { linePaths, type PlotTarget } from "@/components/statistics/plot-frame";
import { useFrame } from "@/components/statistics/use-plot-frame";
import { ChartFill } from "@/components/ui/chart";
import { chartId } from "@/lib/chart-style";
import { cn } from "@/lib/utils";

const WIDTH = 100;
const HEIGHT = 24;
const EDGE = 2;

/**
 * A thin trend for a table cell or under a figure. A bucket without a value is
 * skipped, so the line joins the measured points around it instead of dropping
 * to zero. A dot marks the last reading.
 */
export function Sparkline({
  values,
  label,
  max = 1,
  className = "h-6",
}: {
  values: readonly (number | null)[];
  label: string;
  /** The value drawn at the top edge; shares use the default of one. */
  max?: number;
  className?: string;
}) {
  const fill = chartId("spark", useId());
  const trace = useChartEntrance("chart-draw");
  const dot = useChartEntrance("chart-note");
  const target: PlotTarget = {
    points: values.map((value, index) => ({ at: index - values.length, values: { value } })),
    start: -values.length,
    end: values.length > 1 ? -1 : 0,
    top: max > 0 ? max : 1,
    valueTicks: [],
    bucketTicks: [],
    gutter: 0,
    span: 1,
    level: null,
    columns: false,
  };
  const frame = useFrame(target, WIDTH);
  const known = frame.points.flatMap((point) => {
    const value = point.values.value;
    return value == null
      ? []
      : [
          {
            x: ((point.at - frame.start) / (frame.end - frame.start)) * WIDTH,
            y: HEIGHT - EDGE - (Math.min(value, frame.top) / frame.top) * (HEIGHT - 2 * EDGE),
          },
        ];
  });
  const { line, area } = linePaths(known, HEIGHT);
  const last = known.at(-1);
  return (
    <div className={cn("relative w-full", className)}>
      <svg
        viewBox={`0 0 ${WIDTH} ${HEIGHT}`}
        preserveAspectRatio="none"
        className="absolute inset-0 size-full"
        role="img"
        aria-label={label}
      >
        <ChartFill id={fill} color="var(--chart-1)" />
        <g {...trace}>
          <path d={area} fill={`url(#${fill})`} />
          <path
            d={line}
            fill="none"
            stroke="var(--chart-1)"
            strokeWidth={1.5}
            strokeLinejoin="round"
            vectorEffect="non-scaling-stroke"
          />
        </g>
      </svg>
      {last && (
        <span
          aria-hidden
          onAnimationEnd={dot.onAnimationEnd}
          className={cn(
            "absolute size-1.5 -translate-1/2 rounded-full bg-chart-1 ring-2 ring-card",
            dot.className,
          )}
          style={{ left: `${last.x}%`, top: `${(last.y / HEIGHT) * 100}%` }}
        />
      )}
    </div>
  );
}
