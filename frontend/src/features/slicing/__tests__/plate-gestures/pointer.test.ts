/** A captured pointer owns one reversible plate gesture across direct picks and Three handles. */
import { renderHook } from "@testing-library/react";
import { Group, OrthographicCamera, Scene, Vector3 } from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { TransformControls } from "three/addons/controls/TransformControls.js";
import { afterEach, describe, expect, it } from "vitest";
import { boxSoup } from "@/test-support/meshes";
import type { Pose } from "@/types/slicing";
import { atPose, origin } from "../../placement";
import { useShortcuts, useWorkspaceShortcuts } from "../../use-shortcuts";
import type { Tool } from "../../plate";
import { isPlateDragging, plateGestures } from "../../plate-gestures";
import type { EditPlate } from "../../plate-state";

const cleanups: (() => void)[] = [];
afterEach(() => {
  for (const cleanup of cleanups.splice(0)) cleanup();
});

function setup(mode: Tool | null, pose = origin) {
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
  const scene = new Scene();
  const camera = new OrthographicCamera(-200, 200, 100, -100, 1, 2000);
  camera.up.set(0, 0, 1);
  camera.position.set(0, -0.01, 400);
  const transform = new TransformControls(camera, canvas);
  const controls = new OrbitControls(camera);
  camera.updateMatrixWorld();
  const group = new Group();
  const piece = atPose(
    { name: "box.stl", positions: boxSoup([-10, -10, -10], [10, 10, 10]), file: null },
    pose,
  );
  group.position.set(pose.x, pose.y, piece.height / 2);
  scene.add(group, transform.getHelper());
  transform.enabled = !!mode && mode !== "face";
  if (mode && mode !== "face") {
    transform.setSize(0.82);
    transform.setMode(mode);
    transform.showZ = mode !== "translate";
    transform.showXY = mode !== "rotate";
    transform.showXZ = transform.showYZ = mode === "scale";
    transform.attach(group);
  }
  scene.updateMatrixWorld(true);
  const edits: EditPlate[] = [];
  const reports: (Pose | null)[] = [];
  const contexts: [number, number][] = [];
  let enabled = true;
  const gestures = plateGestures({
    canvas,
    camera,
    controls,
    transform,
    enabled: () => enabled,
    context: (event) => contexts.push([event.clientX, event.clientY]),
    active: () => ({ piece, group }),
    face: () => mode === "face",
    pick: () => ({ piece, group, index: 2, normal: new Vector3(1, 0, 0) }),
    render: () => {},
    edit: (action) => edits.push(action),
    report: (value) => reports.push(value),
  });
  cleanups.push(() => {
    gestures.dispose();
    transform.dispose();
    canvas.remove();
  });
  function pointer(type: string, x: number, y: number, extra: PointerEventInit = {}) {
    const event = new PointerEvent(type, {
      bubbles: true,
      cancelable: true,
      pointerId: 1,
      pointerType: "mouse",
      isPrimary: true,
      button: type === "pointermove" ? -1 : 0,
      buttons: type === "pointerup" ? 0 : 1,
      clientX: 400 + x,
      clientY: 200 - y,
      ...extra,
    });
    if (type === "lostpointercapture") captured.delete(event.pointerId);
    canvas.dispatchEvent(event);
  }
  return {
    edits,
    reports,
    group,
    piece,
    transform,
    controls,
    camera,
    gestures,
    pointer,
    contexts,
    disable: () => {
      enabled = false;
    },
    captured,
    canvas,
  };
}

function key(name: string, modifiers: KeyboardEventInit = {}) {
  const event = new KeyboardEvent("keydown", {
    key: name,
    bubbles: true,
    cancelable: true,
    ...modifiers,
  });
  window.dispatchEvent(event);
  return event;
}

describe("Gizmo preview", () => {
  it("reports only the latest gizmo pose for each drawn frame", () => {
    const { pointer, gestures, edits, reports, group } = setup("translate");
    pointer("pointerdown", 34, 4);
    pointer("pointermove", 48, 4);
    pointer("pointermove", 56.8, 4);
    gestures.flush();
    gestures.flush();
    const pose = { ...origin, x: 11.4 };
    expect(reports).toEqual([pose]);
    expect(group.position.x).toBeCloseTo(pose.x);
    expect(edits).toEqual([]);
    pointer("pointerup", 56.8, 4);
    expect(edits).toEqual([{ kind: "pose", pose }]);
    expect(reports).toEqual([pose, null]);
  });
  it("snaps the translation handle only while Shift is down", () => {
    const { pointer, gestures, reports, transform } = setup("translate");
    pointer("pointerdown", 34, 4);
    pointer("pointermove", 56.8, 4, { shiftKey: true });
    gestures.flush();
    expect(reports.at(-1)?.x).toBe(11);
    pointer("pointermove", 56.8, 4);
    gestures.flush();
    expect(reports.at(-1)?.x).toBe(11.4);
    pointer("pointerup", 56.8, 4);
    expect(transform.translationSnap).toBeNull();
  });
  it("updates the snap without a fresh pointer move", () => {
    const { pointer, gestures, reports } = setup("translate");
    pointer("pointerdown", 34, 4);
    pointer("pointermove", 56.8, 4);
    gestures.flush();
    key("Shift", { shiftKey: true });
    gestures.flush();
    expect(reports.at(-1)?.x).toBe(11);
    window.dispatchEvent(new KeyboardEvent("keyup", { key: "Shift" }));
    gestures.flush();
    expect(reports.at(-1)?.x).toBe(11.4);
  });
  it("snaps the rotation ring in fifteen degree increments", () => {
    const { pointer, gestures, reports, edits, group, transform } = setup("rotate");
    pointer("pointerdown", 28, 36);
    pointer("pointermove", 40, 20, { shiftKey: true });
    gestures.flush();
    const pose = reports.at(-1);
    expect(Math.abs(pose?.rz ?? 0)).toBe(15);
    expect(group.rotation.z).not.toBe(0);
    pointer("pointerup", 40, 20);
    expect(edits).toEqual([{ kind: "pose", pose }]);
    expect(transform.rotationSnap).toBeNull();
    expect(group.quaternion.toArray()).toEqual([0, 0, 0, 1]);
  });
  it("snaps scale by five percent of the starting size", () => {
    const { pointer, gestures, reports, edits, group, piece, transform } = setup("scale", {
      ...origin,
      scale: 120,
    });
    pointer("pointerdown", 34, 4);
    pointer("pointermove", 45, 4, { shiftKey: true });
    gestures.flush();
    const pose = { ...origin, scale: 156 };
    expect(reports.at(-1)).toEqual(pose);
    expect(group.scale.toArray()).toEqual([1.3, 1.3, 1.3]);
    expect(group.position.z).toBeCloseTo((piece.height * 1.3) / 2);
    pointer("pointerup", 45, 4);
    expect(edits).toEqual([{ kind: "pose", pose }]);
    expect(transform.scaleSnap).toBeNull();
  });
  it("keeps the model upright when a scale handle crosses the origin", () => {
    const { pointer, gestures, reports, group, piece } = setup("scale");
    pointer("pointerdown", 34, 4);
    pointer("pointermove", -92, 4, { shiftKey: true });
    gestures.flush();
    expect(reports.at(-1)?.scale).toBeGreaterThan(0);
    expect(group.scale.x).toBeGreaterThan(0);
    expect(group.position.z).toBeCloseTo((piece.height * group.scale.x) / 2);
  });
  it("does not commit a handle press without movement", () => {
    const { pointer, edits } = setup("rotate", { ...origin, rz: 270 });
    pointer("pointerdown", 28, 36);
    pointer("pointerup", 28, 36);
    expect(edits).toEqual([]);
  });
});

const right = { button: 2, buttons: 2 };
const release = { button: 2, buttons: 0 };

describe("Object context gesture", () => {
  it("opens the part menu only when a secondary click finishes", () => {
    const { pointer, contexts, controls, edits } = setup("translate");
    pointer("pointerdown", 7, 11, right);
    pointer("pointermove", 9, 11, { buttons: 2 });
    expect(contexts).toEqual([]);
    pointer("pointerup", 9, 11, release);
    expect(contexts).toEqual([[407, 189]]);
    expect(controls.enabled).toBe(true);
    expect(edits).toEqual([]);
  });
  it("keeps a returning pan out of the part menu", () => {
    const { pointer, contexts, camera } = setup(null);
    const start = camera.position.clone();
    pointer("pointerdown", 0, 0, right);
    pointer("pointermove", 4, 0, { buttons: 2 });
    expect(camera.position.distanceTo(start)).toBeGreaterThan(0);
    pointer("pointermove", 0, 0, { buttons: 2 });
    pointer("pointerup", 0, 0, release);
    expect(contexts).toEqual([]);
  });
  it("discards an interrupted secondary click", () => {
    for (const reason of [
      "blur",
      "Escape",
      "pointercancel",
      "lostpointercapture",
      "dispose",
      "disable",
    ]) {
      const { pointer, contexts, gestures, disable, edits } = setup("face");
      pointer("pointerdown", 0, 0, right);
      if (reason === "blur") window.dispatchEvent(new Event("blur"));
      else if (reason === "Escape") key("Escape");
      else if (reason === "dispose") gestures.dispose();
      else if (reason === "disable") disable();
      else pointer(reason, 0, 0, release);
      pointer("pointerup", 0, 0, release);
      expect(contexts).toEqual([]);
      expect(edits).toEqual([]);
    }
  });
  it("ignores non-context clicks over the camera", () => {
    const { pointer, contexts, edits } = setup(null);
    pointer("pointerdown", 0, 0, { button: 1, buttons: 4 });
    pointer("pointerup", 0, 0, { button: 1, buttons: 0 });
    pointer("pointerdown", 0, 0, { ...right, isPrimary: false });
    pointer("pointerup", 0, 0, { ...release, isPrimary: false });
    pointer("pointerdown", 0, 0, { ...right, buttons: 3 });
    pointer("pointerup", 0, 0, release);
    pointer("pointerdown", 0, 0, right);
    pointer("pointerup", 0, 4, release);
    expect(contexts).toEqual([]);
    expect(edits).toEqual([]);
  });
});

describe("Gesture ownership", () => {
  const reasons = ["Escape", "blur", "pointercancel", "lostpointercapture", "reset"];
  const modes = [null, "translate", "scale", "rotate"] as const;
  it.each(modes.flatMap((mode) => reasons.map((reason) => ({ mode, reason }))))(
    "cancels an active $mode drag on $reason",
    ({ mode, reason }) => {
      const { pointer, gestures, group, piece, edits, reports, captured, controls, transform } =
        setup(mode);
      if (mode === "rotate") {
        pointer("pointerdown", 28, 36);
        pointer("pointermove", 40, 20, { shiftKey: true });
      } else {
        pointer("pointerdown", 34, 4);
        pointer("pointermove", 62, 4, { shiftKey: true });
      }
      gestures.flush();
      expect(reports.at(-1)).toBeTruthy();
      expect(isPlateDragging()).toBe(true);
      if (reason === "Escape") key("Escape");
      else if (reason === "blur") window.dispatchEvent(new Event("blur"));
      else if (reason === "reset") gestures.cancel();
      else pointer(reason, 62, 4);
      pointer("pointerup", 62, 4);
      expect(edits).toEqual([]);
      expect(reports.at(-1)).toBeNull();
      expect(group.position.toArray()).toEqual([0, 0, piece.height / 2]);
      expect(group.quaternion.toArray()).toEqual([0, 0, 0, 1]);
      expect(group.scale.toArray()).toEqual([1, 1, 1]);
      expect(controls.enabled).toBe(true);
      expect(transform.dragging).toBe(false);
      expect(captured.size).toBe(0);
      expect(isPlateDragging()).toBe(false);
    },
  );
  it.each(modes)("protects a drag from destructive keyboard commands", (mode) => {
    const { pointer } = setup(mode);
    pointer("pointerdown", 34, 4);
    for (const event of [
      key("r", { ctrlKey: true }),
      key("r", { metaKey: true }),
      key("Delete"),
      key("z", { ctrlKey: true }),
      key("m"),
    ]) {
      expect(event.defaultPrevented).toBe(true);
    }
    pointer("pointerup", 34, 4);
    expect(key("r", { ctrlKey: true }).defaultPrevented).toBe(false);
  });
  it("preserves the clicked object's index on quick release", () => {
    const { pointer, gestures, edits } = setup("translate");
    pointer("pointerdown", -70, 0);
    pointer("pointermove", -53, 11, { shiftKey: true });
    pointer("pointerup", -53, 11);
    gestures.flush();
    expect(edits).toEqual([{ kind: "pose", pose: { ...origin, x: 9, y: 6 }, index: 2 }]);
  });
  it("ignores other pointers while an object owns capture", () => {
    const { pointer, gestures, reports, edits } = setup("translate");
    pointer("pointerdown", 34, 4);
    for (const kind of ["pointermove", "pointerup", "pointercancel", "lostpointercapture"])
      pointer(kind, -20, 2, { pointerId: 8, isPrimary: false });
    gestures.flush();
    expect(reports).toEqual([]);
    expect(isPlateDragging()).toBe(true);
    pointer("pointermove", 48, 4);
    pointer("pointerup", 48, 4);
    expect(edits).toEqual([{ kind: "pose", pose: { ...origin, x: 7 } }]);
  });
  it("retains click selection away from the gizmo", () => {
    const { pointer, edits } = setup("translate");
    pointer("pointerdown", -70, 0);
    pointer("pointermove", -68, 1);
    pointer("pointerup", -68, 1);
    expect(edits).toEqual([{ kind: "select", index: 2 }]);
  });
  it("orients only a clicked face", () => {
    const { pointer, edits } = setup("face");
    pointer("pointerdown", 0, 0);
    pointer("pointerup", 0, 0);
    pointer("pointerdown", 0, 0);
    pointer("pointermove", 20, 15);
    pointer("pointerup", 20, 15);
    expect(edits).toEqual([{ kind: "pose", pose: { ...origin, ry: 90 }, index: 2 }]);
  });
  it.each([1, 2])("leaves unclaimed buttons to the camera", (button) => {
    const { pointer, edits, camera } = setup("rotate");
    const start = camera.position.clone();
    pointer("pointerdown", 28, 36, { button, buttons: button === 2 ? 2 : 4 });
    pointer("pointermove", 40, 20, { buttons: button === 2 ? 2 : 4 });
    pointer("pointerup", 40, 20, { button });
    expect(isPlateDragging()).toBe(false);
    expect(camera.zoom !== 1 || camera.position.distanceTo(start) > 0).toBe(true);
    expect(edits).toEqual([]);
  });
  it("drops a stale pointer without leaving a keyboard lock", () => {
    const { pointer, canvas, controls, transform, edits } = setup("scale");
    canvas.setPointerCapture = () => {
      throw new DOMException("Inactive pointer", "NotFoundError");
    };
    pointer("pointerdown", 34, 4);
    expect(isPlateDragging()).toBe(false);
    expect(controls.enabled).toBe(true);
    expect(transform.dragging).toBe(false);
    expect(key("r", { ctrlKey: true }).defaultPrevented).toBe(false);
    expect(edits).toEqual([]);
  });
  it("releases ownership on disposal", () => {
    const { pointer, gestures, reports, edits, captured } = setup("scale");
    pointer("pointerdown", 34, 4);
    pointer("pointermove", 62, 4);
    gestures.dispose();
    gestures.flush();
    pointer("pointerdown", 34, 4);
    expect(captured.size).toBe(0);
    expect(isPlateDragging()).toBe(false);
    expect(reports.filter(Boolean)).toEqual([]);
    expect(edits).toEqual([]);
  });
});

describe("Workspace drag guard", () => {
  it("blocks an earlier workspace listener while the pointer is captured", () => {
    const commands: string[] = [];
    renderHook(() => {
      useWorkspaceShortcuts(true, () => commands.push("slice"), null);
      useShortcuts(true, {
        pose: origin,
        tool: "translate",
        toggle: () => commands.push("toggle"),
        view: () => commands.push("view"),
        edit: (action) => commands.push(action.kind),
        duplicate: () => commands.push("duplicate"),
        arrange: () => commands.push("arrange"),
        orient: () => commands.push("orient"),
      });
    });
    const { pointer } = setup("translate");
    pointer("pointerdown", 34, 4);
    key("r", { ctrlKey: true });
    key("Delete");
    expect(key("Escape").defaultPrevented).toBe(true);
    expect(commands).toEqual([]);
    key("r", { ctrlKey: true });
    key("Delete");
    expect(commands).toEqual(["slice", "remove"]);
  });
});
