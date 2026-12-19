/*
 * Each distinct corner of a triangle soup is measured once, so the welded
 * points must map back to every corner exactly.
 */
import { describe, expect, it } from "vitest";
import { weldCorners } from "@/lib/mesh-weld";
import { boxSoup } from "@/test-support/meshes";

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

  it("treats negative zero as zero", () => {
    const { points } = weldCorners(new Float32Array([0, 1, 2, -0, 1, 2, 0, 1, -0, 0, 1, 0]));
    expect(points.length / 3).toBe(2);
  });

  it("refuses positions that are not xyz triples", () => {
    expect(() => weldCorners(new Float32Array(4))).toThrow("mesh_positions_not_xyz");
  });
});
