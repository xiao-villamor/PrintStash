/*
 * Alignment lays a re-exported or turned version back onto the reference
 * without inventing a move for a part already in place, and without letting
 * a real design change drag the rest of the part.
 */
import { Matrix4, Vector3 } from "three";
import { describe, expect, it } from "vitest";
import {
  alignMesh,
  areaCentroid,
  bedTurns,
  quarterTurns,
  samplePoints,
  solve,
} from "@/lib/mesh-alignment";
import { meshSurface } from "@/lib/mesh-deviation";
import { boxSoup, bracketSoup, joinSoups, moveSoup } from "@/test-support/meshes";

function maxGap(a: Float32Array, b: Float32Array): number {
  let gap = 0;
  for (let index = 0; index < a.length; index += 1)
    gap = Math.max(gap, Math.abs(a[index] - b[index]));
  return gap;
}

describe("alignMesh", { timeout: 30_000 }, () => {
  const bracket = bracketSoup();
  const surface = meshSurface(bracket);

  it("keeps a version that already stands where the reference does", () => {
    const { matrix, residual } = alignMesh(surface, bracket);
    expect(residual).toBeLessThan(1e-3);
    expect(
      maxGap(new Float32Array(matrix), new Float32Array(new Matrix4().toArray())),
    ).toBeLessThan(1e-4);
  });

  it("lays a version re-exported around another origin back in place", () => {
    const moved = moveSoup(bracket, new Matrix4().makeTranslation(42, -17, 9));
    const { matrix, residual } = alignMesh(surface, moved);
    expect(residual).toBeLessThan(0.01);
    expect(maxGap(moveSoup(moved, new Matrix4().fromArray(matrix)), bracket)).toBeLessThan(0.01);
  });

  it("finds a version turned to print on another face", () => {
    const turned = moveSoup(
      bracket,
      new Matrix4()
        .makeTranslation(5, 60, -3)
        .multiply(new Matrix4().makeRotationX(Math.PI / 2))
        .multiply(new Matrix4().makeRotationZ(Math.PI)),
    );
    const { matrix, residual } = alignMesh(surface, turned);
    expect(residual).toBeLessThan(0.01);
    expect(maxGap(moveSoup(turned, new Matrix4().fromArray(matrix)), bracket)).toBeLessThan(0.01);
  });

  it("finds a version turned on the bed by any angle", () => {
    const turned = moveSoup(
      bracket,
      new Matrix4().makeTranslation(60, 25, 0).multiply(new Matrix4().makeRotationZ(-0.58)),
    );
    const { matrix, residual } = alignMesh(surface, turned);
    expect(residual).toBeLessThan(0.01);
    expect(maxGap(moveSoup(turned, new Matrix4().fromArray(matrix)), bracket)).toBeLessThan(0.01);
  });

  it("turns a symmetric part by half its period onto itself", () => {
    const cross = joinSoups(boxSoup([-20, -4, 0], [20, 4, 6]), boxSoup([-4, -20, 0], [4, 20, 6]));
    const turned = moveSoup(cross, new Matrix4().makeRotationZ(Math.PI / 4));
    const { matrix, residual } = alignMesh(meshSurface(cross), turned);
    expect(residual).toBeLessThan(0.01);
    const m = matrix;
    expect(Math.acos((m[0] + m[5] + m[10] - 1) / 2)).toBeCloseTo(Math.PI / 4, 3);
  });

  it.each([
    ["grown", 1.05],
    ["shrunk", 1 / 1.05],
  ])("never tilts a part that was only rescaled: %s", (_, scale) => {
    const box = boxSoup([0, 0, 0], [30, 20, 10]);
    const rescaled = moveSoup(
      box,
      new Matrix4()
        .makeTranslation(15, 10, 5)
        .multiply(new Matrix4().makeScale(scale, scale, scale))
        .multiply(new Matrix4().makeTranslation(-15, -10, -5)),
    );
    const { matrix: m } = alignMesh(meshSurface(box), rescaled);
    expect(m[0] + m[5] + m[10]).toBeCloseTo(3, 9);
  });

  it("undoes a small rigid move, whichever version is the reference", () => {
    const placement = new Matrix4()
      .makeTranslation(2.6, 0, 0)
      .multiply(new Matrix4().makeRotationZ((5 * Math.PI) / 180));
    const moved = moveSoup(bracket, placement);
    const forward = new Matrix4().fromArray(alignMesh(surface, moved).matrix);
    const backward = new Matrix4().fromArray(alignMesh(meshSurface(moved), bracket).matrix);
    expect(maxGap(moveSoup(moved, forward), bracket)).toBeLessThan(0.01);
    expect(maxGap(moveSoup(bracket, backward), moved)).toBeLessThan(0.01);
  });

  it("aligns the unchanged part when a feature was added", () => {
    const changed = joinSoups(bracket, boxSoup([2, 15, 5], [8, 21, 14]));
    const placement = new Matrix4()
      .makeTranslation(-30, 4, 2)
      .multiply(new Matrix4().makeRotationY(Math.PI / 2));
    const moved = moveSoup(changed, placement);
    const { matrix } = alignMesh(surface, moved);
    const back = moveSoup(moved, new Matrix4().fromArray(matrix));
    expect(maxGap(back.subarray(0, bracket.length), bracket)).toBeLessThan(0.05);
  });
});

describe("alignment helpers", () => {
  it("lists the 24 proper quarter-turn rotations once each", () => {
    const turns = quarterTurns();
    expect(turns).toHaveLength(24);
    expect(new Set(turns.map((turn) => turn.toArray().join())).size).toBe(24);
    for (const turn of turns) expect(turn.determinant()).toBe(1);
  });

  it("turns about each axis in 10° steps, leaving the quarter turns out", () => {
    const turns = bedTurns();
    expect(turns).toHaveLength(3 * 32);
    const quarter = quarterTurns().map((turn) => new Float32Array(turn.toArray()));
    for (const turn of turns) {
      expect(turn.determinant()).toBeCloseTo(1, 6);
      const entries = new Float32Array(turn.toArray());
      expect(quarter.every((other) => maxGap(entries, other) > 1e-3)).toBe(true);
    }
  });

  it("solves a linear system, refusing a singular one", () => {
    expect(
      solve([
        [2, 1, 5],
        [1, 3, 10],
      ]),
    ).toEqual([1, 3]);
    expect(
      solve([
        [1, 2, 3],
        [2, 4, 6],
      ]),
    ).toBeNull();
  });

  it("finds a box's area centroid", () => {
    expect(
      areaCentroid(boxSoup([0, 0, 0], [2, 4, 6])).distanceTo(new Vector3(1, 2, 3)),
    ).toBeLessThan(1e-6);
  });

  it("samples the same points on the surface for the same seed", () => {
    const soup = boxSoup([0, 0, 0], [2, 4, 6]);
    const first = samplePoints(soup, 50, 3);
    expect(first).toEqual(samplePoints(soup, 50, 3));
    expect(first).not.toEqual(samplePoints(soup, 50, 4));
    for (let index = 0; index < first.length; index += 3) {
      const [x, y, z] = first.subarray(index, index + 3);
      const onFace = [x, y, z].some(
        (value, axis) => Math.abs(value) < 1e-4 || Math.abs(value - [2, 4, 6][axis]) < 1e-4,
      );
      expect(onFace).toBe(true);
    }
  });
});
