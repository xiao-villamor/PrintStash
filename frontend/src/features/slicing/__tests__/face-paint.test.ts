/** Painting uses original STL facet indices even when instances share geometry or move. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { BufferAttribute, BufferGeometry, Matrix4, Ray, Vector3 } from "three";
import { boxSoup, joinSoups } from "@/test-support/meshes";
import { atPose, origin } from "../placement";
import { paintLayer } from "../face-paint";
import { paintSurface } from "../paint-surface";

const positions = boxSoup([0, 0, 0], [10, 10, 10]);
const plain = atPose({ name: "Box", positions, file: null }, origin);
const tones = {
  base: "#000000",
  slots: ["#000000", "#FF0000", "#0000FF"],
  enforce: "#00FF00",
  block: "#FFFFFF",
};
function surface(data: Float32Array) {
  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new BufferAttribute(data, 3));
  return paintSurface(geometry);
}

describe("Facet colors", () => {
  it("keeps color ranges in original triangle order", () => {
    const piece = { ...plain, pose: { ...origin, colors: [{ first: 1, last: 7, filament: 3 }] } };
    const layer = paintLayer(piece, tones, "colors");
    const stroke = layer.begin(2);
    stroke.apply([8, 1, 6, 9, 7], false);
    expect(stroke.finish()).toEqual({
      kind: "object",
      changes: {
        colors: [
          { first: 1, last: 1, filament: 2 },
          { first: 2, last: 5, filament: 3 },
          { first: 6, last: 9, filament: 2 },
        ],
      },
    });
  });
  it("splits a support range when erasing", () => {
    const layer = paintLayer(
      { ...plain, pose: { ...origin, supports: [{ first: 0, last: 10, mode: "block" }] } },
      tones,
      "supports",
    );
    const stroke = layer.begin(1);
    stroke.apply([3, 5, 4], true);
    expect(stroke.finish()).toEqual({
      kind: "object",
      changes: {
        supports: [
          { first: 0, last: 2, mode: "block" },
          { first: 6, last: 10, mode: "block" },
        ],
      },
    });
  });
  it("rejects an oversized stroke atomically", () => {
    const positions = new Float32Array(9 * 8194);
    const layer = paintLayer({ ...plain, source: { ...plain.source, positions } }, tones, "colors");
    const previous = layer.attribute.array.slice();
    const stroke = layer.begin(2);
    stroke.apply(
      Array.from({ length: 4097 }, (_, i) => i * 2),
      false,
    );
    expect(stroke.finish()).toEqual({ kind: "paintLimit" });
    expect(layer.attribute.array).toEqual(previous);
  });
  it("colors each copy independently", () => {
    const other = paintLayer({ ...plain, pose: { ...origin, filament: 3 } }, tones, "colors");
    const layer = paintLayer(plain, tones, "colors");
    const stroke = layer.begin(2);
    stroke.apply([1], false);
    expect(Array.from(layer.attribute.array.slice(9, 18))).toEqual([
      255, 0, 0, 255, 0, 0, 255, 0, 0,
    ]);
    expect(Array.from(other.attribute.array.slice(9, 18))).toEqual([
      0, 0, 255, 0, 0, 255, 0, 0, 255,
    ]);
    stroke.cancel();
    expect(layer.attribute.array.some(Boolean)).toBe(false);
  });
});

describe("Surface targeting", () => {
  it("picks the nearest visible triangle after a transformed placement", () => {
    const transform = new Matrix4()
      .makeRotationY(Math.PI / 2)
      .scale(new Vector3(2, 2, 2))
      .setPosition(5, 20, 16);
    const ray = new Ray(new Vector3(100, 24, 0), new Vector3(-1, 0, 0));
    const hit = surface(positions).hit(ray, transform);
    expect(hit?.distance).toBeCloseTo(75);
    expect([...hit!.faces(0)!]).toEqual([8]);
    expect(hit!.faces(4)).toEqual(new Set([8]));
    expect(hit!.faces(20)).toEqual(new Set([8, 9]));
    expect(positions).toEqual(boxSoup([0, 0, 0], [10, 10, 10]));
  });
  it("avoids painting through a thin wall", () => {
    const walls = joinSoups(positions, boxSoup([0, 0, 10.05], [10, 10, 10.2]));
    const hit = surface(walls).hit(
      new Ray(new Vector3(5, 5, 24), new Vector3(0, 0, -1)),
      new Matrix4(),
    );
    expect(hit!.faces(4)).toEqual(new Set([20, 21]));
  });
});
