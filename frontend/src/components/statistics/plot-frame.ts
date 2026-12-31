import type { BucketStep } from "@/components/statistics/chart-format";

export interface PlotPoint {
  at: number;
  values: Record<string, number | null>;
}

export interface PlotTick {
  at: number;
  label: string;
}

export interface PlotTarget {
  points: PlotPoint[];
  start: number;
  end: number;
  top: number;
  valueTicks: PlotTick[];
  bucketTicks: PlotTick[];
  gutter: number;
  span: number;
  level: number | null;
  columns: boolean;
}

interface FadingTick extends PlotTick {
  opacity: number;
}

export interface PlotFrame extends Omit<PlotTarget, "valueTicks" | "bucketTicks"> {
  valueTicks: FadingTick[];
  bucketTicks: FadingTick[];
}

const DAY_MS = 86_400_000;

/** A bucket's first day as a count of days, free of time zones and clock changes. */
export function dayNumber(bucket: string) {
  return Date.parse(`${bucket}T00:00:00Z`) / DAY_MS;
}

/** How many days a bucket covers, for the width of its column. */
export const BUCKET_DAYS = { day: 1, week: 7, month: 30.4 } as const satisfies Record<
  BucketStep,
  number
>;

/** A window of whole buckets: the first and last columns stand clear of the edges. */
export function columnWindow(buckets: readonly string[], step: BucketStep) {
  const first = dayNumber(buckets[0] ?? "1970-01-01");
  const last = dayNumber(buckets.at(-1) ?? "1970-01-01");
  const half = BUCKET_DAYS[step] / 2;
  return { start: first - half, end: last + half };
}

const STRIDES = {
  day: [1, 2, 7, 14, 28, 56, 112],
  week: [1, 2, 4, 8, 16, 32],
  month: [1, 2, 3, 6, 12, 24],
} as const satisfies Record<BucketStep, readonly number[]>;

function calendarIndex(bucket: string, step: BucketStep) {
  const day = dayNumber(bucket);
  if (step === "month") return Number(bucket.slice(0, 4)) * 12 + Number(bucket.slice(5, 7)) - 1;
  if (step === "week") return Math.floor((day + 4) / 7);
  return day + 3;
}

const LABEL_CHAR_PX = 7.2;
const LABEL_GAP_PX = 28;
const SHORTEST_LABEL = 5;

/** The buckets to name under the plot: as many as fit without crowding, on calendar strides. */
export function bucketTicks(
  buckets: readonly string[],
  step: BucketStep,
  room: number,
  label: (bucket: string) => string,
): PlotTick[] {
  const each = room / Math.max(1, buckets.length);
  for (const stride of STRIDES[step]) {
    if (stride * each < SHORTEST_LABEL * LABEL_CHAR_PX + LABEL_GAP_PX) continue;
    const ticks = buckets
      .filter((bucket) => calendarIndex(bucket, step) % stride === 0)
      .map((bucket) => ({ at: dayNumber(bucket), label: label(bucket) }));
    const longest = Math.max(0, ...ticks.map((tick) => tick.label.length));
    if (ticks.length && stride * each >= longest * LABEL_CHAR_PX + LABEL_GAP_PX) return ticks;
  }
  const last = buckets.at(-1);
  return last ? [{ at: dayNumber(last), label: label(last) }] : [];
}

/** A layout at rest, with every tick fully drawn. */
export function restFrame(target: PlotTarget): PlotFrame {
  const shown = (tick: PlotTick) => ({ ...tick, opacity: 1 });
  return {
    ...target,
    valueTicks: target.valueTicks.map(shown),
    bucketTicks: target.bucketTicks.map(shown),
  };
}

const mix = (from: number, to: number, p: number) => from + (to - from) * p;

function readingAt(frame: PlotFrame, known: Map<number, PlotPoint>, at: number, name: string) {
  const exact = known.get(at);
  if (exact) return exact.values[name];
  const first = frame.points[0];
  const last = frame.points.at(-1);
  if (!first || !last || at < first.at || at > last.at) return undefined;
  if (frame.columns) return 0;
  const after = frame.points.findIndex((point) => point.at > at);
  const left = frame.points[after - 1];
  const right = frame.points[after];
  const from = left?.values[name];
  const to = right?.values[name];
  if (!left || !right || from == null || to == null) return from ?? to;
  return mix(from, to, (at - left.at) / (right.at - left.at));
}

function ticksBetween(from: FadingTick[], to: FadingTick[], p: number): FadingTick[] {
  const leaving = from
    .filter((tick) => !to.some((other) => other.at === tick.at))
    .map((tick) => ({ ...tick, opacity: tick.opacity * Math.max(0, 1 - 2 * p) }));
  const arriving = to.map((tick) => {
    const before = from.find((other) => other.at === tick.at)?.opacity ?? 0;
    return { ...tick, opacity: Math.max(before, Math.min(1, Math.max(0, (p - 0.4) / 0.5))) };
  });
  return [...leaving, ...arriving];
}

/** The layout `p` of the way from one to the other, from 0 to 1. */
export function betweenFrames(from: PlotFrame, to: PlotFrame, p: number): PlotFrame {
  const top = 1 / mix(1 / from.top, 1 / to.top, p);
  const slope = mix(1 / (from.end - from.start), 1 / (to.end - to.start), p);
  const offset = mix(-from.start / (from.end - from.start), -to.start / (to.end - to.start), p);
  const known = new Map(from.points.map((point) => [point.at, point]));
  const next = new Map(to.points.map((point) => [point.at, point]));
  const days = [...new Set([...known.keys(), ...next.keys()])].sort((a, b) => a - b);
  const names = Object.keys((to.points[0] ?? from.points[0])?.values ?? {});
  const points = days.map((at) => {
    const values: PlotPoint["values"] = {};
    for (const name of names) {
      const old = readingAt(from, known, at, name);
      const goal = readingAt(to, next, at, name);
      values[name] = old == null || goal == null ? (goal ?? old ?? null) : mix(old, goal, p);
    }
    return { at, values };
  });
  return {
    ...to,
    points,
    top,
    start: -offset / slope,
    end: (1 - offset) / slope,
    gutter: mix(from.gutter, to.gutter, p),
    span: mix(from.span, to.span, p),
    level: from.level === null || to.level === null ? to.level : mix(from.level, to.level, p),
    valueTicks: ticksBetween(from.valueTicks, to.valueTicks, p),
    bucketTicks: ticksBetween(from.bucketTicks, to.bucketTicks, p),
  };
}

interface Spot {
  x: number;
  y: number;
}

/**
 * A monotone line through the points, so it never overshoots a reading. A null
 * breaks it, and a reading alone between two gaps draws as a dot.
 */
export function linePaths(points: readonly { x: number; y: number | null }[], base: number) {
  let line = "";
  let area = "";
  let run: Spot[] = [];
  const at = (spot: Spot) => `${spot.x.toFixed(2)},${spot.y.toFixed(2)}`;
  const flush = () => {
    const first = run[0];
    const last = run.at(-1);
    if (!first || !last) return;
    const slopes = run.slice(1).map((spot, index) => {
      const left = run[index] ?? spot;
      return (spot.y - left.y) / (spot.x - left.x || 1);
    });
    const tangents = run.map((_, index) => {
      const before = slopes[index - 1];
      const after = slopes[index];
      if (before === undefined) return after ?? 0;
      if (after === undefined) return before;
      return before * after <= 0 ? 0 : (2 * before * after) / (before + after);
    });
    let path = `M${at(first)}`;
    if (run.length === 1) path += "h0.01";
    run.slice(1).forEach((spot, index) => {
      const left = run[index] ?? spot;
      const third = (spot.x - left.x) / 3;
      const out = { x: left.x + third, y: left.y + third * (tangents[index] ?? 0) };
      const into = { x: spot.x - third, y: spot.y - third * (tangents[index + 1] ?? 0) };
      path += `C${at(out)} ${at(into)} ${at(spot)}`;
    });
    line += path;
    if (run.length > 1)
      area += `${path}L${last.x.toFixed(2)},${base}L${first.x.toFixed(2)},${base}Z`;
    run = [];
  };
  for (const { x, y } of points) {
    if (y === null) flush();
    else run.push({ x, y });
  }
  flush();
  return { line, area };
}

/** One column from `bottom` up to `top`, rounded at the cap only when it ends the stack. */
export function columnPath(x: number, width: number, top: number, bottom: number, radius: number) {
  const height = bottom - top;
  if (height <= 0) return "";
  const r = Math.max(0, Math.min(radius, width / 2, height));
  const left = x - width / 2;
  const f = (value: number) => value.toFixed(2);
  return `M${f(left)},${f(bottom)}V${f(top + r)}q0,${f(-r)} ${f(r)},${f(-r)}h${f(width - 2 * r)}q${f(r)},0 ${f(r)},${f(r)}V${f(bottom)}Z`;
}
