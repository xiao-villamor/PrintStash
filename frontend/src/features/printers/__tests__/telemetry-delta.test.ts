/** Incremental responses replace the partial bucket and retain the finalized history. */

import { describe, expect, it } from "vitest";

import { mergeTelemetryDelta, telemetryCursor } from "@/features/printers/telemetry-delta";
import type { TelemetrySeries } from "@/lib/api/analytics";

const at = (second: number) => new Date(Date.UTC(2026, 0, 1, 0, 0, second)).toISOString();

function series(times: number[], values: number[], from: number, to: number): TelemetrySeries {
  return {
    step: "5s",
    tier: "raw",
    from: at(from),
    to: at(to),
    tz: "UTC",
    t: times.map(at),
    series: { fan: { kind: "last", unit: "percent", last: values, n: values.map(() => 1) } },
    coverage: times.map(() => ({ received: 1, expected: 1 })),
    partial_last: true,
    gaps: [],
    state: [],
    retention_from: null,
    as_of: at(to),
    job: null,
  };
}

describe("telemetryCursor", () => {
  it("uses the last finalized bucket", () => {
    expect(telemetryCursor(series([0, 5, 10], [0, 10, 20], 0, 13))).toEqual({
      at: at(5),
      step: "5s",
    });
  });
});

describe("mergeTelemetryDelta", () => {
  it("retains speed across a partial update", () => {
    const previous = series([0, 5, 10], [0, 10, 20], 0, 13);
    const next = series([10, 15], [25, 30], 5, 17);
    previous.series.speed = { kind: "last", unit: "percent", last: [50, 124, 166], n: [2, 3, 1] };
    next.series.speed = { kind: "last", unit: "percent", last: [0, null], n: [2, 0] };

    expect(mergeTelemetryDelta(previous, next).series.speed).toEqual({
      kind: "last",
      unit: "percent",
      last: [124, 0, null],
      n: [3, 2, 0],
    });
  });

  it("replaces the partial bucket while dropping expired points", () => {
    const previous = series([0, 5, 10], [0, 10, 20], 0, 13);
    const next = series([10, 15], [25, 30], 5, 17);
    expect(mergeTelemetryDelta(previous, next)).toMatchObject({
      t: [at(5), at(10), at(15)],
      series: { fan: { last: [10, 25, 30] } },
      coverage: [
        { received: 1, expected: 1 },
        { received: 1, expected: 1 },
        { received: 1, expected: 1 },
      ],
    });
  });

  it("keeps a clipped leading bucket when the print start stays fixed", () => {
    const previous = series([0, 5, 10], [5, 10, 20], 2, 13);
    const next = series([10, 15], [25, 30], 2, 17);
    expect(mergeTelemetryDelta(previous, next).t).toEqual([at(0), at(5), at(10), at(15)]);
  });

  it("replaces the response when resolution changes", () => {
    const previous = series([0, 5, 10], [0, 10, 20], 0, 13);
    const next = { ...series([0, 15], [10, 30], 0, 17), step: "15s" } satisfies TelemetrySeries;
    expect(mergeTelemetryDelta(previous, next)).toBe(next);
  });

  it("merges temperature bands bucket by bucket", () => {
    const gauge = (avg: number[]) => ({
      kind: "gauge" as const,
      unit: "celsius" as const,
      avg,
      min: avg.map((value) => value - 1),
      max: avg.map((value) => value + 1),
      n: avg.map(() => 2),
    });
    const previous = {
      ...series([0, 5, 10], [0, 10, 20], 0, 13),
      series: { nozzle: gauge([200, 205, 210]), bed: gauge([60, 60, 60]) },
    };
    const next = {
      ...series([10, 15], [25, 30], 5, 17),
      series: { nozzle: gauge([212, 214]), chamber: gauge([30, 31]) },
    };

    const merged = mergeTelemetryDelta(previous, next).series;

    expect(merged.nozzle).toEqual({
      kind: "gauge",
      unit: "celsius",
      avg: [205, 212, 214],
      min: [204, 211, 213],
      max: [206, 213, 215],
      n: [2, 2, 2],
    });
    expect(merged.bed).toBeUndefined();
    expect(merged.chamber).toEqual(next.series.chamber);
  });

  it("clips earlier intervals to the retained window", () => {
    const previous = {
      ...series([0, 5, 10], [0, 10, 20], 0, 13),
      gaps: [
        { from: at(0), to: at(4), reason: "offline" as const },
        { from: at(3), to: at(12), reason: "no_data" as const },
      ],
      state: [
        { printer_id: 1, starts_at: at(0), ends_at: at(4), state: "idle" as const },
        { printer_id: 1, starts_at: at(4), ends_at: at(13), state: "printing" as const },
      ],
    };
    const next = {
      ...series([10, 15], [25, 30], 5, 17),
      gaps: [{ from: at(15), to: at(16), reason: "offline" as const }],
      state: [{ printer_id: 1, starts_at: at(10), ends_at: at(17), state: "printing" as const }],
    };

    const merged = mergeTelemetryDelta(previous, next);

    expect(merged.gaps).toEqual([
      { from: at(5), to: at(10), reason: "no_data" },
      { from: at(15), to: at(16), reason: "offline" },
    ]);
    expect(merged.state).toEqual([
      { printer_id: 1, starts_at: at(5), ends_at: at(10), state: "printing" },
      { printer_id: 1, starts_at: at(10), ends_at: at(17), state: "printing" },
    ]);
  });

  it("keeps the previous history when the delta has no new bucket", () => {
    const previous = series([0, 5, 10], [0, 10, 20], 0, 13);
    const next = series([], [], 5, 14);

    expect(mergeTelemetryDelta(previous, next).t).toEqual([at(5), at(10)]);
  });
});
