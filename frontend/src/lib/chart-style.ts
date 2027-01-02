import { splitUnit } from "@/lib/statistics-readings";

/**
 * The chart grammar every PrintStash chart shares, in Statistics, cost reports
 * and on the printer: one dotted horizontal guide colour, 11px mono tick labels
 * with the unit in the caption, 2px lines, a dashed hover rule over lines and a
 * faint column over bars, and a dot ringed in the card colour on the hovered
 * reading. Components in `@/components/ui/chart` draw the fill, key and hover
 * card. A repository guard keeps charts on these values.
 */
export const CHART_TICK = {
  className: "font-mono",
  fontSize: 12,
  fill: "var(--muted-foreground)",
} as const;
export const CHART_GRID = {
  vertical: false,
  stroke: "var(--chart-grid)",
  strokeDasharray: "2 4",
} as const;
export const CHART_LINE_CURSOR = {
  stroke: "var(--muted-foreground)",
  strokeWidth: 1,
  strokeDasharray: "3 3",
} as const;
/** A reference level drawn across the plot, such as an average: a quiet dashed rule. */
export const CHART_REFERENCE = {
  stroke: "var(--muted-foreground)",
  strokeWidth: 1,
  strokeDasharray: "4 4",
} as const;
export const CHART_BAR_CURSOR = { fill: "var(--muted)", opacity: 0.5 } as const;
export const CHART_STROKE_WIDTH = 2;

/**
 * Columns: a 4px rounded cap, square at the baseline, and never wider than
 * 48px, so a few buckets in a wide panel read as columns with air between
 * them rather than one slab.
 */
export const CHART_COLUMN_RADIUS: [number, number, number, number] = [4, 4, 0, 0];
export const CHART_COLUMN_MAX = 48;
/** The share of each bucket left as air beside its column, so daily columns never fuse into a wall. */
export const CHART_COLUMN_GAP = "28%";

/** Segments stacked in one column part with a 2px gap in the card colour. */
export const CHART_STACK_GAP = { stroke: "var(--card)", strokeWidth: 1 } as const;

export function activeDot(color: string) {
  return { r: 4, strokeWidth: 2, stroke: "var(--card)", fill: color };
}

/** An id React generated, made safe inside an SVG `url(#…)` reference. */
export function chartId(prefix: string, reactId: string) {
  return `${prefix}-${reactId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
}

/**
 * Room around the plot: the right edge leaves half a label for the last
 * bucket's tick, so the final date is never cut off.
 */
export const CHART_MARGIN = { top: 8, right: 24, bottom: 0, left: 0 } as const;

/** The same room, with headroom for a reading printed over the tallest column. */
export const CHART_CAPPED_MARGIN = { ...CHART_MARGIN, top: 24 } as const;

// A 12px mono digit is about 7.2px wide; the gutter adds the tick's own gap.
const TICK_CHAR_PX = 7.2;
const TICK_GAP_PX = 10;

/**
 * The value axis' width for the labels it will draw: as wide as the longest of
 * its formatted extremes, so a currency or a unit never clips at the edge.
 */
export function valueAxisWidth(
  values: readonly (number | null | undefined)[],
  format: (value: number) => string,
) {
  const known = values.filter((value): value is number => value !== null && value !== undefined);
  // The axis rounds its top tick up to a round number, which can add a digit.
  const extremes = known.length ? [0, Math.min(...known), Math.max(...known) * 1.25] : [0];
  const longest = Math.max(...extremes.map((value) => format(value).length));
  return Math.min(96, Math.max(32, Math.ceil(longest * TICK_CHAR_PX + TICK_GAP_PX)));
}

/** Round tick steps: 1, 2, 2.5 or 5 times a power of ten. */
const NICE_STEPS = [1, 2, 2.5, 5, 10];

/**
 * Ticks from zero past `top` in round steps, about `count` of them: 0, 0.5,
 * 1, 1.5, 2 rather than 0, 0.55, 1.1, 1.65, 2.2.
 */
export function niceTicks(top: number, { count = 4, integers = false } = {}): number[] {
  if (!(top > 0)) return [0, 1];
  const rough = top / count;
  const power = 10 ** Math.floor(Math.log10(rough));
  const nice = (NICE_STEPS.find((candidate) => candidate * power >= rough) ?? 10) * power;
  // A count never steps by a fraction of one.
  const step = integers ? Math.max(1, Math.ceil(nice)) : nice;
  const ticks = [0];
  let last = 0;
  while (last < top) {
    last = Number((ticks.length * step).toPrecision(12));
    ticks.push(last);
  }
  return ticks;
}

/**
 * The value axis for a series: round ticks from zero, or the fixed `domain`
 * a rate keeps, a gutter as wide as the longest label, and the unit written
 * once, on the top tick, so the scale reads as numbers rather than a column
 * of repeated units. A unit that leads the number, such as `$`, stays on
 * every tick, and so does one that differs from the top tick's.
 */
export function valueAxis(
  values: readonly (number | null | undefined)[],
  format: (value: number) => string,
  {
    domain,
    integers = false,
    count = 4,
  }: { domain?: [number, number]; integers?: boolean; count?: number } = {},
) {
  const known = values.filter((value): value is number => value !== null && value !== undefined);
  const ticks = domain
    ? niceTicks(domain[1], { integers, count }).filter((tick) => tick <= domain[1])
    : niceTicks(Math.max(0, ...known), { integers, count });
  const top = ticks.at(-1) ?? 0;
  const topUnit = splitUnit(format(top)).unit;
  const label = (value: number) => {
    const shown = format(value);
    if (value === top) return shown;
    const { number, unit } = splitUnit(shown);
    return unit === null || (value !== 0 && unit !== topUnit) ? shown : number;
  };
  const longest = Math.max(...ticks.map((tick) => label(tick).length));
  const range: [number, number] = [0, domain?.[1] ?? top];
  return {
    ticks,
    domain: range,
    width: Math.min(96, Math.max(32, Math.ceil(longest * TICK_CHAR_PX + TICK_GAP_PX))),
    tickFormatter: label,
  };
}

export type Outcome = "completed" | "failed" | "cancelled" | "unknown";

/**
 * Print outcomes in one colour each wherever they are drawn: completed in the
 * series blue, failed in the destructive terracotta, cancelled in the quiet
 * chart neutral, unknown in the ochre slot. `fill` paints chart marks, `swatch`
 * paints a key or a bar segment.
 */
export const OUTCOME_STYLE = {
  completed: { fill: "var(--chart-1)", swatch: "bg-chart-1" },
  failed: { fill: "var(--chart-5)", swatch: "bg-chart-5" },
  cancelled: { fill: "var(--chart-neutral)", swatch: "bg-chart-neutral" },
  unknown: { fill: "var(--chart-2)", swatch: "bg-chart-2" },
} as const satisfies Record<Outcome, { fill: string; swatch: string }>;
