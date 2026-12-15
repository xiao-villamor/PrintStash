/** A day still in progress joins the line dashed instead of reading as a fall. */
import { describe, expect, it } from "vitest";

import { drawn } from "@/components/statistics/chart-format";

const NOW = new Date(2026, 11, 15, 12);
const points = [
  { day: "2026-12-13", current: 8 },
  { day: "2026-12-14", current: 9 },
  { day: "2026-12-15", current: 2 },
];

describe("drawn", () => {
  it("bridges the settled line to today with a dashed segment", () => {
    expect(
      drawn(points, "day", NOW).map(({ settled, running, partial }) => [settled, running, partial]),
    ).toEqual([
      [8, null, false],
      [9, 9, false],
      [null, 2, true],
    ]);
  });

  it("draws a window that ended before today as settled", () => {
    const earlier = new Date(2026, 11, 20);
    expect(
      drawn(points, "day", earlier).every((point) => point.running === null && !point.partial),
    ).toBe(true);
  });

  it("reads a running month the same way", () => {
    const months = [
      { day: "2026-11-01", current: 40 },
      { day: "2026-12-01", current: 12 },
    ];
    expect(drawn(months, "month", NOW).at(-1)).toMatchObject({ settled: null, partial: true });
  });
});
