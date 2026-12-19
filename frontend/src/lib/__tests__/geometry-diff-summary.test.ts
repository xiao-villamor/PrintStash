/*
 * What a person reads from a measured comparison: the colour scale, the
 * figures at the chosen tolerance and the removed shell. A reading within the
 * tolerance is unchanged; one at the search cap is only a lower bound.
 */
import { describe, expect, it } from "vitest";
import {
  deviationColor,
  deviationColors,
  deviationRange,
  linearRgb,
  niceCeiling,
  removedTriangles,
  summarizeDeviation,
} from "@/lib/geometry-diff-summary";
import { boxSoup, joinSoups } from "@/test-support/meshes";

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
    expect(deviationRange(values, 0.1)).toBe(3);
    expect(deviationRange(new Float32Array([0.01, -0.02]), 0.1)).toBe(0.4);
    expect(deviationRange(new Float32Array([0.15]), 0.1)).toBe(0.2);
  });

  const palette = { same: [0.5, 0.5, 0.5], added: [1, 0.5, 0], removed: [0, 0.25, 1] } as const;

  it("keeps a reading within the tolerance unchanged, colouring the rest by side", () => {
    expect(deviationColor(0.05, 0.1, 2, palette)).toEqual([0.5, 0.5, 0.5]);
    expect(deviationColor(-0.1, 0.1, 2, palette)).toEqual([0.5, 0.5, 0.5]);
    expect(deviationColor(2, 0.1, 2, palette)).toEqual([1, 0.5, 0]);
    expect(deviationColor(-5, 0.1, 2, palette)).toEqual([0, 0.25, 1]);
    const justPast = deviationColor(0.11, 0.1, 2, palette);
    expect(justPast[0]).toBeGreaterThan(0.6);
    expect(justPast[0]).toBeLessThan(0.75);
  });

  it("writes the same colours as RGBA bytes for every corner", () => {
    const values = new Float32Array([0, 0.11, 1, 3, -0.11, -1, -3]);
    const bytes = deviationColors(values, 0.1, 2, palette);
    expect(bytes).toHaveLength(28);
    values.forEach((value, corner) => {
      const expected = deviationColor(value, 0.1, 2, palette).map((channel) =>
        Math.round(channel * 255),
      );
      expect([...bytes.subarray(corner * 4, corner * 4 + 3)].map(Number)).toEqual(
        expected.map((channel) => expect.closeTo(channel, 0)),
      );
      expect(bytes[corner * 4 + 3]).toBe(255);
    });
  });
});

describe("linearRgb", () => {
  it("decodes a CSS colour to the linear channels vertex colours are read in", () => {
    expect(linearRgb("#ffffff")).toEqual([1, 1, 1]);
    expect(linearRgb("#000000")).toEqual([0, 0, 0]);
    // sRGB 0.5 is about 0.214 of the light; read as linear it would show far paler.
    for (const channel of linearRgb("#808080")) expect(channel).toBeCloseTo(0.2159, 4);
    const [red, green, blue] = linearRgb("#a4742d");
    expect(red).toBeCloseTo(0.3712, 3);
    expect(green).toBeCloseTo(0.1746, 3);
    expect(blue).toBeCloseTo(0.0262, 3);
  });

  it("refuses anything but a six-digit hex colour", () => {
    expect(() => linearRgb("oklch(0.5 0.1 80)")).toThrow("deviation_colour_unreadable");
  });
});

describe("summarizeDeviation", () => {
  const prepared = {
    referenceSoup: new Float32Array(18),
    compareSoup: new Float32Array(18),
    referenceAreas: new Float32Array([1, 3]),
    compareAreas: new Float32Array([2, 2]),
    referenceVolume: 100,
    compareVolume: 120,
    cap: 10,
  };

  it("reads material from both directions", () => {
    const summary = summarizeDeviation(
      {
        compare: new Float32Array([0, 0, 0, 0.5, 0, 0]),
        reference: new Float32Array([0, 0, 0, 0, 2.5, -0.2]),
      },
      prepared,
      0.1,
    );
    expect(summary.maxAdded).toBeCloseTo(0.5);
    expect(summary.maxRemoved).toBeCloseTo(2.5);
    // The second triangle of each side changed: (2 + 3) of 8.
    expect(summary.changedFraction).toBeCloseTo(5 / 8);
    expect(summary.addedBeyond).toBe(false);
    expect(summary).toMatchObject({ referenceVolume: 100, compareVolume: 120 });
  });

  it("knows a reading at the cap is only a lower bound", () => {
    const summary = summarizeDeviation(
      { compare: new Float32Array([10, 0, 0, 0, 0, 0]), reference: new Float32Array(6) },
      prepared,
      0.1,
    );
    expect(summary.addedBeyond).toBe(true);
    expect(summary.removedBeyond).toBe(false);
  });

  it("keeps the reference triangles the compare version left", () => {
    const soup = joinSoups(boxSoup([0, 0, 0], [1, 1, 1]).subarray(0, 18));
    const removed = removedTriangles(soup, new Float32Array([0, 0, 0, 0, 0.5, 0]), 0.1);
    expect(removed).toEqual(soup.subarray(9, 18));
  });
});
