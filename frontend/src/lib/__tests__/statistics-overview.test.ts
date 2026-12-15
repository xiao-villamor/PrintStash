/** The overview compares whole local days with the same number of days before them. */
import { describe, expect, it } from "vitest";

import type { BusinessMetricRow } from "@/lib/api/analytics";
import {
  outcomeDays,
  overviewWindows,
  pointChange,
  printerSummaries,
  relativeChange,
  successRate,
  total,
} from "@/lib/statistics-overview";

const NOW = new Date(2026, 11, 6, 15, 30);

function day(bucket: string, values: Record<string, number | null>, keys = {}): BusinessMetricRow {
  return {
    keys: { bucket, ...keys },
    n: 1,
    values: Object.fromEntries(
      Object.entries(values).map(([name, value]) => [name, { value, n: 1 }]),
    ),
  };
}

describe("overviewWindows", () => {
  it("places the previous window right before the one ending today", () => {
    const windows = overviewWindows({ kind: "preset", preset: "7d" }, NOW);

    expect(windows?.current.days).toEqual([
      "2026-11-30",
      "2026-12-01",
      "2026-12-02",
      "2026-12-03",
      "2026-12-04",
      "2026-12-05",
      "2026-12-06",
    ]);
    expect(windows?.current.to).toEqual(new Date(2026, 11, 7));
    expect(windows?.previous.to).toEqual(windows?.current.from);
    expect(windows?.previous.days[0]).toBe("2026-11-23");
  });

  it("compares a calendar month with the same number of days before it", () => {
    const windows = overviewWindows({ kind: "preset", preset: "lastMonth" }, NOW);

    expect(windows?.current.days).toHaveLength(30);
    expect(windows?.current.days[0]).toBe("2026-11-01");
    expect(windows?.current.days.at(-1)).toBe("2026-11-30");
    expect(windows?.previous.days[0]).toBe("2026-10-02");
    expect(windows?.previous.days.at(-1)).toBe("2026-10-31");
  });

  it("keeps whole days across a daylight-saving change", () => {
    const windows = overviewWindows(
      { kind: "custom", start: "2026-03-20", through: "2026-04-05" },
      NOW,
    );

    expect(windows?.current.days).toHaveLength(17);
    expect(windows?.current.to).toEqual(new Date(2026, 3, 6));
  });

  it("has nothing to compare for all history", () => {
    expect(overviewWindows({ kind: "preset", preset: "all" }, NOW)).toBeNull();
  });
});

describe("outcomeDays", () => {
  it("counts a day without prints as zero", () => {
    const window = overviewWindows({ kind: "preset", preset: "7d" }, NOW)?.current;
    if (!window) throw new Error("a seven-day window");

    const days = outcomeDays(
      [day("2026-12-02", { completed: 3, failed: 1, cancelled: null })],
      window,
    );

    expect(days).toHaveLength(7);
    expect(days[0]).toEqual({ day: "2026-11-30", completed: 0, failed: 0, cancelled: 0 });
    expect(days[2]).toEqual({ day: "2026-12-02", completed: 3, failed: 1, cancelled: 0 });
  });
});

describe("total", () => {
  it("sums known values", () => {
    expect(total([day("a", { kg: 1.5 }), day("b", { kg: 2 })], "kg")).toBe(3.5);
  });

  it("stays unknown when no bucket knows the value", () => {
    expect(total([day("a", { kg: null })], "kg")).toBeNull();
  });
});

describe("successRate", () => {
  it("divides completed prints by every decided one", () => {
    expect(
      successRate([
        { day: "a", completed: 3, failed: 1, cancelled: 5 },
        { day: "b", completed: 1, failed: 0, cancelled: 0 },
      ]),
    ).toBe(0.8);
  });

  it("has no rate without a decided print", () => {
    expect(successRate([{ day: "a", completed: 0, failed: 0, cancelled: 2 }])).toBeNull();
  });
});

describe("relativeChange", () => {
  it.each([
    [110, 100, "up", 10],
    [90, 100, "down", -10],
    [100.2, 100, "flat", 0.2],
  ] as const)("compares %s with %s", (current, previous, trend, amount) => {
    expect(relativeChange(current, previous)).toMatchObject({ trend, unit: "percent" });
    expect(relativeChange(current, previous)?.amount).toBeCloseTo(amount);
  });

  it.each([
    [5, 0],
    [5, null],
    [null, 5],
  ])("has no change from %s to %s", (current, previous) => {
    expect(relativeChange(current, previous)).toBeNull();
  });
});

describe("pointChange", () => {
  it("reports rates in percentage points", () => {
    const change = pointChange(0.932, 0.926);

    expect(change).toMatchObject({ unit: "points", trend: "up" });
    expect(change?.amount).toBeCloseTo(0.6);
  });
});

describe("printerSummaries", () => {
  it("groups each printer's days, busiest first", () => {
    const window = overviewWindows({ kind: "preset", preset: "7d" }, NOW)?.current;
    if (!window) throw new Error("a seven-day window");
    const voron = { printer_id: 1, printer_name: "Voron" };
    const ender = { printer_id: 3, printer_name: "Ender" };

    const [first, second] = printerSummaries(
      [
        day("2026-12-05", { completed: 1, failed: 0, cancelled: 0, total_cost: 0.5 }, voron),
        day("2026-12-05", { completed: 4, failed: 1, cancelled: 0, total_cost: 2 }, ender),
        day("2026-12-06", { completed: 0, failed: 2, cancelled: 1, total_cost: null }, ender),
      ],
      window,
    );

    expect(first).toMatchObject({
      id: 3,
      name: "Ender",
      completed: 4,
      failed: 3,
      cancelled: 1,
      costPerPrint: 2,
    });
    expect(first?.rate).toBeCloseTo(4 / 7);
    expect(first?.daily.slice(-2)).toEqual([0.8, 0]);
    expect(first?.daily[0]).toBeNull();
    expect(second).toMatchObject({ id: 1, rate: 1 });
  });
});
