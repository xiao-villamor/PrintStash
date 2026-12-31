/** Local calendar days and the two-pick range the date pickers share. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import { isDayKey, monthGrid, pickRangeDay } from "@/lib/calendar-days";

describe("isDayKey", () => {
  it("accepts only real calendar days", () => {
    expect(isDayKey("2028-02-29")).toBe(true);
    expect(isDayKey("2026-02-29")).toBe(false);
    expect(isDayKey("2026-3-5")).toBe(false);
    expect(isDayKey("")).toBe(false);
  });
});

describe("pickRangeDay", () => {
  it("closes a range with the second pick", () => {
    const first = pickRangeDay({ start: "2026-03-01", through: "2026-03-31" }, "2026-03-05");
    expect(first).toEqual({ start: "2026-03-05", through: null });
    expect(pickRangeDay(first, "2026-03-09")).toEqual({
      start: "2026-03-05",
      through: "2026-03-09",
    });
  });

  it("orders a second pick before the first", () => {
    expect(pickRangeDay({ start: "2026-03-05", through: null }, "2026-03-01")).toEqual({
      start: "2026-03-01",
      through: "2026-03-05",
    });
  });
});

describe("monthGrid", () => {
  it("pads a month to whole weeks from the locale's first weekday", () => {
    // March 2026 starts on a Sunday.
    const mondayFirst = monthGrid(new Date(2026, 2, 1), 1);
    expect(mondayFirst[0].slice(0, 6)).toEqual([null, null, null, null, null, null]);
    expect(mondayFirst[0][6]?.getDate()).toBe(1);
    expect(monthGrid(new Date(2026, 2, 1), 0)[0][0]?.getDate()).toBe(1);
    expect(mondayFirst.every((week) => week.length === 7)).toBe(true);
  });
});
