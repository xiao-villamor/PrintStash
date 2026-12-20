/*
 * A worker reads a mesh's distances against every tolerance once, so the page
 * only looks the chosen tolerance up: the changed area, the end of the colour
 * scale, and the triangles standing outside, furthest first.
 */
import { describe, expect, it } from "vitest";
import {
  DEVIATION_TOLERANCES,
  deviationRanges,
  isDeviationTolerance,
  niceCeiling,
  readDeviations,
} from "@/lib/deviation-levels";

/** One reading per corner, three corners per triangle. */
function corners(...triangles: [number, number, number][]) {
  return new Float32Array(triangles.flat());
}

const at = (tolerance: number) => DEVIATION_TOLERANCES.findIndex((each) => each === tolerance);

describe("readDeviations", () => {
  const distances = corners(
    [0, 0, 0], // unchanged
    [0, 0.3, 0], // outside by 0.3
    [0, -0.7, 0], // inside by 0.7
    [2, 0, 0.06], // outside by 2
  );
  const areas = new Float32Array([1, 2, 4, 8]);
  const reading = readDeviations(distances, areas);

  it("finds the furthest reading each way", () => {
    expect(reading.furthestOutside).toBeCloseTo(2);
    expect(reading.furthestInside).toBeCloseTo(0.7);
  });

  it.each([
    [0.02, 2 + 4 + 8],
    [0.1, 2 + 4 + 8],
    [0.5, 4 + 8],
    [1, 8],
  ])("adds up the area changed beyond ±%f mm", (tolerance, area) => {
    expect(reading.levels[at(tolerance)].changedArea).toBeCloseTo(area);
  });

  it("lists the triangles outside, furthest first, so each tolerance is a prefix", () => {
    // Triangle 3 stands out beyond every tolerance, triangle 1 up to 0.2 mm.
    expect([...reading.outside]).toEqual([9, 10, 11, 3, 4, 5]);
    expect(reading.levels[at(0.02)].outsideCorners).toBe(6);
    expect(reading.levels[at(0.2)].outsideCorners).toBe(6);
    expect(reading.levels[at(0.5)].outsideCorners).toBe(3);
    expect(reading.levels[at(1)].outsideCorners).toBe(3);
  });

  it("never counts material inside the other mesh as outside it", () => {
    const inside = readDeviations(corners([-3, -3, -3]), new Float32Array([1]));
    expect(inside.outside).toHaveLength(0);
    expect(inside.levels.every((level) => level.outsideCorners === 0)).toBe(true);
  });

  it("refuses readings that do not match the triangles", () => {
    expect(() => readDeviations(new Float32Array(4), new Float32Array(1))).toThrow(
      "deviation_readings_mismatched",
    );
  });
});

describe("deviation scale", () => {
  it.each([
    [0.07, 0.08],
    [2.8, 3],
    [3.2, 4],
    [7, 8],
    [9, 10],
    [12, 15],
  ])("rounds %f up to the step %f", (value, expected) => {
    expect(niceCeiling(value)).toBeCloseTo(expected, 9);
  });

  it("ends the scale at the 98th percentile beyond the tolerance, at least twice the tolerance", () => {
    const values = new Float32Array(1000).map((_, index) => (index < 990 ? 2.7 : 40));
    expect(deviationRanges(values)[at(0.1)]).toBe(3);
    expect(deviationRanges(new Float32Array([0.01, -0.02]))[at(0.1)]).toBe(0.4);
    expect(deviationRanges(new Float32Array([0.15]))[at(0.1)]).toBe(0.2);
  });

  it("reads the scale of every tolerance from the same readings", () => {
    const ranges = deviationRanges(new Float32Array([0.04, -0.25, 0.25, 0.75]));
    // Nothing beyond 1 mm: that scale falls back to four times the tolerance.
    expect(ranges.map((range) => Number(range.toFixed(6)))).toEqual([0.8, 0.8, 0.8, 0.8, 1, 4]);
  });

  it("knows the tolerances a person can choose", () => {
    expect(isDeviationTolerance(0.1)).toBe(true);
    expect(isDeviationTolerance(0.3)).toBe(false);
  });
});
