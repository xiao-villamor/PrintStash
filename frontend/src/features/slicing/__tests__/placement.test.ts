/** A plate uses millimetres from the bed centre and a two millimetre clearance. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { sliceProfile, sliceDefaults } from "@/test-support/slicing";
import { boxSoup } from "@/test-support/meshes";
import { arrange, atPose, inspectPlate, origin, printableBed, type MeshSource } from "../placement";

const source: MeshSource = {
  name: "Block.stl",
  positions: boxSoup([1, 2, 3], [11, 22, 33]),
  file: null,
};
const item = atPose(source, origin);
const bed = { width: 10, depth: 20, height: 30 };

describe("atPose", () => {
  it("places the transformed object at the requested offset", () => {
    const result = atPose(source, { ...origin, x: -10, y: 5, rx: 90, rz: 90, scale: 200 });
    expect(result.width).toBeCloseTo(60);
    expect(result.depth).toBeCloseTo(20);
    expect(result.height).toBeCloseTo(40);
    expect(result.center.x).toBeCloseTo(36);
    expect(result.center.y).toBeCloseTo(12);
    expect(result.center.z).toBeCloseTo(24);
    expect(result.pose).toMatchObject({ x: -10, y: 5 });
  });
  it.each([
    { label: "truncated", positions: new Float32Array(2) },
    { label: "empty", positions: new Float32Array() },
    { label: "degenerate", positions: new Float32Array(9) },
    { label: "not finite", positions: Float32Array.of(0, 0, 0, 0, 2, 0, 1, 1, Infinity) },
  ])("rejects invalid meshes ($label)", ({ positions }) => {
    expect(() => atPose({ ...source, positions }, origin)).toThrow(RangeError);
  });
});

describe("inspectPlate", () => {
  it("accepts the build limits exactly", () => {
    expect(inspectPlate([item], bed)).toBeNull();
  });
  it.each([
    { label: "x", change: { width: 9 } },
    { label: "y", change: { depth: 19 } },
    { label: "z", change: { height: 29 } },
  ])("blocks exceeding each build dimension ($label)", ({ change }) => {
    expect(inspectPlate([item], { ...bed, ...change })).toEqual({ kind: "outside", index: 0 });
  });
  it.each([
    { label: "below", x: 11.99, expected: { kind: "overlap", left: 0, right: 1 } },
    { label: "equal", x: 12, expected: null },
  ])("enforces the two millimetre margin ($label)", ({ x, expected }) => {
    const second = atPose(source, { ...origin, x });
    expect(inspectPlate([item, second], { ...bed, width: 100 })).toEqual(expected);
  });
});
describe("printableBed", () => {
  const bed = { width: 100, depth: 100, height: 100 };
  const profile = { ...sliceProfile, bed, skirt_distance_mm: 2, nozzle_mm: 0.4 };
  const settings = {
    ...sliceDefaults,
    brim_type: "outer_only" as const,
    brim_width: 5,
    skirt_loops: 2,
  };
  const limits = printableBed(profile, settings);

  it("reserves the brim plus all skirt loops before the build edge", () => {
    const fit = { ...item, pose: { ...origin, x: 36.8 } };
    expect(inspectPlate([fit], limits)).toBeNull();
    expect(inspectPlate([{ ...item, pose: { ...origin, x: 36.81 } }], limits)).toEqual({
      kind: "outside",
      index: 0,
    });
  });
  it("checks each object's brim but shares the skirt", () => {
    expect(inspectPlate([item, { ...item, pose: { ...origin, x: 20 } }], limits)).toBeNull();
    expect(inspectPlate([item, { ...item, pose: { ...origin, x: 19.9 } }], limits)).toEqual({
      kind: "overlap",
      left: 0,
      right: 1,
    });
  });
  it("honours a machine's excluded area even on a translated print bed", () => {
    const notch = { left: -50, front: -50, right: -30, back: -30 };
    const special = printableBed(
      { ...profile, bed: { ...bed, origin_x: -10, exclusions: [notch] } },
      settings,
    );
    const blocked = { ...item, pose: { ...origin, x: -24, y: -20 } };
    expect(inspectPlate([blocked], special)).toEqual({ kind: "exclusion", index: 0 });
    expect(inspectPlate([item], special)).toBeNull();
  });
  it("uses the requested first layer when checking a thin part", () => {
    const thin = printableBed(profile, {
      ...settings,
      expert: { initial_layer_print_height: 0.12 },
    });
    expect(inspectPlate([{ ...item, height: 0.08 }], thin)).toBeNull();
  });
  it("flags an object thinner than half the increased first layer", () => {
    const thick = printableBed(profile, {
      ...settings,
      expert: { initial_layer_print_height: 0.28 },
    });
    expect(inspectPlate([{ ...item, height: 0.12 }], thick)).toEqual({ kind: "thin", index: 0 });
  });
  it("identifies objects under half of the first layer height", () => {
    expect(inspectPlate([{ ...item, height: 0.01 }], limits)).toEqual({ kind: "thin", index: 0 });
  });
  it("leaves space between every pair of arranged brims", () => {
    const expanded = printableBed(profile, { ...settings, brim_width: 8 });
    const placed = arrange([item, item], expanded);
    expect(placed).toHaveLength(2);
    expect(inspectPlate(placed!, expanded)).toBeNull();
  });
});

describe("arrange", () => {
  it.each([
    { label: "portrait", width: 10, depth: 80, x: [0, 0, 0], y: [-30, 0, 30] },
    { label: "landscape", width: 50, depth: 20, x: [-20, 0, 20], y: [0, 0, 0] },
  ])("arranges copies with 10 mm clearance ($label)", ({ width, depth, x, y }) => {
    const result = arrange([item, item, item], { ...bed, width, depth });
    expect(result?.map((piece) => piece.pose.x)).toEqual(x);
    expect(result?.map((piece) => piece.pose.y)).toEqual(y);
  });
  it("preserves the plate when arrangement fails", () => {
    const before = [item, item];
    expect(arrange(before, bed)).toBeNull();
    expect(before.map((piece) => piece.pose.x)).toEqual([0, 0]);
  });
});
