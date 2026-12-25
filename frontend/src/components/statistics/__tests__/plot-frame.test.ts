/** Two ranges share one calendar: moving between them keeps every shared day in step with its axis. */
// @vitest-environment node
import { describe, expect, it } from "vitest";

import {
  betweenFrames,
  bucketTicks,
  columnPath,
  columnWindow,
  dayNumber,
  linePaths,
  restFrame,
  type PlotTarget,
} from "@/components/statistics/plot-frame";

function days(first: string, count: number) {
  return Array.from({ length: count }, (_, index) =>
    new Date((dayNumber(first) + index) * 86_400_000).toISOString().slice(0, 10),
  );
}

function target(override: Partial<PlotTarget>): PlotTarget {
  return {
    points: [],
    start: 0,
    end: 10,
    top: 10,
    valueTicks: [],
    bucketTicks: [],
    gutter: 40,
    span: 1,
    level: null,
    columns: true,
    ...override,
  };
}

const point = (at: number, value: number | null) => ({ at, values: { value } });
const screen = (frame: { start: number; end: number }, at: number) =>
  (at - frame.start) / (frame.end - frame.start);

describe("bucketTicks", () => {
  const name = (day: string) => day.slice(5);

  it("names only as many days as fit", () => {
    const ticks = bucketTicks(days("2026-12-01", 30), "day", 600, name);
    expect(ticks.length).toBeGreaterThan(2);
    expect((600 / 30) * (ticks[1]!.at - ticks[0]!.at)).toBeGreaterThanOrEqual(5 * 7.2 + 28);
  });

  it("names the same dates whichever day the range starts on", () => {
    const named = (first: string) =>
      bucketTicks(days(first, 30), "day", 1200, name)
        .map((tick) => tick.at)
        .filter((at) => at >= dayNumber("2026-12-03") && at <= dayNumber("2026-12-30"));
    expect(named("2026-12-01")).toEqual(named("2026-12-02"));
  });

  it("names the last bucket when no stride fits", () => {
    expect(bucketTicks(["2026-12-01", "2026-12-02"], "day", 20, name)).toEqual([
      { at: dayNumber("2026-12-02"), label: "12-02" },
    ]);
  });

  it("names nothing without buckets", () => {
    expect(bucketTicks([], "month", 600, name)).toEqual([]);
  });
});

describe("columnWindow", () => {
  it("leaves half a bucket outside the columns at both ends", () => {
    const first = dayNumber("2026-12-07");
    expect(columnWindow(["2026-12-07", "2026-12-14"], "week")).toEqual({
      start: first - 3.5,
      end: first + 10.5,
    });
  });
});

describe("betweenFrames", () => {
  const near = restFrame(target({ start: 20, end: 30, points: [point(24, 4), point(26, 8)] }));
  const far = restFrame(
    target({ start: 0, end: 30, top: 20, points: [point(10, 6), point(24, 4), point(26, 8)] }),
  );

  it("starts at the old layout", () => {
    const frame = betweenFrames(near, far, 0);
    expect([frame.start, frame.end, frame.top].map((edge) => Math.round(edge))).toEqual([
      20, 30, 10,
    ]);
  });

  it("lands on the new layout", () => {
    const frame = betweenFrames(near, far, 1);
    expect([frame.start, frame.end, frame.top].map((edge) => Math.round(edge) + 0)).toEqual([
      0, 30, 20,
    ]);
  });

  it("moves a shared day in a straight line across the screen", () => {
    const half = betweenFrames(near, far, 0.5);
    expect(screen(half, 24)).toBeCloseTo((screen(near, 24) + screen(far, 24)) / 2);
  });

  it("raises a new column from the baseline", () => {
    const from = restFrame(target({ points: [point(1, 5), point(3, 5)] }));
    const to = restFrame(target({ points: [point(1, 5), point(2, 8), point(3, 5)] }));
    expect(betweenFrames(from, to, 0.5).points[1]).toEqual(point(2, 4));
  });

  it("bends a line from between its neighbours to a new day", () => {
    const from = restFrame(target({ columns: false, points: [point(1, 4), point(3, 6)] }));
    const to = restFrame(
      target({ columns: false, points: [point(1, 4), point(2, 9), point(3, 6)] }),
    );
    expect(betweenFrames(from, to, 0).points[1]).toEqual(point(2, 5));
  });

  it("shows a reading that replaces a gap at its real height", () => {
    const from = restFrame(target({ points: [point(1, null)] }));
    const to = restFrame(target({ points: [point(1, 7)] }));
    expect(betweenFrames(from, to, 0.2).points).toEqual([point(1, 7)]);
  });

  it("keeps a tick both layouts name fully drawn", () => {
    const tick = { at: 24, label: "24" };
    const frame = betweenFrames(
      restFrame(target({ bucketTicks: [tick] })),
      restFrame(target({ bucketTicks: [tick, { at: 10, label: "10" }] })),
      0.3,
    );
    expect(frame.bucketTicks).toEqual([
      { ...tick, opacity: 1 },
      { at: 10, label: "10", opacity: 0 },
    ]);
  });

  it("clears a leaving tick by halfway", () => {
    const frame = betweenFrames(
      restFrame(target({ bucketTicks: [{ at: 1, label: "1" }] })),
      restFrame(target({})),
      0.5,
    );
    expect(frame.bucketTicks).toEqual([{ at: 1, label: "1", opacity: 0 }]);
  });
});

describe("linePaths", () => {
  it("breaks the line at a missing reading", () => {
    const { line } = linePaths(
      [
        { x: 0, y: 5 },
        { x: 1, y: 6 },
        { x: 2, y: null },
        { x: 3, y: 7 },
        { x: 4, y: 8 },
      ],
      10,
    );
    expect(line.match(/M/g)).toHaveLength(2);
  });

  it("draws a reading alone between gaps as a dot without an area", () => {
    expect(linePaths([{ x: 3, y: 7 }], 10)).toEqual({ line: "M3.00,7.00h0.01", area: "" });
  });

  it("never swings past a peak", () => {
    const { line } = linePaths(
      [
        { x: 0, y: 10 },
        { x: 10, y: 2 },
        { x: 20, y: 9 },
      ],
      10,
    );
    const heights = [...line.matchAll(/,(-?[\d.]+)/g)].map((match) => Number(match[1]));
    expect(Math.min(...heights)).toBe(2);
  });
});

describe("columnPath", () => {
  it("draws nothing for a zero", () => {
    expect(columnPath(5, 4, 10, 10, 3)).toBe("");
  });

  it("stands on the baseline", () => {
    expect(columnPath(5, 4, 2, 10, 0)).toMatch(/^M3\.00,10\.00V2\.00.*V10\.00Z$/);
  });
});
