/*
 * Each distinct corner of a triangle soup is measured once, so the welded
 * points must map back to every corner exactly.
 */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { weldCorners } from "@/lib/mesh-weld";
import { boxSoup, joinSoups } from "@/test-support/meshes";

describe("weldCorners", () => {
  it("measures each shared corner of a mesh once", () => {
    const soup = boxSoup([-1, -1, -1], [1, 1, 1]);
    const { points, corners } = weldCorners(soup);
    expect(points.length / 3).toBe(8);
    expect(corners).toHaveLength(36);
    for (let corner = 0; corner < corners.length; corner += 1)
      expect([...points.subarray(corners[corner] * 3, corners[corner] * 3 + 3)]).toEqual([
        ...soup.subarray(corner * 3, corner * 3 + 3),
      ]);
  });

  it("preserves first-seen indices on a repeated half-millimetre grid", () => {
    const side = 256;
    const indices = Array.from({ length: side * side }, (_, i) => i);
    const grid = new Float32Array(
      indices.flatMap((i) => [(i % side) / 2, Math.floor(i / side) / 2, 32]),
    );
    const soup = joinSoups(grid, grid);

    const { points, corners } = weldCorners(soup);

    expect(points).toHaveLength(grid.length);
    expect(points.every((value, i) => value === grid[i])).toBe(true);
    expect(corners).toHaveLength(indices.length * 2);
    expect(corners.every((point, i) => point === i % indices.length)).toBe(true);
  });

  it("treats negative zero as zero", () => {
    const soup = new Float32Array([0, 1, 2, -0, 1, 2, 0, 1, -0, 0, 1, 0]);

    const { points, corners } = weldCorners(soup);

    expect([...points]).toEqual([0, 1, 2, 0, 1, -0]);
    expect([...corners]).toEqual([0, 0, 1, 1]);
  });

  it("keeps adjacent Float32 positions distinct", () => {
    const next = 1 + 2 ** -23;
    const soup = new Float32Array([1, 0, 0, next, 0, 0, 1, 0, 0]);

    const { points, corners } = weldCorners(soup);

    expect([...points]).toEqual([1, 0, 0, next, 0, 0]);
    expect([...corners]).toEqual([0, 1, 0]);
  });

  it("returns empty mappings for an empty mesh", () => {
    const { points, corners } = weldCorners(new Float32Array());

    expect(points).toHaveLength(0);
    expect(corners).toHaveLength(0);
  });

  it("refuses positions that are not xyz triples", () => {
    expect(() => weldCorners(new Float32Array(4))).toThrow("mesh_positions_not_xyz");
  });
});
