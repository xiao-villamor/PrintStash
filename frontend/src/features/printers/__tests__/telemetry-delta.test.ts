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
});
