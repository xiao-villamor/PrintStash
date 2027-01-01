/** Object orientation honors the selected surface and the printer's usable volume. */
// @vitest-environment node
import { Euler, Matrix4, Quaternion, Vector3 } from "three";
import { describe, expect, it } from "vitest";
import { boxSoup, joinSoups, moveSoup, teeSoup } from "@/test-support/meshes";
import { autoOrient, placeOnFace } from "../orientation";
import {
  atPose,
  inspectPlate,
  origin,
  type MeshSource,
  type Piece,
  type PrintableBed,
} from "../placement";

const block: MeshSource = {
  name: "Block.stl",
  file: null,
  positions: boxSoup([1, 2, 3], [11, 22, 33]),
};
const bed = { width: 250, depth: 250, height: 250 };
const pose = { ...origin, rx: 31, ry: -28, rz: 17, x: -7, y: 8, scale: 150 };
const down = new Vector3(0, 0, -1);

function orient(piece: Piece, limits: PrintableBed = bed) {
  const next = autoOrient(piece, limits);
  if (!next) throw new Error("Missing orientation");
  const ready = atPose(piece.source, next);
  expect(inspectPlate([ready], limits)).toBeNull();
  return ready;
}

describe("placeOnFace", () => {
  it("rotates the chosen outward normal onto the bed", () => {
    const piece = atPose(block, pose);
    const normal = new Vector3(0, 1, 0).applyEuler(piece.rotation).multiplyScalar(5);
    const input = normal.clone();
    const ready = atPose(block, placeOnFace(piece, normal));
    expect(new Vector3(0, 1, 0).applyEuler(ready.rotation).distanceTo(down)).toBeLessThan(1e-8);
    const before = new Quaternion().setFromEuler(piece.rotation);
    const after = new Quaternion().setFromEuler(ready.rotation);
    expect(before.angleTo(after)).toBeCloseTo(normal.angleTo(down), 8);
    expect(ready.pose).toMatchObject({ x: -7, y: 8, scale: 150 });
    expect(ready.height).toBeCloseTo(30);
    expect(normal).toEqual(input);
  });
  it("leaves a downward face unchanged", () => {
    const piece = atPose(block, { ...pose, rz: 745 });
    expect(placeOnFace(piece, down)).toEqual(piece.pose);
  });
  it("aligns a nearly upward face without a residual tilt", () => {
    const piece = atPose(block, origin);
    const top = new Vector3(1e-5, 0, 1).normalize();
    const next = placeOnFace(piece, top);
    expect(top.applyEuler(atPose(block, next).rotation).distanceTo(down)).toBeLessThan(1e-9);
  });
  it("flips a directly upward face deterministically", () => {
    const piece = atPose(block, origin);
    const top = new Vector3(0, 0, 1);
    const next = placeOnFace(piece, top);
    expect(placeOnFace(piece, top)).toEqual(next);
    expect(top.applyEuler(atPose(block, next).rotation).distanceTo(down)).toBeLessThan(1e-8);
  });
  it.each([
    { label: "zero", normal: new Vector3() },
    { label: "non-finite", normal: new Vector3(NaN, 0, 1) },
  ])("rejects an unusable face direction ($label)", ({ normal }) => {
    expect(() => placeOnFace(atPose(block, origin), normal)).toThrow(RangeError);
  });
});

describe("autoOrient", () => {
  it("rests a tall box on its broad face", () => {
    const piece = atPose(block, { ...origin, x: -10, y: 20, scale: 150 });
    const ready = orient(piece);
    expect(ready.pose).toMatchObject({ x: -10, y: 20, scale: 150 });
    expect(ready.height).toBeCloseTo(15);
    expect(ready.width * ready.depth).toBeCloseTo(1350);
  });
  it("recognizes a tilted source face beyond the six axes", () => {
    const tilt = new Euler(0.61, -0.37, 0.19, "ZYX");
    const matrix = new Matrix4().makeRotationFromEuler(tilt).setPosition(76, -92, 48);
    const piece = atPose({ ...block, positions: moveSoup(block.positions, matrix) }, pose);
    const ready = orient(piece);
    const axis = new Vector3(1, 0, 0).applyEuler(tilt).applyEuler(ready.rotation);
    expect(Math.abs(axis.z)).toBeCloseTo(1, 8);
    expect(ready.height).toBeCloseTo(15, 3);
    expect(ready.pose).toMatchObject({ x: -7, y: 8, scale: 150 });
  });
  it("aligns a tilted base with a narrow print bed", () => {
    const tilt = new Euler(0.61, -0.37, 0.19, "ZYX");
    const matrix = new Matrix4().makeRotationFromEuler(tilt).setPosition(76, -92, 48);
    const piece = atPose({ ...block, positions: moveSoup(block.positions, matrix) }, origin);
    const ready = orient(piece, { width: 20.01, depth: 30.01, height: 10.01 });
    expect(ready.pose).toMatchObject({ x: 0, y: 0, scale: 100 });
    expect(ready.width).toBeCloseTo(20, 3);
    expect(ready.depth).toBeCloseTo(30, 3);
  });
  it("prefers the supported side of a tee", () => {
    const source = { ...block, positions: teeSoup(6) };
    const ready = orient(atPose(source, { ...origin, rx: 180 }));
    expect(down.clone().applyEuler(ready.rotation).z).toBeCloseTo(-1);
  });
  it("preserves an already stable placement", () => {
    const piece = atPose(block, { ...origin, x: 28, y: -11, ry: 90, rz: 37, scale: 92 });
    expect(autoOrient(piece, bed)).toEqual(piece.pose);
  });
  it("fits the available bed direction without changing scale", () => {
    const piece = atPose(block, { ...origin, x: 95 });
    const ready = orient(piece, { width: 20, depth: 30, height: 10 });
    expect(ready.width).toBeCloseTo(20);
    expect(ready.depth).toBeCloseTo(30);
    expect(ready.pose.x).toBeCloseTo(0);
    expect(ready.pose.scale).toBe(100);
  });
  it("keeps the nearest allowed position outside the exclusion", () => {
    const piece = atPose(block, { ...origin, x: -35, ry: 90 });
    const limits = {
      width: 100,
      depth: 60,
      height: 15,
      margin: 2,
      exclusions: [{ left: -50, right: -25, front: -30, back: 30 }],
    };
    const ready = orient(piece, limits);
    expect(ready.pose.x).toBeCloseTo(-8);
    expect(ready.pose.y).toBe(0);
    expect(ready.pose.ry).toBe(90);
  });
  it.each([
    { label: "build bounds", limits: { width: 9, depth: 9, height: 9 } },
    { label: "brim", limits: { width: 30, depth: 20, height: 10, margin: 1 } },
    { label: "first layer", limits: { ...bed, minHeight: 70 } },
    {
      label: "exclusion",
      limits: { ...bed, exclusions: [{ left: -125, right: 125, front: -125, back: 125 }] },
    },
  ])("refuses impossible placement ($label)", ({ limits }) => {
    const piece = atPose(block, pose);
    expect(autoOrient(piece, limits)).toBeNull();
    expect(piece.pose).toEqual(pose);
  });
  it("keeps repeated equal-area facets orientation neutral", () => {
    const cube = boxSoup([0, 0, 0], [10, 10, 10]);
    const positions = joinSoups(...Array.from({ length: 2048 }, () => cube));
    const piece = atPose({ ...block, positions }, origin);
    expect(autoOrient(piece, bed)).toEqual(origin);
  });
  it("respects a small protrusion in the full mesh", () => {
    const copies = Array.from({ length: 950 }, () => block.positions);
    const tip = boxSoup([180, 90, 50], [181, 91, 51]);
    const positions = joinSoups(...copies.slice(0, 405), tip, ...copies.slice(405));
    const piece = atPose({ ...block, positions }, origin);
    expect(autoOrient(piece, { width: 60, depth: 60, height: 60 })).toBeNull();
  });
});
