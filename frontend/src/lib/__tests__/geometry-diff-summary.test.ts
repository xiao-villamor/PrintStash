/*
 * What a person reads from a measured comparison at the chosen tolerance, and
 * the colour scale the map looks each distance up in. A reading within the
 * tolerance is unchanged; one at the search cap is only a lower bound.
 */
import { describe, expect, it } from "vitest";
import { DEVIATION_TOLERANCES, readDeviations } from "@/lib/deviation-levels";
import {
  deviationColor,
  deviationRamp,
  linearRgb,
  RAMP_TEXELS,
  summarizeDeviation,
  type MeasuredPair,
} from "@/lib/geometry-diff-summary";
import { MeasuredMesh, MeshReadings } from "@/lib/measured-mesh";

const palette = { same: [0.5, 0.5, 0.5], added: [1, 0.5, 0], removed: [0, 0.25, 1] } as const;

describe("deviationColor", () => {
  it("keeps a reading within the tolerance unchanged, colouring the rest by side", () => {
    expect(deviationColor(0.05, 0.1, 2, palette)).toEqual([0.5, 0.5, 0.5]);
    expect(deviationColor(-0.1, 0.1, 2, palette)).toEqual([0.5, 0.5, 0.5]);
    expect(deviationColor(2, 0.1, 2, palette)).toEqual([1, 0.5, 0]);
    expect(deviationColor(-5, 0.1, 2, palette)).toEqual([0, 0.25, 1]);
    const justPast = deviationColor(0.11, 0.1, 2, palette);
    expect(justPast[0]).toBeGreaterThan(0.6);
    expect(justPast[0]).toBeLessThan(0.75);
  });
});

/** The sRGB byte the GPU decodes back to `linear`. */
function encoded(linear: number) {
  const value = linear <= 0.0031308 ? linear * 12.92 : 1.055 * linear ** (1 / 2.4) - 0.055;
  return Math.round(value * 255);
}

/** The texel a distance falls in, as the texture's transform reads it. */
function texelOf(distance: number, range: number) {
  return Math.floor((0.5 + distance / (2 * range)) * RAMP_TEXELS);
}

describe("deviationRamp", () => {
  const rgb = (ramp: Uint8Array, texel: number) => [...ramp.subarray(texel * 4, texel * 4 + 3)];

  it("holds the scale's colours, sRGB-encoded, across −range to +range", () => {
    const ramp = deviationRamp(0.1, 2, palette, false);
    expect(ramp).toHaveLength(RAMP_TEXELS * 4);
    for (const distance of [-1.9, -0.6, 0, 0.6, 1.9]) {
      const texel = texelOf(distance, 2);
      const middle = ((texel + 0.5) / RAMP_TEXELS - 0.5) * 4;
      expect(rgb(ramp, texel)).toEqual(
        deviationColor(middle, 0.1, 2, palette).map((channel) => encoded(channel)),
      );
      expect(ramp[texel * 4 + 3]).toBe(255);
    }
    expect(rgb(ramp, texelOf(-1.9, 2))[2]).toBeGreaterThan(rgb(ramp, texelOf(-0.6, 2))[2]);
  });

  it("keeps an exact match unchanged however broad the range", () => {
    // Each texel spans 0.2 mm here, ten times the tolerance.
    const ramp = deviationRamp(0.02, 400, palette, false);
    const same = palette.same.map((channel) => encoded(channel));
    expect(rgb(ramp, texelOf(0, 400))).toEqual(same);
    expect(rgb(ramp, texelOf(-1e-6, 400))).toEqual(same);
    expect(rgb(ramp, texelOf(1, 400))).not.toEqual(same);
  });

  it("reads the other way round for the reference side", () => {
    const ramp = deviationRamp(0.1, 2, palette, true);
    const texel = texelOf(1.9, 2);
    const middle = ((texel + 0.5) / RAMP_TEXELS - 0.5) * 4;
    // Outside the new version, the reference shows what was removed.
    expect(rgb(ramp, texel)).toEqual(
      deviationColor(-middle, 0.1, 2, palette).map((channel) => encoded(channel)),
    );
    expect(rgb(ramp, texel)[2]).toBeGreaterThan(rgb(ramp, texel)[0]);
  });
});

describe("linearRgb", () => {
  it("decodes a CSS colour to the linear channels the scale mixes in", () => {
    expect(linearRgb("#ffffff")).toEqual([1, 1, 1]);
    expect(linearRgb("#000000")).toEqual([0, 0, 0]);
    // sRGB 0.5 is about 0.214 of the light.
    for (const channel of linearRgb("#808080")) expect(channel).toBeCloseTo(0.2159, 4);
    const [red, green, blue] = linearRgb("#a4742d");
    expect(red).toBeCloseTo(0.3712, 3);
    expect(green).toBeCloseTo(0.1746, 3);
    expect(blue).toBeCloseTo(0.0262, 3);
  });

  it("round-trips a token through the scale unchanged", () => {
    const token = linearRgb("#d4d4d4");
    const ramp = deviationRamp(0.1, 2, { same: token, added: token, removed: token }, false);
    expect([...ramp.subarray(0, 3)]).toEqual([0xd4, 0xd4, 0xd4]);
  });

  it("refuses anything but a six-digit hex colour", () => {
    expect(() => linearRgb("oklch(0.5 0.1 80)")).toThrow("deviation_colour_unreadable");
  });
});

/** A mesh as the workers report it: two triangles of the given areas. */
function mesh(areas: [number, number], volume: number) {
  return new MeasuredMesh(new Float32Array(18), {
    bounds: { min: [0, 0, 0], max: [1, 1, 1] },
    area: areas[0] + areas[1],
    volume,
  });
}

function readings(distances: number[], areas: [number, number]) {
  const values = new Float32Array(distances);
  const { outside, ...facts } = readDeviations(values, new Float32Array(areas));
  return new MeshReadings(values, outside, facts);
}

describe("summarizeDeviation", () => {
  const pair: MeasuredPair = {
    reference: mesh([1, 3], 100),
    compare: mesh([2, 2], 120),
    cap: 10,
  };

  it("reads material from both directions", () => {
    const summary = summarizeDeviation(
      pair,
      {
        compare: readings([0, 0, 0, 0.5, 0, 0], [2, 2]),
        reference: readings([0, 0, 0, 0, 2.5, -0.2], [1, 3]),
      },
      0.1,
    );
    expect(summary.maxAdded).toBeCloseTo(0.5);
    expect(summary.maxRemoved).toBeCloseTo(2.5);
    // The second triangle of each side changed: (2 + 3) of 8.
    expect(summary.changedFraction).toBeCloseTo(5 / 8);
    expect(summary.addedBeyond).toBe(false);
    expect(summary).toMatchObject({ referenceVolume: 100, compareVolume: 120, range: 0.5 });
  });

  it("looks every tolerance up from the same readings", () => {
    const deviations = {
      compare: readings([0, 0, 0, 0.3, 0, 0], [2, 2]),
      reference: readings([0, 0, 0, 0, 0, 0], [1, 3]),
    };
    const changed = DEVIATION_TOLERANCES.map(
      (tolerance) => summarizeDeviation(pair, deviations, tolerance).changedFraction,
    );
    expect(changed).toEqual([2 / 8, 2 / 8, 2 / 8, 2 / 8, 0, 0]);
  });

  it("knows a reading at the cap is only a lower bound", () => {
    const summary = summarizeDeviation(
      pair,
      {
        compare: readings([10, 0, 0, 0, 0, 0], [2, 2]),
        reference: readings([0, 0, 0, 0, 0, 0], [1, 3]),
      },
      0.1,
    );
    expect(summary.addedBeyond).toBe(true);
    expect(summary.removedBeyond).toBe(false);
  });
});
