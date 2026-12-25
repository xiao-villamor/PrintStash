/*
 * Long edges are split before measuring, so a change at one end of a flat
 * face does not colour the whole face. The split must keep the surface, its
 * area and volume, and leave no cracks.
 */
import { describe, expect, it } from "vitest";
import { enclosedVolume, triangleAreas } from "@/lib/mesh-deviation";
import { refineSoup, refinementEdge } from "@/lib/mesh-refine";
import { weldCorners } from "@/lib/mesh-weld";
import { boxSoup } from "@/test-support/meshes";

describe("refineSoup", () => {
  it.each([
    {
      tie: "AB = BC = CA",
      triangle: [
        [0, 0, 0],
        [2, 2, 0],
        [0, 2, 2],
      ],
      expected: [
        [1, 1, 0, 1, 2, 1, 0, 2, 2],
        [1, 1, 0, 2, 2, 0, 1, 2, 1],
        [0, 1, 1, 1, 1, 0, 0, 2, 2],
        [0, 0, 0, 1, 1, 0, 0, 1, 1],
      ],
    },
    {
      tie: "BC = CA > AB",
      triangle: [
        [0, 0, 0],
        [2, 0, 0],
        [1, 2, 2],
      ],
      expected: [
        [0.5, 1, 1, 1.5, 1, 1, 1, 2, 2],
        [0, 0, 0, 1.5, 1, 1, 0.5, 1, 1],
        [0, 0, 0, 2, 0, 0, 1.5, 1, 1],
      ],
    },
  ])("preserves vertex order for $tie", ({ triangle, expected }) => {
    const refined = refineSoup(new Float32Array(triangle.flat()), 2.5);
    expect(new Uint32Array(refined.buffer)).toEqual(
      new Uint32Array(new Float32Array(expected.flat()).buffer),
    );
  });

  it("rounds each midpoint to Float32 before splitting again", () => {
    const x = 2 ** 24;
    const soup = new Float32Array([x, 0, 0, x + 6, 0, 0, x + 2, 1, 0]);
    const refined = refineSoup(soup, 3.5);
    expect(refined.length / 9).toBe(4);
    expect(refined.slice(-9)).toEqual(new Float32Array([x, 0, 0, x + 2, 0, 0, x + 2, 1, 0]));
  });

  it("splits long edges until none is longer than the limit", () => {
    const soup = boxSoup([0, 0, 0], [30, 10, 5]);
    const refined = refineSoup(soup, 2);
    expect(refined.length / 9).toBeGreaterThan(12);
    for (let base = 0; base < refined.length; base += 9)
      for (const [from, to] of [
        [0, 3],
        [3, 6],
        [6, 0],
      ])
        expect(
          Math.hypot(
            refined[base + to] - refined[base + from],
            refined[base + to + 1] - refined[base + from + 1],
            refined[base + to + 2] - refined[base + from + 2],
          ),
        ).toBeLessThanOrEqual(2 + 1e-5);
    const area = (values: Float32Array) => triangleAreas(values).reduce((sum, a) => sum + a, 0);
    expect(area(refined)).toBeCloseTo(area(soup), 2);
    expect(enclosedVolume(refined)).toBeCloseTo(enclosedVolume(soup), 2);
  });

  it("splits a shared edge at the same point from both sides, leaving no cracks", () => {
    const refined = refineSoup(boxSoup([0, 0, 0], [30, 10, 5]), 2);
    const { points, corners } = weldCorners(refined);
    const edges = new Map<string, number>();
    for (let corner = 0; corner < corners.length; corner += 3)
      for (const [a, b] of [
        [corner, corner + 1],
        [corner + 1, corner + 2],
        [corner + 2, corner],
      ]) {
        const key = [corners[a], corners[b]].sort((x, y) => x - y).join();
        edges.set(key, (edges.get(key) ?? 0) + 1);
      }
    expect(points.length).toBeGreaterThan(0);
    expect([...edges.values()].every((uses) => uses === 2)).toBe(true);
  });

  it("never splits a triangle whose lengths are not numbers", () => {
    expect(refineSoup(new Float32Array(9).fill(Number.NaN), 1)).toHaveLength(9);
  });

  it("leaves a fine mesh as it is", () => {
    const soup = boxSoup([0, 0, 0], [1, 1, 1]);
    expect(refineSoup(soup, 5)).toEqual(soup);
  });

  it("chooses a hundredth of the size, coarser when the budget is small", () => {
    const soup = boxSoup([0, 0, 0], [30, 40, 0.001]);
    expect(refinementEdge(soup, 1_000_000)).toBeCloseTo(0.5, 3);
    expect(refinementEdge(soup, 100)).toBeCloseTo(Math.sqrt((2 * 2400) / 100), 1);
  });
});
