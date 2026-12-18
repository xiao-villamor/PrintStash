/*
 * Signed distance from points to a surface: outside reads positive, inside
 * negative, judged by the nearest face and by ray parity past the search cap.
 */
import { Matrix4, Vector3 } from "three";
import { describe, expect, it } from "vitest";
import {
  boundsDiagonal,
  enclosedVolume,
  isInside,
  meshSurface,
  signedDistance,
  signedDistances,
  surfaceNormal,
  triangleAreas,
} from "@/lib/mesh-deviation";
import { boxSoup, teeSoup } from "@/test-support/meshes";

const limits = { floor: 0.002, cap: 50 };

describe("signedDistance", () => {
  const surface = meshSurface(boxSoup([-1, -1, -1], [1, 1, 1]));

  it.each([
    ["outside a face", [3, 0, 0], 2],
    ["inside, near a face", [0.5, 0, 0], -0.5],
    ["outside past a corner", [2, 2, 2], Math.sqrt(3)],
    ["outside past an edge", [2, 2, 0], Math.SQRT2],
  ] as const)("reads a point %s with its side", (_, at, expected) => {
    expect(signedDistance(surface, new Vector3(...at), limits)).toBeCloseTo(expected, 5);
  });

  it("reads a point past an edge as outside whichever face the edge belongs to", () => {
    // The nearest point is on the edge between the +x and +y faces; the offset
    // is perpendicular to the +x face, where a hair of rounding flips its sign.
    const bar = meshSurface(boxSoup([-3, -15, 0], [3, 15, 5]));
    expect(signedDistance(bar, new Vector3(3 - 1e-6, 17, 2.5), limits)).toBeCloseTo(2, 5);
    expect(signedDistance(bar, new Vector3(-3 + 1e-6, -17, 2.5), limits)).toBeCloseTo(2, 5);
  });

  it("reads every point of a lengthened bar's new end as added", () => {
    const bar = meshSurface(boxSoup([-3, -15, 0], [3, 15, 5]));
    let lowest = Infinity;
    for (let y = 15.25; y <= 19; y += 0.25)
      for (let t = 0; t <= 1; t += 0.125) {
        for (const at of [
          [3, y, 5 * t],
          [-3, y, 5 * t],
          [-3 + 6 * t, y, 5],
          [-3 + 6 * t, y, 0],
          [3, -y, 5 * t],
          [-3 + 6 * t, -y, 5],
        ] as const)
          lowest = Math.min(lowest, signedDistance(bar, new Vector3(...at), limits));
      }
    expect(lowest).toBeGreaterThan(0);
  });

  it("reads the old face buried under a new rib as inside the new solid", () => {
    // The point lies in the plane of the plate's top beside the rib, as far
    // from that face's edge as from the rib's side: the offset to the face is
    // perpendicular to its normal, so the normal cannot tell the side.
    const tee = meshSurface(teeSoup(4));
    for (const x of [8.5, 9, 10, 11.5])
      for (const y of [3, 5, 7]) {
        // The rib's sides, the plate's bottom and its ends, whichever is nearest.
        const distance = Math.min(x - 8, 12 - x, 2, y, 10 - y);
        expect(signedDistance(tee, new Vector3(x, y, 2), limits)).toBeCloseTo(-distance, 5);
      }
  });

  it("reads a point on the surface as unchanged", () => {
    expect(signedDistance(surface, new Vector3(1.0005, 0.3, 0.2), limits)).toBe(0);
  });

  it("reads a point beyond the cap as the cap, on its side", () => {
    const big = meshSurface(boxSoup([-100, -100, -100], [100, 100, 100]));
    expect(signedDistance(big, new Vector3(0, 0, 0), { floor: 0.002, cap: 5 })).toBe(-5);
    expect(signedDistance(big, new Vector3(400, 0, 0), { floor: 0.002, cap: 5 })).toBe(5);
  });

  it("tells inside from outside by ray parity", () => {
    expect(isInside(surface, new Vector3(0.2, 0.1, -0.3))).toBe(true);
    expect(isInside(surface, new Vector3(4, 0, 0))).toBe(false);
  });

  it("moves the points before measuring", () => {
    const points = new Float32Array([2, 0, 0, 0, 0, 0]);
    const moved = new Matrix4().makeTranslation(1, 0, 0);
    expect([...signedDistances(surface, points, moved, limits)]).toEqual([2, 0]);
    expect([...signedDistances(surface, points, null, limits)]).toEqual([1, -1]);
  });

  it("reports progress up to the last point", () => {
    const seen: number[] = [];
    signedDistances(surface, new Float32Array(9), null, limits, (done) => seen.push(done));
    expect(seen.at(-1)).toBe(3);
  });

  it("reads a face normal through the reordered index", () => {
    for (let face = 0; face < 12; face += 1) {
      const normal = surfaceNormal(surface, face, new Vector3());
      expect(Math.abs(normal.x) + Math.abs(normal.y) + Math.abs(normal.z)).toBeCloseTo(1, 6);
    }
  });
});

describe("mesh measures", () => {
  it("reads a closed box's volume whichever way it is wound", () => {
    const soup = boxSoup([0, 0, 0], [2, 3, 4]);
    expect(enclosedVolume(soup)).toBeCloseTo(24, 5);
    const inverted = new Float32Array(soup);
    for (let base = 0; base < inverted.length; base += 9)
      for (let axis = 0; axis < 3; axis += 1)
        [inverted[base + 3 + axis], inverted[base + 6 + axis]] = [
          inverted[base + 6 + axis],
          inverted[base + 3 + axis],
        ];
    expect(enclosedVolume(inverted)).toBeCloseTo(24, 5);
  });

  it("gives each triangle its area", () => {
    const areas = triangleAreas(boxSoup([0, 0, 0], [2, 3, 4]));
    expect(areas).toHaveLength(12);
    expect(areas.reduce((sum, area) => sum + area, 0)).toBeCloseTo(2 * (6 + 8 + 12), 4);
  });

  it("measures the bounding diagonal", () => {
    expect(boundsDiagonal(boxSoup([0, 0, 0], [3, 4, 12]))).toBeCloseTo(13, 5);
  });
});
