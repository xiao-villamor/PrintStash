/** Surface and modifier drags use the same capture, cancellation and commit path as object moves. */
import * as T from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { TransformControls } from "three/addons/controls/TransformControls.js";
import { afterEach, describe, expect, it } from "vitest";
import { boxSoup } from "@/test-support/meshes";
import type { Pose, SliceModifier } from "@/types/slicing";
import { atPose, origin } from "../../placement";
import { paintLayer } from "../../face-paint";
import { plateBrush, brushCursor } from "../../paint-stroke";
import { modifierBoxes } from "../../modifier-boxes";
import { plateGestures, isPlateDragging } from "../../plate-gestures";
import type { EditPlate } from "../../plate-state";

const cleanups: (() => void)[] = [];
afterEach(() => {
  for (const clean of cleanups.splice(0)) clean();
});
const box: SliceModifier = { kind: "negative", x: 2, y: 0, z: 6, width: 8, depth: 10, height: 6 };
function setup(mode: "paint" | "direct" | "scale") {
  const canvas = document.createElement("canvas");
  document.body.append(canvas);
  Object.defineProperties(canvas, { clientWidth: { value: 800 }, clientHeight: { value: 400 } });
  canvas.getBoundingClientRect = () => new DOMRect(0, 0, 800, 400);
  const captured = new Set<number>();
  canvas.setPointerCapture = (id) => {
    captured.add(id);
  };
  canvas.hasPointerCapture = (id) => captured.has(id);
  canvas.releasePointerCapture = (id) => {
    captured.delete(id);
  };
  const source = { name: "Panel", positions: boxSoup([-10, -10, 0], [10, 10, 20]), file: null };
  const pose = mode === "paint" ? origin : { ...origin, x: 8, y: 4, modifiers: [box] };
  const piece = atPose(source, pose);
  const scene = new T.Scene();
  const camera = new T.OrthographicCamera(-200, 200, 100, -100, 1, 2000);
  camera.position.set(0, 0, 400);
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld();
  const transform = new TransformControls(camera, canvas);
  const controls = new OrbitControls(camera);
  const group = new T.Group();
  group.position.set(pose.x, pose.y, 10);
  const geometry = new T.BufferGeometry();
  geometry.setAttribute("position", new T.BufferAttribute(source.positions, 3));
  const mesh = new T.Mesh(geometry, new T.MeshBasicMaterial());
  mesh.position.copy(piece.center).negate();
  group.add(mesh);
  const boxes = modifierBoxes({
    negative: "#EE2255",
    modifier: "#55AABB",
    support_enforcer: "#3377AA",
    support_blocker: "#00FF00",
  });
  const selected = boxes.attach(group, piece, 0);
  const target = selected ?? { piece, group };
  const layer = paintLayer(
    piece,
    { base: "#000000", slots: [], enforce: "#00FF00", block: "#BB0022" },
    "supports",
  );
  const brush = plateBrush(canvas, camera);
  scene.add(group, transform.getHelper());
  transform.enabled = mode === "scale";
  if (transform.enabled) {
    transform.setSize(0.82);
    transform.setMode("scale");
    transform.attach(target.group);
  }
  scene.updateMatrixWorld(true);
  const edits: EditPlate[] = [];
  const reports: (Pose | null)[] = [];
  const gestures = plateGestures({
    canvas,
    camera,
    controls,
    transform,
    enabled: () => true,
    active: () => target,
    face: () => false,
    pick: () => ({ ...target, index: 0, normal: new T.Vector3(0, 0, 1) }),
    paint: (event) =>
      mode === "paint"
        ? brush.start(event, [{ source, mesh, layer }], { layer: "supports", ink: 1, diameter: 0 })
        : undefined,
    render: () => {},
    edit: (item) => edits.push(item),
    report: (pose) => reports.push(pose),
  });
  cleanups.push(() => {
    gestures.dispose();
    transform.dispose();
    boxes.dispose();
    geometry.dispose();
    mesh.material.dispose();
    canvas.remove();
  });
  function pointer(type: string, x: number, y: number) {
    canvas.dispatchEvent(
      new PointerEvent(type, {
        bubbles: true,
        pointerType: "mouse",
        isPrimary: true,
        pointerId: 1,
        button: type === "pointermove" ? -1 : 0,
        buttons: type === "pointerup" ? 0 : 1,
        clientX: 400 + x,
        clientY: 200 - y,
      }),
    );
  }
  return { captured, pointer, edits, reports, group, target, layer, gestures, transform };
}
function escape() {
  window.dispatchEvent(
    new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }),
  );
}

describe("Editing the selected part", () => {
  it("scales the brush cursor with the orthographic view", () => {
    const canvas = document.createElement("canvas");
    Object.defineProperty(canvas, "clientHeight", { value: 400 });
    const host = document.createElement("div");
    host.append(canvas);
    const camera = new T.OrthographicCamera(-200, 200, 100, -100, 1, 2000);
    const cursor = brushCursor(canvas, camera);
    cursor.set(4);
    canvas.dispatchEvent(new PointerEvent("pointermove", { clientX: 80, clientY: 120 }));
    const ring = host.querySelector("div");
    expect(ring?.style.width).toBe("8px");
    camera.zoom = 3;
    cursor.refresh();
    expect(ring?.style.width).toBe("24px");
    canvas.dispatchEvent(new PointerEvent("pointerleave"));
    expect(ring?.hidden).toBe(true);
    cursor.dispose();
    canvas.dispatchEvent(new PointerEvent("pointermove"));
    expect(canvas.parentElement?.childElementCount).toBe(1);
  });
  it("reverses an interrupted stroke", () => {
    const { pointer, layer, captured, edits, gestures } = setup("paint");
    for (const interrupt of [escape, () => window.dispatchEvent(new Event("blur"))]) {
      pointer("pointerdown", 9, -9);
      pointer("pointermove", -8, 11);
      gestures.flush();
      expect(layer.attribute.array.some(Boolean)).toBe(true);
      interrupt();
      expect(isPlateDragging()).toBe(false);
      expect(captured.size).toBe(0);
      expect(layer.attribute.array.some(Boolean)).toBe(false);
      expect(edits).toEqual([]);
    }
  });
  it("commits a drag as a single paint edit", () => {
    const { pointer, edits } = setup("paint");
    pointer("pointerdown", 9, -9);
    pointer("pointermove", -9, 9);
    pointer("pointerup", -9, 9);
    expect(edits).toEqual([
      { kind: "object", changes: { supports: [{ first: 8, last: 9, mode: "enforce" }] } },
    ]);
  });
  it("moves a modifier in object-relative millimetres", () => {
    const { pointer, group, edits } = setup("direct");
    pointer("pointerdown", 20, 8);
    pointer("pointermove", 26, 12);
    pointer("pointerup", 26, 12);
    expect(edits).toEqual([{ kind: "object", changes: { modifiers: [{ ...box, x: 5, y: 2 }] } }]);
    expect(group.position.toArray()).toEqual([8, 4, 10]);
  });
  it("restores modifier geometry on cancellation", () => {
    const { pointer, transform, gestures, target, reports, edits } = setup("scale");
    pointer("pointerdown", 54, 12);
    pointer("pointermove", 75, 12);
    gestures.flush();
    expect(transform.dragging).toBe(true);
    expect(reports.at(-1)?.modifiers?.[0].width).toBeGreaterThan(box.width);
    escape();
    expect(target.group.scale.toArray()).toEqual([8, 10, 6]);
    expect(target.group.position.toArray()).toEqual([2, 0, -4]);
    expect(reports.at(-1)).toBeNull();
    expect(edits).toEqual([]);
  });
});
