/** A day without prints keeps its place on the axis instead of closing up the calendar. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { calendarBuckets } from "@/components/statistics/chart-format";

const range = { start: new Date(2026, 11, 1), through: new Date(2026, 11, 5) };

describe("calendarBuckets", () => {
  it("lists every day of the range in order", () => {
    expect(calendarBuckets(range, "day", 0, ["2026-12-04", "2026-12-02"])).toEqual([
      "2026-12-01",
      "2026-12-02",
      "2026-12-03",
      "2026-12-04",
      "2026-12-05",
    ]);
  });

  it.each([
    ["Monday", 0, ["2026-11-30", "2026-12-07"]],
    ["Sunday", 6, ["2026-11-29", "2026-12-06"]],
  ])("starts weeks on %s", (_name, weekStart, expected) => {
    const twoWeeks = { start: new Date(2026, 11, 1), through: new Date(2026, 11, 9) };
    expect(calendarBuckets(twoWeeks, "week", weekStart, [])).toEqual(expected);
  });

  it("crosses the year month by month", () => {
    const winter = { start: new Date(2026, 10, 20), through: new Date(2027, 0, 3) };
    expect(calendarBuckets(winter, "month", 0, [])).toEqual([
      "2026-11-01",
      "2026-12-01",
      "2027-01-01",
    ]);
  });

  it("spans all history between its recorded ends", () => {
    expect(calendarBuckets(null, "month", 0, ["2026-12-01", "2026-10-01"])).toEqual([
      "2026-10-01",
      "2026-11-01",
      "2026-12-01",
    ]);
  });

  it("is empty for a history without records", () => {
    expect(calendarBuckets(null, "day", 0, [])).toEqual([]);
  });
});
