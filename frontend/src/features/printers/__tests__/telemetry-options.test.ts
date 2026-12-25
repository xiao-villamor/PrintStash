/** Manual choices agree with the point limits on the UTC axis. */
// @vitest-environment node

import { describe, expect, it } from "vitest";
import { supportsTelemetryStep } from "@/features/printers/telemetry-options";

const HOUR = 3_600_000;
// Local midnight: the backend draws `6h` and `1d` buckets on this browser's calendar.
const MIDNIGHT = new Date(2026, 0, 10).getTime();
const days = (count: number) => new Date(2026, 0, 10 + count).getTime();

describe("supportsTelemetryStep", () => {
  it.each([
    [145_000, false],
    [146_000, true],
    [10_000_000, true],
    [10_000_001, false],
  ])("validates a five-second step for %i milliseconds", (end, accepted) => {
    expect(supportsTelemetryStep("5s", 0, end)).toBe(accepted);
  });

  it.each([
    [29, false],
    [30, true],
  ])("validates an hourly step over %i hours", (hours, accepted) => {
    expect(supportsTelemetryStep("1h", 0, hours * HOUR)).toBe(accepted);
  });

  it.each([
    [29, false],
    [30, true],
    [2000, true],
    [2001, false],
  ])("counts the local midnights in %i days", (count, accepted) => {
    expect(supportsTelemetryStep("1d", MIDNIGHT, days(count))).toBe(accepted);
  });

  it("counts four local boundaries a day for a six-hour step", () => {
    expect(supportsTelemetryStep("6h", MIDNIGHT, days(7) + 6 * HOUR)).toBe(false);
    expect(supportsTelemetryStep("6h", MIDNIGHT, days(7) + 12 * HOUR)).toBe(true);
  });

  it.each([
    ["an empty", MIDNIGHT, MIDNIGHT],
    ["a reversed", days(40), MIDNIGHT],
    ["an unparsed", Number.NaN, days(40)],
  ])("refuses %s range", (_, from, to) => {
    expect(supportsTelemetryStep("1d", from, to)).toBe(false);
  });
});
