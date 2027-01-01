import {
  Euler,
  MathUtils,
  Quaternion,
  Vector2,
  Vector3,
  type Group,
  type OrthographicCamera,
} from "three";
import type { OrbitControls } from "three/addons/controls/OrbitControls.js";
import type { TransformControls } from "three/addons/controls/TransformControls.js";
import type { Pose } from "@/types/slicing";
import { placeOnFace } from "./orientation";
import type { Piece } from "./placement";
import type { EditPlate } from "./plate-state";

export function dragPosition(
  camera: OrthographicCamera,
  height: number,
  pose: Pose,
  dx: number,
  dy: number,
  snap: boolean,
): Pose {
  const scale = (camera.top - camera.bottom) / (height * camera.zoom);
  const right = new Vector3().setFromMatrixColumn(camera.matrixWorld, 0);
  const elevation = camera.matrixWorld.elements[10];
  const across = dx * scale;
  const along = Math.abs(elevation) < 0.08 ? 0 : (-dy * scale) / elevation;
  const precision = snap ? 1 : 100;
  const round = (value: number) => Math.round(value * precision) / precision || 0;
  return {
    ...pose,
    x: round(pose.x + right.x * across - right.y * along),
    y: round(pose.y + right.y * across + right.x * along),
  };
}

interface Target {
  group: Group;
  piece: Piece;
}

export interface PickedPart extends Target {
  index: number;
  normal: Vector3;
}

type Grab = { kind: "gizmo"; hit: Target } | { kind: "direct" | "face"; hit: PickedPart };

type Motion = Pick<PointerEvent, "clientX" | "clientY" | "shiftKey">;

type Drag = Grab & {
  start: PointerEvent;
  pending: Motion | null;
  previous: Motion | null;
  pose: Pose | null;
};

interface Options {
  canvas: HTMLCanvasElement;
  camera: OrthographicCamera;
  controls: OrbitControls;
  transform: TransformControls;
  active: () => Target | null;
  pick: (event: PointerEvent) => PickedPart | null;
  enabled: () => boolean;
  face: () => boolean;
  render: () => void;
  edit: (action: EditPlate) => void;
  report: (pose: Pose | null) => void;
}

let owner: HTMLCanvasElement | null = null;

export function isPlateDragging() {
  return owner !== null;
}

function rounded(value: number) {
  return Math.round(value * 100) / 100 || 0;
}

function readGizmo({ piece, group }: Target, transform: TransformControls): Pose {
  const { pose } = piece;
  if (transform.mode === "translate") {
    group.position.z = piece.height / 2;
    return { ...pose, x: rounded(group.position.x), y: rounded(group.position.y) };
  }
  if (transform.mode === "scale") {
    const axis = transform.axis?.[0];
    const factor = axis === "Y" ? group.scale.y : axis === "Z" ? group.scale.z : group.scale.x;
    const scale = Number.isFinite(factor)
      ? Math.min(10000, Math.max(0.01, rounded(pose.scale * factor)))
      : pose.scale;
    group.scale.setScalar(scale / pose.scale);
    group.position.z = (piece.height * group.scale.x) / 2;
    return { ...pose, scale };
  }
  const rotation = group.quaternion.clone().multiply(new Quaternion().setFromEuler(piece.rotation));
  const angles = new Euler().setFromQuaternion(rotation, "ZYX");
  return {
    ...pose,
    rx: rounded(MathUtils.radToDeg(angles.x)),
    ry: rounded(MathUtils.radToDeg(angles.y)),
    rz: rounded(MathUtils.radToDeg(angles.z)),
  };
}

function gizmoInput({ transform, canvas, camera, active }: Options) {
  const point = new Vector2();
  function aim(event: Motion) {
    const rect = canvas.getBoundingClientRect();
    point.set(
      ((event.clientX - rect.left) * 2) / rect.width - 1,
      1 - ((event.clientY - rect.top) * 2) / rect.height,
    );
    transform.getRaycaster().setFromCamera(point, camera);
  }
  function hover(event: PointerEvent) {
    if (!transform.enabled) return null;
    const target = active();
    if (!target) return null;
    aim(event);
    transform.pointerHover(null);
    return transform.axis ? target : null;
  }
  function snap(value: boolean) {
    transform.setTranslationSnap(value ? 1 : null);
    transform.setRotationSnap(value ? Math.PI / 12 : null);
    transform.setScaleSnap(value ? 0.05 : null);
  }
  function move(event: Motion, hit: Target) {
    snap(event.shiftKey);
    aim(event);
    transform.pointerMove(null);
    return readGizmo(hit, transform);
  }
  function end() {
    transform.pointerUp(null);
    snap(false);
  }
  return { hover, move, end };
}

function commit({ kind, hit, pose, start }: Drag, event: PointerEvent, edit: Options["edit"]) {
  if (kind === "face") {
    if (Math.hypot(event.clientX - start.clientX, event.clientY - start.clientY) < 4)
      edit({ kind: "pose", index: hit.index, pose: placeOnFace(hit.piece, hit.normal) });
  } else if (kind === "direct") {
    edit(pose ? { kind: "pose", pose, index: hit.index } : { kind: "select", index: hit.index });
  } else if (pose) edit({ kind: "pose", pose });
}

export function plateGestures(options: Options) {
  const { canvas, camera, controls, transform, pick, enabled, face, render, edit, report } =
    options;
  const gizmo = gizmoInput(options);
  let drag: Drag | null = null;
  const listeners = new AbortController();
  const { signal } = listeners;

  function cancel() {
    if (!drag) return;
    const {
      hit: { group, piece },
      start,
      kind,
      pose,
    } = drag;
    drag = null;
    owner = null;
    if (kind === "gizmo") gizmo.end();
    group.position.set(piece.pose.x, piece.pose.y, piece.height / 2);
    group.quaternion.identity();
    group.scale.setScalar(1);
    controls.enabled = true;
    if (canvas.hasPointerCapture(start.pointerId)) canvas.releasePointerCapture(start.pointerId);
    if (pose) report(null);
    render();
  }

  function start(event: PointerEvent) {
    if (
      owner ||
      !enabled() ||
      !event.isPrimary ||
      event.button !== 0 ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey
    )
      return;
    const target = gizmo.hover(event);
    const initial = { start: event, pending: null, previous: null, pose: null };
    if (target) {
      transform.pointerDown(null);
      drag = { ...initial, kind: "gizmo", hit: target };
    } else {
      const hit = pick(event);
      if (!hit || hit.normal.lengthSq() === 0) return;
      drag = { ...initial, kind: face() ? "face" : "direct", hit };
    }
    owner = canvas;
    controls.enabled = false;
    try {
      canvas.setPointerCapture(event.pointerId);
    } catch (error) {
      cancel();
      event.stopImmediatePropagation();
      if (!(error instanceof DOMException && error.name === "NotFoundError")) throw error;
    }
  }
  function move(event: PointerEvent) {
    if (!drag) {
      if (!event.buttons && event.isPrimary && event.pointerType !== "touch") gizmo.hover(event);
      return;
    }
    if (drag.start.pointerId !== event.pointerId || drag.kind === "face") return;
    const distance = Math.hypot(
      event.clientX - drag.start.clientX,
      event.clientY - drag.start.clientY,
    );
    if (!drag.pose && !drag.pending && distance < (drag.kind === "direct" ? 3 : 1)) return;
    drag.pending = event;
    render();
  }
  function flush(live = true) {
    if (!drag?.pending) return;
    const { pending, start, hit } = drag;
    drag.pending = null;
    drag.previous = pending;
    if (drag.kind === "gizmo") drag.pose = gizmo.move(pending, hit);
    else {
      drag.pose = dragPosition(
        camera,
        canvas.clientHeight,
        hit.piece.pose,
        pending.clientX - start.clientX,
        pending.clientY - start.clientY,
        pending.shiftKey,
      );
      hit.group.position.set(drag.pose.x, drag.pose.y, hit.piece.height / 2);
    }
    if (live) report(drag.pose);
  }
  function finish(event: PointerEvent) {
    if (!drag || drag.start.pointerId !== event.pointerId) return;
    flush(false);
    const finished = drag;
    cancel();
    if (enabled()) commit(finished, event, edit);
  }
  function interrupted(event: PointerEvent) {
    if (drag?.start.pointerId !== event.pointerId) return;
    event.stopImmediatePropagation();
    cancel();
  }
  function shift(event: KeyboardEvent) {
    if (!drag || event.key !== "Shift") return;
    const last = drag.pending ?? drag.previous;
    const shiftKey = event.type === "keydown";
    if (!last || last.shiftKey === shiftKey) return;
    drag.pending = { clientX: last.clientX, clientY: last.clientY, shiftKey };
    render();
  }
  function keyboard(event: KeyboardEvent) {
    if (!drag || ["Control", "Meta", "Alt"].includes(event.key)) return;
    if (event.key === "Shift") return shift(event);
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.key === "Escape") cancel();
  }

  transform.disconnect();
  canvas.classList.add("cursor-grab", "active:cursor-grabbing");
  canvas.addEventListener("pointerdown", start, { signal });
  canvas.addEventListener("pointermove", move, { signal });
  canvas.addEventListener("pointerup", finish, { signal });
  canvas.addEventListener("pointercancel", interrupted, { signal });
  canvas.addEventListener("lostpointercapture", interrupted, { signal });
  window.addEventListener("keydown", keyboard, { signal, capture: true });
  window.addEventListener("keyup", shift, { signal, capture: true });
  window.addEventListener("blur", cancel, { signal });
  controls.connect(canvas);
  return {
    cancel,
    flush,
    dispose() {
      cancel();
      listeners.abort();
      controls.dispose();
    },
  };
}
