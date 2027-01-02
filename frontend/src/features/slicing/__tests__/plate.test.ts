/** Plate changes keep every object in view without resetting the chosen inspection angle. */
// @vitest-environment node
import { Group, Mesh, OrthographicCamera, Scene, Vector3 } from "three";
import { TransformControls } from "three/addons/controls/TransformControls.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { describe, expect, it } from "vitest";
import { boxSoup } from "@/test-support/meshes";
import { atPose, origin, type Piece } from "../placement";
import { frameView, plateFraming, sizePlateTool } from "../plate";
import { positionBox } from "../modifier-boxes";

const source = { name: "Panel.stl", positions: boxSoup([-6, -5, 0], [6, 5, 8]), file: null };
const part = (x: number, y: number, scale = 100) =>
  atPose(source, { ...origin, x, y, scale, rz: 30 });

function stage() {
  const camera = new OrthographicCamera(-200, 200, 100, -100, 1, 2000);
  camera.up.set(0, 0, 1);
  camera.position.set(-80, -400, 300);
  camera.zoom = 7;
  camera.updateProjectionMatrix();
  const controls = new OrbitControls(camera);
  controls.target.set(-80, 0, 4);
  controls.update();
  const enter = plateFraming(camera, controls);
  enter(1, [part(-80, 0)]);
  return { camera, controls, enter };
}

function corners(piece: Piece) {
  const result: Vector3[] = [];
  for (const x of [-piece.width / 2, piece.width / 2])
    for (const y of [-piece.depth / 2, piece.depth / 2])
      for (const z of [0, piece.height])
        result.push(new Vector3(x + piece.pose.x, y + piece.pose.y, z));
  return result;
}

function cubeWithModifier(raised: boolean) {
  const block = { ...source, positions: boxSoup([-10, -10, 0], [10, 10, 20]) };
  const value = { kind: "modifier", width: 4, depth: 4, height: 4, x: 0, y: 0, z: 18 } as const;
  const piece = atPose(block, { ...origin, x: -80, modifiers: raised ? [value] : [] });
  const group = new Group();
  group.position.set(piece.pose.x, piece.pose.y, piece.height / 2);
  const modifier = raised ? { group: new Group(), piece, box: { index: 0, value } } : null;
  if (modifier) {
    group.add(modifier.group);
    positionBox(modifier);
  }
  return { piece, group, radius: Math.sqrt(300), modifier };
}

describe("Build plate tools", () => {
  it.each([
    { mode: "rotate", target: "a model" },
    { mode: "translate", target: "a model" },
    { mode: "scale", target: "a model" },
    { mode: "translate", target: "a raised modifier" },
    { mode: "scale", target: "a raised modifier" },
  ] as const)("keeps the complete $mode control in view for $target", ({ mode, target }) => {
    const { camera, controls } = stage();
    const tool = new TransformControls(camera);
    const helper = tool.getHelper();
    const active = cubeWithModifier(target === "a raised modifier");
    const selection = active.modifier?.group ?? active.group;
    const scene = new Scene();
    scene.add(active.group, helper);
    tool.attach(selection);
    tool.setMode(mode);
    try {
      for (const [elevation, fit] of [
        [0, false],
        [300, false],
        [0, true],
        [300, true],
      ] as const) {
        controls.target.copy(active.group.position);
        camera.position.set(0, -400, elevation).add(controls.target);
        controls.update();
        if (fit) frameView(camera, controls, "fit", active);
        camera.updateMatrixWorld();
        const focus = fit ? selection : active.group;
        expect(controls.target.distanceTo(focus.getWorldPosition(new Vector3()))).toBeLessThan(
          1e-6,
        );
        for (const corner of corners(active.piece)) {
          const { x, y } = corner.project(camera);
          expect(Math.max(Math.abs(x), Math.abs(y))).toBeLessThan(fit ? 0.9 : 1);
        }
        sizePlateTool(tool, camera, active.radius);
        scene.updateMatrixWorld(true);
        let extent = 0;
        const point = new Vector3();
        helper.traverseVisible((part) => {
          if (!(part instanceof Mesh) || !part.material.visible) return;
          const vertices = part.geometry.getAttribute("position");
          for (let i = 0; i < vertices.count; i++) {
            point.fromBufferAttribute(vertices, i).applyMatrix4(part.matrixWorld).project(camera);
            extent = Math.max(extent, Math.abs(point.x), Math.abs(point.y));
          }
        });
        expect(extent).toBeGreaterThan(0.55);
        expect(extent).toBeLessThan(0.9);
      }
    } finally {
      tool.detach();
      helper.dispose();
    }
  });
});

describe("Switching build plates", () => {
  it("keeps the incoming part under a fitted camera", () => {
    const { camera, controls, enter } = stage();
    const orientation = camera.quaternion.clone();
    enter(3, [part(80, 35)]);
    camera.updateMatrixWorld();
    const center = new Vector3(80, 35, 4);
    expect(controls.target.distanceTo(center)).toBeLessThan(1e-6);
    center.project(camera);
    expect(center.x).toBeCloseTo(0);
    expect(center.y).toBeCloseTo(0);
    expect(camera.quaternion.angleTo(orientation)).toBeCloseTo(0);
    expect(camera.zoom).toBe(7);
  });
  it("fits every object when the new layout is wider than the view", () => {
    const { camera, enter } = stage();
    const items = [part(80, -60, 400), part(-100, 90)];
    const points = items.flatMap(corners);
    enter(5, items);
    camera.updateMatrixWorld();
    for (const point of points) {
      const { x, y } = point.project(camera);
      expect(Math.max(Math.abs(x), Math.abs(y))).toBeLessThan(0.9);
    }
    expect(items.map(({ pose }) => pose.x)).toEqual([80, -100]);
    expect(camera.zoom).toBeLessThan(7);
  });
  it("keeps the camera still while editing the same plate", () => {
    const { camera, controls, enter } = stage();
    const position = camera.position.clone();
    const target = controls.target.clone();
    enter(1, [part(100, 50)]);
    expect(camera.position).toEqual(position);
    enter(7, [part(-77, 0)]);
    expect(camera.position).toEqual(position);
    expect(controls.target).toEqual(target);
    expect(camera.zoom).toBe(7);
  });
});
