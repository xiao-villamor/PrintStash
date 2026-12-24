import type { CSSProperties, ReactNode } from "react";

import { useChartEntrance } from "@/lib/use-chart-entrance";
import { cn } from "@/lib/utils";

/** The gradient under a single series; `id` comes from `chartId`. */
export function ChartFill({ id, color }: { id: string; color: string }) {
  return (
    <defs>
      <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
        <stop offset="0%" stopColor={color} stopOpacity={0.42} />
        <stop offset="60%" stopColor={color} stopOpacity={0.14} />
        <stop offset="100%" stopColor={color} stopOpacity={0.02} />
      </linearGradient>
    </defs>
  );
}

/**
 * The body of a column in its series colour, full at the cap and quieter at
 * the baseline. It spans the plot from `top` to `base`, so equal heights
 * always read the same; `id` comes from `chartId`.
 */
export function ChartColumnFill({
  id,
  color,
  top,
  base,
}: {
  id: string;
  color: string;
  top: number;
  base: number;
}) {
  return (
    <defs>
      <linearGradient id={id} gradientUnits="userSpaceOnUse" x1="0" x2="0" y1={top} y2={base}>
        <stop offset="0%" stopColor={color} />
        <stop offset="45%" stopColor={color} />
        <stop offset="100%" stopColor={color} stopOpacity={0.84} />
      </linearGradient>
    </defs>
  );
}

/**
 * Diagonal stripes in a series colour, for a bucket that is still running:
 * the column reads as a total so far rather than a finished one. Paint it
 * with `fill="url(#id)"`; `id` comes from `chartId`.
 */
export function ChartHatch({ id, color }: { id: string; color: string }) {
  return (
    <defs>
      <pattern
        id={id}
        width="6"
        height="6"
        patternUnits="userSpaceOnUse"
        patternTransform="rotate(45)"
      >
        <rect width="6" height="6" fill={color} fillOpacity={0.22} />
        <rect width="2.5" height="6" fill={color} fillOpacity={0.85} />
      </pattern>
    </defs>
  );
}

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

/** The striped swatch a running bucket's key shows, matching `ChartHatch`. */
function hatchSwatch(color: string) {
  return {
    backgroundColor: `color-mix(in srgb, ${color} 22%, transparent)`,
    backgroundImage: `repeating-linear-gradient(45deg, ${color} 0 1.5px, transparent 1.5px 4px)`,
  };
}

/**
 * A series' colour key: a short rule for a line (dashed for a target or a
 * comparison), a small square for a bar, striped for a running bucket.
 */
export function SeriesKey({
  color,
  dashed = false,
  bar = false,
  hatched = false,
}: {
  color: string;
  dashed?: boolean;
  bar?: boolean;
  hatched?: boolean;
}) {
  if (bar || hatched)
    return (
      <span
        aria-hidden
        className="size-2.5 shrink-0 rounded-sm"
        style={hatched ? hatchSwatch(color) : { backgroundColor: color }}
      />
    );
  return (
    <svg width="12" height="8" aria-hidden className="shrink-0">
      <line
        x1="0"
        x2="12"
        y1="4"
        y2="4"
        stroke={color}
        strokeWidth="2"
        strokeDasharray={dashed ? "3 2" : undefined}
      />
    </svg>
  );
}

/** The hover card: the time or bucket on top, then one row per series. */
export function ChartTooltipCard({ title, children }: { title: ReactNode; children: ReactNode }) {
  return (
    <div className="min-w-44 rounded-lg border border-border bg-popover px-3 py-2 text-sm text-popover-foreground shadow-md">
      <div className="mb-1.5 font-semibold">{title}</div>
      {children}
    </div>
  );
}

/** One row of the hover card: key, name and value. */
export function ChartTooltipRow({
  color,
  label,
  value,
  dashed = false,
  bar = false,
  muted = false,
}: {
  color: string;
  label: ReactNode;
  value: ReactNode;
  dashed?: boolean;
  bar?: boolean;
  /** A reference row, such as the previous period, reads quieter. */
  muted?: boolean;
}) {
  return (
    <div
      className={
        muted ? "flex items-center gap-2 text-muted-foreground" : "flex items-center gap-2"
      }
    >
      <SeriesKey color={color} dashed={dashed} bar={bar} />
      <span className="flex-1">{label}</span>
      <span className={muted ? "ps-3 tabular-nums" : "ps-3 font-semibold tabular-nums"}>
        {value}
      </span>
    </div>
  );
}

export interface LegendEntry {
  color: string;
  label: ReactNode;
  dashed?: boolean;
  bar?: boolean;
  hatched?: boolean;
  /** A reference series, such as the previous period, reads quieter. */
  muted?: boolean;
}

/** The chart's key, above the plot: one colour key and name per series. */
export function ChartLegend({ entries }: { entries: readonly LegendEntry[] }) {
  return (
    <ul className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
      {entries.map((entry, index) => (
        <li key={index} className="flex items-center gap-1.5">
          <SeriesKey
            color={entry.color}
            dashed={entry.dashed}
            bar={entry.bar}
            hatched={entry.hatched}
          />
          <span className={entry.muted ? undefined : "text-foreground"}>{entry.label}</span>
        </li>
      ))}
    </ul>
  );
}
