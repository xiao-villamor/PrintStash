/** Pointer movement stays on the build surface at any zoom and orientation. */
// @vitest-environment node
import { describe, expect, it } from "vitest";
import { OrthographicCamera, Vector3 } from "three";
import { dragPosition } from "../plate-gestures";
import { printSurface } from "../build-plate";
import { origin } from "../placement";

function cameraAt(position: Vector3) {
  const camera = new OrthographicCamera(-200, 200, 100, -100, 1, 2000);
  camera.up.set(0, 0, 1);
  camera.position.copy(position);
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld();
  return camera;
}

describe("dragPosition", () => {
  it("translates by screen displacement while keeping the grab offset", () => {
    const camera = cameraAt(new Vector3(0, -400, 300));
    const pose = { ...origin, x: -40, y: 29, rz: 30, scale: 150 };
    expect(dragPosition(camera, 400, pose, 20, -12, false)).toEqual({ ...pose, x: -30, y: 39 });
  });
  it("snaps to a whole millimetre at double zoom with Shift", () => {
    const camera = cameraAt(new Vector3(0, -400, 300));
    camera.zoom = 2;
    expect(dragPosition(camera, 400, origin, 7, 7, false)).toEqual({
      ...origin,
      x: 1.75,
      y: -2.92,
    });
    expect(dragPosition(camera, 400, origin, 7, 7, true)).toEqual({ ...origin, x: 2, y: -3 });
  });
  it("allows horizontal dragging in a front view without projecting to infinity", () => {
    const camera = cameraAt(new Vector3(0, -400, 0));
    expect(dragPosition(camera, 400, origin, 27, -500, false)).toEqual({ ...origin, x: 13.5 });
  });
  it("follows a quarter turn of the camera", () => {
    const camera = cameraAt(new Vector3(400, 0, 300));
    expect(dragPosition(camera, 400, origin, 20, -12, false)).toEqual({ ...origin, x: -10, y: 10 });
  });
});

describe("printSurface", () => {
  it("draws the complete printable rectangle inside the frame", () => {
    const surface = printSurface({ width: 220, depth: 190, height: 250 });
    surface.computeBoundingBox();
    expect(surface.boundingBox!.min.toArray()).toEqual([-116, -111, 0]);
    expect(surface.boundingBox!.max.toArray()).toEqual([116, 101, 0]);
    const texture = Array.from(surface.attributes.uv.array);
    expect(Math.min(...texture)).toBeCloseTo(0);
    expect(Math.max(...texture)).toBeCloseTo(1);
    surface.dispose();
  });
});
