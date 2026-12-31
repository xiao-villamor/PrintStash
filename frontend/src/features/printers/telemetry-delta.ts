import type {
  GaugeSeries,
  LastSeries,
  SetpointSeries,
  TelemetrySeries,
  TelemetryStep,
} from "@/lib/api/analytics";

export const STEP_MS = {
  "5s": 5000,
  "15s": 15000,
  "30s": 30000,
  "1m": 60000,
  "5m": 300000,
  "15m": 900000,
  "1h": 3600000,
  "6h": 21600000,
  "1d": 86400000,
} satisfies Record<TelemetryStep, number>;

export function telemetryCursor(previous: TelemetrySeries) {
  const at = previous.t.at(previous.partial_last ? -2 : -1);
  return at ? { at, step: previous.step } : undefined;
}

export function mergeTelemetryDelta(
  previous: TelemetrySeries,
  next: TelemetrySeries,
): TelemetrySeries {
  if (previous.step !== next.step) return next;
  const from = Date.parse(next.from);
  const to = Date.parse(next.to);
  const split = next.t[0] ? Date.parse(next.t[0]) : to;
  const oldIndexes = previous.t.flatMap((time, index) => {
    const at = Date.parse(time);
    return (at >= from || (index === 0 && previous.from === next.from)) && at < split
      ? [index]
      : [];
  });
  const merge = <T>(old: readonly T[], fresh: readonly T[]) => [
    ...oldIndexes.map((index) => old[index]),
    ...fresh,
  ];
  const gauge = (old: GaugeSeries | undefined, fresh: GaugeSeries | undefined) =>
    old && fresh
      ? {
          ...fresh,
          avg: merge(old.avg, fresh.avg),
          min: merge(old.min, fresh.min),
          max: merge(old.max, fresh.max),
          n: merge(old.n, fresh.n),
        }
      : fresh;
  const last = <T extends LastSeries | SetpointSeries>(old: T | undefined, fresh: T | undefined) =>
    old && fresh
      ? { ...fresh, last: merge(old.last, fresh.last), n: merge(old.n, fresh.n) }
      : fresh;
  const gaps: TelemetrySeries["gaps"] = [];
  for (const gap of previous.gaps) {
    const start = Math.max(from, Date.parse(gap.from));
    const end = Math.min(split, Date.parse(gap.to));
    if (start < end)
      gaps.push({ ...gap, from: new Date(start).toISOString(), to: new Date(end).toISOString() });
  }
  const state: TelemetrySeries["state"] = [];
  for (const interval of previous.state) {
    const start = Math.max(from, Date.parse(interval.starts_at));
    const end = Math.min(split, Date.parse(interval.ends_at));
    if (start < end)
      state.push({
        ...interval,
        starts_at: new Date(start).toISOString(),
        ends_at: new Date(end).toISOString(),
      });
  }
  return {
    ...next,
    t: merge(previous.t, next.t),
    coverage: merge(previous.coverage, next.coverage),
    gaps: [...gaps, ...next.gaps],
    state: [...state, ...next.state],
    series: {
      nozzle: gauge(previous.series.nozzle, next.series.nozzle),
      bed: gauge(previous.series.bed, next.series.bed),
      chamber: gauge(previous.series.chamber, next.series.chamber),
      nozzle_target: last(previous.series.nozzle_target, next.series.nozzle_target),
      bed_target: last(previous.series.bed_target, next.series.bed_target),
      fan: last(previous.series.fan, next.series.fan),
      speed: last(previous.series.speed, next.series.speed),
      progress: last(previous.series.progress, next.series.progress),
    },
  };
}
