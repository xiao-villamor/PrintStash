/** The Statistics range: read from and written to the URL, and resolved to whole local days. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { dayKey } from "@/lib/calendar-days";
import {
  readStatsRange,
  statsRangeBounds,
  statsRangeDays,
  statsRangeKey,
  statsWindow,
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

  it("reads each kind of range", () => {
    expect(readStatsRange(new URLSearchParams("range=thisQuarter"))).toEqual({
      kind: "preset",
      preset: "thisQuarter",
    });
    expect(
      readStatsRange(new URLSearchParams("range=custom&from=2026-03-05&to=2026-03-07")),
    ).toEqual({ kind: "custom", start: "2026-03-05", through: "2026-03-07" });
  });

  it("reads a single day", () => {
    const day = "2026-03-05";

    expect(readStatsRange(new URLSearchParams({ range: "custom", from: day, to: day }))).toEqual({
      kind: "custom",
      start: day,
      through: day,
    });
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
  it("preserves a bookmarked report when Statistics changes its start day", () => {
    const saved = new URLSearchParams("tab=costs&from=2026-03-01&through=2026-03-31&currency=USD");
    const range = { kind: "custom", start: "2026-04-04", through: "2026-04-10" } as const;
    const updated = writeStatsRange(saved, range);
    expect(readStatsRange(updated)).toEqual(range);
    expect(updated.get("reportFrom")).toBe("2026-03-01");
    expect(updated.get("through")).toBe("2026-03-31");
    expect(saved.has("reportFrom")).toBe(false);
    const reset = writeStatsRange(updated, { kind: "preset", preset: "7d" });
    expect(Object.fromEntries(reset)).toEqual({
      tab: "costs",
      reportFrom: "2026-03-01",
      through: "2026-03-31",
      range: "7d",
      currency: "USD",
    });
  });

  it("writes only a range that differs from the default", () => {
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

describe("statsWindow", () => {
  it("reads the last 30 days as whole local days, today included", () => {
    expect(statsWindow({ kind: "preset", preset: "30d" }, NOW)).toEqual({
      from: new Date(2026, 10, 16).toISOString(),
      to: new Date(2026, 11, 16).toISOString(),
    });
  });

  it("leaves all history without bounds", () => {
    expect(statsWindow({ kind: "preset", preset: "all" }, NOW)).toEqual({ period: "all" });
  });

  it("sends a calendar range as its local-day bounds", () => {
    expect(statsWindow({ kind: "preset", preset: "lastMonth" }, NOW)).toEqual({
      from: new Date(2026, 10, 1).toISOString(),
      to: new Date(2026, 11, 1).toISOString(),
    });
  });

  it("sends a custom range through the day after its last day", () => {
    expect(
      statsWindow({ kind: "custom", start: "2026-03-05", through: "2026-03-07" }, NOW),
    ).toEqual({
      from: new Date(2026, 2, 5).toISOString(),
      to: new Date(2026, 2, 8).toISOString(),
    });
  });
});

describe("statsRangeKey", () => {
  it("tells apart ranges that read different days", () => {
    const keys = [
      statsRangeKey({ kind: "preset", preset: "7d" }),
      statsRangeKey({ kind: "preset", preset: "30d" }),
      statsRangeKey({ kind: "custom", start: "2026-03-05", through: "2026-03-07" }),
      statsRangeKey({ kind: "custom", start: "2026-03-05", through: "2026-03-08" }),
    ];

    expect(new Set(keys).size).toBe(4);
  });
});
