/**
 * The chart grammar every PrintStash chart shares, in Statistics, cost reports
 * and on the printer: one faint horizontal guide colour, 11px mono tick labels
 * with the unit in the caption, 2px lines, a dashed hover rule over lines and a
 * faint column over bars, and a dot ringed in the card colour on the hovered
 * reading. Components in `@/components/ui/chart` draw the fill, key and hover
 * card. A repository guard keeps charts on these values.
 */
export const CHART_TICK = {
  className: "font-mono",
  fontSize: 11,
  fill: "var(--muted-foreground)",
} as const;
export const CHART_GRID = { vertical: false, stroke: "var(--chart-grid)" } as const;
export const CHART_LINE_CURSOR = {
  stroke: "var(--muted-foreground)",
  strokeWidth: 1,
  strokeDasharray: "3 3",
} as const;
export const CHART_BAR_CURSOR = { fill: "var(--muted)", opacity: 0.5 } as const;
export const CHART_STROKE_WIDTH = 2;

export function activeDot(color: string) {
  return { r: 4, strokeWidth: 2, stroke: "var(--card)", fill: color };
}

/** An id React generated, made safe inside an SVG `url(#…)` reference. */
export function chartId(prefix: string, reactId: string) {
  return `${prefix}-${reactId.replace(/[^a-zA-Z0-9_-]/g, "")}`;
}
