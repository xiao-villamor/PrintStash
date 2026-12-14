import type { ReactNode } from "react";

/** The gradient under a single series; `id` comes from `chartId`. */
export function ChartFill({ id, color }: { id: string; color: string }) {
  return (
    <defs>
      <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
        <stop offset="0%" stopColor={color} stopOpacity={0.2} />
        <stop offset="100%" stopColor={color} stopOpacity={0} />
      </linearGradient>
    </defs>
  );
}

/**
 * A series' colour key: a short rule for a line (dashed for a target or a
 * comparison), a small square for a bar.
 */
export function SeriesKey({
  color,
  dashed = false,
  bar = false,
}: {
  color: string;
  dashed?: boolean;
  bar?: boolean;
}) {
  if (bar)
    return (
      <span aria-hidden className="size-2 shrink-0 rounded-sm" style={{ backgroundColor: color }} />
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
