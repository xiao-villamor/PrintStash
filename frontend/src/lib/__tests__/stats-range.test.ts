/** The Statistics range: read from and written to the URL, and resolved to whole local days. */
import { describe, expect, it } from "vitest";

import { dayKey } from "@/lib/calendar-days";
import {
  readStatsRange,
  rollingPeriod,
  statsRangeBounds,
  statsRangeDays,
  writeStatsRange,
  type StatsRange,
} from "@/lib/stats-range";

const NOW = new Date(2026, 11, 15, 10, 30);

function days(range: StatsRange) {
  const span = statsRangeDays(range, NOW);
  return span && [dayKey(span.start), dayKey(span.through)];
}

describe("readStatsRange", () => {
  it("opens the last 30 days without a range", () => {
    expect(readStatsRange(new URLSearchParams())).toEqual({ kind: "preset", preset: "30d" });
  });

  it("reads a preset and a custom range", () => {
    expect(readStatsRange(new URLSearchParams("range=thisQuarter"))).toEqual({
      kind: "preset",
      preset: "thisQuarter",
    });
    expect(
      readStatsRange(new URLSearchParams("range=custom&from=2026-03-05&to=2026-03-07")),
    ).toEqual({ kind: "custom", start: "2026-03-05", through: "2026-03-07" });
  });

  it.each([
    "range=fortnight",
    "range=custom&from=2026-03-07&to=2026-03-05",
    "range=custom&from=2026-02-30&to=2026-03-05",
    "range=custom&from=2026-03-05",
  ])("opens the default for %s", (search) => {
    expect(readStatsRange(new URLSearchParams(search))).toEqual({ kind: "preset", preset: "30d" });
  });
});

describe("writeStatsRange", () => {
  it("keeps the other parameters and drops the default", () => {
    const params = new URLSearchParams("tab=series&range=custom&from=2026-03-05&to=2026-03-07");

    expect(writeStatsRange(params, { kind: "preset", preset: "30d" }).toString()).toBe(
      "tab=series",
    );
    expect(writeStatsRange(params, { kind: "preset", preset: "all" }).toString()).toBe(
      "tab=series&range=all",
    );
  });

  it("round-trips a custom range", () => {
    const range: StatsRange = { kind: "custom", start: "2026-01-01", through: "2026-01-31" };

    expect(readStatsRange(writeStatsRange(new URLSearchParams("tab=dashboards"), range))).toEqual(
      range,
    );
  });
});

describe("statsRangeDays", () => {
  it.each([
    ["7d", ["2026-12-09", "2026-12-15"]],
    ["30d", ["2026-11-16", "2026-12-15"]],
    ["thisMonth", ["2026-12-01", "2026-12-15"]],
    ["lastMonth", ["2026-11-01", "2026-11-30"]],
    ["thisQuarter", ["2026-10-01", "2026-12-15"]],
    ["thisYear", ["2026-01-01", "2026-12-15"]],
  ] as const)("covers %s through the right days", (preset, expected) => {
    expect(days({ kind: "preset", preset })).toEqual(expected);
  });

  it("has no first day for all history", () => {
    expect(statsRangeDays({ kind: "preset", preset: "all" }, NOW)).toBeNull();
    expect(statsRangeBounds({ kind: "preset", preset: "all" }, NOW)).toBeNull();
  });

  it("ends the bounds at midnight after the last day", () => {
    expect(
      statsRangeBounds({ kind: "custom", start: "2026-03-05", through: "2026-03-07" }, NOW),
    ).toEqual({ from: new Date(2026, 2, 5), to: new Date(2026, 2, 8) });
  });
});

describe("rollingPeriod", () => {
  it("names only the presets the server rolls itself", () => {
    expect(rollingPeriod({ kind: "preset", preset: "1y" })).toBe("1y");
    expect(rollingPeriod({ kind: "preset", preset: "all" })).toBe("all");
    expect(rollingPeriod({ kind: "preset", preset: "thisYear" })).toBeNull();
    expect(
      rollingPeriod({ kind: "custom", start: "2026-01-01", through: "2026-01-02" }),
    ).toBeNull();
  });
});
