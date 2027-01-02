import * as T from "three";
import { TransformControls } from "three/addons/controls/TransformControls.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { readColorToken } from "@/lib/theme-tokens";
import { plateGestures } from "./plate-gestures";
import { plateObjects, type ActiveObject, type SurfaceTools } from "./plate-objects";
import { buildPlate, plateView } from "./build-plate";
import type { Pose } from "@/types/slicing";
import type { PrintableBed } from "./placement";
import type { EditPlate, Plate } from "./plate-state";

export type Tool = "translate" | "rotate" | "scale" | "face";
export type View = "iso" | "top" | "front" | "fit" | "bottom" | "rear" | "left" | "right";

function sceneColors() {
  return {
    background: readColorToken("--muted"),
    selected: readColorToken("--scene-build-object"),
    normal: readColorToken("--scene-height-high"),
    sky: readColorToken("--scene-light-sky"),
    ground: readColorToken("--scene-light-ground"),
  };
}

function createStage(el: HTMLElement, bed: PrintableBed) {
  const colors = sceneColors();
  const renderer = new T.WebGLRenderer({ antialias: true });
  const canvas = renderer.domElement;
  el.append(canvas);
  const scene = new T.Scene();
  scene.background = new T.Color(colors.background);
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 1, Math.max(2500, bed.height * 4));
  camera.up.set(0, 0, 1);
  const transform = new TransformControls(camera, canvas);
  scene.add(transform.getHelper());
  transform.setSize(0.82);
  transform.setSpace("world");
  const controls = new OrbitControls(camera);
  controls.zoomToCursor = true;
  controls.minZoom = 0.1;
  controls.maxZoom = 100;
  const sun = new T.DirectionalLight(colors.sky, 2.45);
  sun.position.set(-0.55, -1, 2.5);
  const rim = new T.DirectionalLight(colors.sky, 1.2);
  rim.position.set(1, 0.6, 0.8);
  scene.add(sun, rim, new T.HemisphereLight(colors.sky, colors.ground, 1.55));
  const surface = new T.Group();
  scene.add(surface);
  const disposePlate = buildPlate(surface, bed);
  const objects = plateObjects(scene, colors, canvas, camera);

  function dispose() {
    transform.detach();
    transform.dispose();
    disposePlate();
    objects.dispose();
    renderer.dispose();
    canvas.remove();
  }

  return { renderer, canvas, camera, scene, transform, controls, objects, surface, dispose };
}

const fitFraction = 0.84;

export function sizePlateTool(
  transform: TransformControls,
  camera: T.OrthographicCamera,
  radius: number,
) {
  if (!transform.object) return;
  camera.updateWorldMatrix(true, false);
  const center = transform.object.getWorldPosition(new T.Vector3()).project(camera);
  const height = camera.top - camera.bottom;
  const room = Math.min(
    (fitFraction - Math.abs(center.x)) * (camera.right - camera.left),
    (fitFraction - Math.abs(center.y)) * height,
  );
  const reach = transform.mode === "rotate" ? 0.75 : 0.6;
  const limit = (2 * room) / (height * reach);
  const size = Math.max(0.82, Math.min(limit, (8.6 * radius * camera.zoom) / height));
  if (Math.abs(transform.size - size) > 0.001) transform.setSize(size);
}

export function frameView(
  camera: T.OrthographicCamera,
  controls: OrbitControls,
  name: View,
  active: ActiveObject | null,
) {
  const offset = camera.position.clone().sub(controls.target);
  const target = controls.target.set(0, 0, 0);
  camera.zoom = 1.12;
  camera.position.copy(plateView);
  if (name === "top" || name === "bottom") {
    camera.position.set(0, -0.01, name === "top" ? 500 : -500);
    camera.zoom = 0.96;
  } else if (name === "front" || name === "rear" || name === "right" || name === "left") {
    if (active) target.copy(active.group.position);
    const x = name === "left" ? -500 : name === "right" ? 500 : 0;
    const y = name === "front" ? -500 : name === "rear" ? 500 : 0;
    camera.position.set(x, y, 0).add(target);
    camera.zoom = active ? Math.min(2.5, (camera.top * 1.7) / active.piece.height) : 1;
  } else if (name === "fit" && active) {
    target.copy(active.group.position);
    let radius = active.radius;
    if (active.modifier) {
      const { group } = active.modifier;
      group.getWorldPosition(target);
      radius = Math.max(
        radius + target.distanceTo(active.group.position),
        group.scale.length() / 2,
      );
    }
    camera.position.copy(offset).add(target);
    camera.zoom = (Math.min(camera.right, camera.top) * fitFraction) / radius;
  }
  camera.updateProjectionMatrix();
  controls.update();
}

export function plateFraming(camera: T.OrthographicCamera, controls: OrbitControls) {
  let previous: number | undefined;
  return function enter(number: number, items: Plate["items"]) {
    if (previous === number) return;
    const initial = previous === undefined;
    previous = number;
    if (initial) return;
    camera.updateMatrixWorld();
    const bounds = new T.Box3();
    const box = new T.Box3();
    const center = new T.Vector3();
    const size = new T.Vector3();
    for (const { pose, width, depth, height } of items) {
      center.set(pose.x, pose.y, height / 2);
      size.set(width, depth, height);
      bounds.union(box.setFromCenterAndSize(center, size).applyMatrix4(camera.matrixWorldInverse));
    }
    const { min, max } = bounds;
    const x = camera.right / camera.zoom;
    const y = camera.top / camera.zoom;
    if (min.x >= -x && max.x <= x && min.y >= -y && max.y <= y) return;
    const offset = camera.position.clone().sub(controls.target);
    controls.target.copy(camera.localToWorld(bounds.getCenter(center)));
    camera.position.copy(offset).add(controls.target);
    bounds.getSize(size);
    camera.zoom = Math.min(
      camera.zoom,
      (fitFraction * (camera.right - camera.left)) / size.x,
      (fitFraction * (camera.top - camera.bottom)) / size.y,
    );
    camera.updateProjectionMatrix();
    controls.update();
  };
}

export function plate(
  el: HTMLElement,
  bed: PrintableBed,
  edit: (action: EditPlate) => void,
  report: (pose: Pose | null) => void,
  orientCamera: (camera: T.OrthographicCamera) => void,
  showMenu: (index: number, x: number, y: number) => void,
) {
  const stage = createStage(el, bed);
  const { renderer, canvas, camera, scene, transform, controls, objects } = stage;
  const enterPlate = plateFraming(camera, controls);
  let active: ActiveObject | null = null;
  let mode: Tool | null = null;
  let blocked = false;
  let editingSurface = false;

  let frame: number | null = null;
  function render() {
    if (frame === null) frame = requestAnimationFrame(draw);
  }
  function draw() {
    gestures.flush();
    objects.refresh();
    if (active && !transform.dragging) sizePlateTool(transform, camera, active.radius);
    stage.surface.visible = camera.position.z >= -0.5;
    orientCamera(camera);
    renderer.render(scene, camera);
    frame = null;
  }

  function view(name: View) {
    gestures.cancel();
    frameView(camera, controls, name, active);
    render();
  }

  const resize = new ResizeObserver(() => {
    const { clientWidth: w, clientHeight: h } = el;
    if (!w || !h) return;
    const unit =
      Math.max(Math.max(360, bed.width * 1.35) / w, Math.max(290, bed.depth * 1.13) / h) / 2;
    Object.assign(camera, { left: -w * unit, right: w * unit, top: h * unit, bottom: -h * unit });
    camera.updateProjectionMatrix();
    renderer.setSize(w, h);
    render();
  });
  resize.observe(el);
  const gestures = plateGestures({
    canvas,
    camera,
    controls,
    transform,
    active: () => active?.modifier ?? active,
    paint: objects.paint,
    enabled: () => !blocked,
    face: () => mode === "face",
    pick: objects.pick,
    context(event) {
      if (editingSurface) return;
      const hit = objects.pick(event);
      if (hit && !hit.box) showMenu(hit.index, event.clientX, event.clientY);
    },
    render,
    edit,
    report,
  });
  controls.addEventListener("change", render);
  transform.addEventListener("change", render);

  function update(
    plateNumber: number,
    plate: Plate,
    tool: Tool | null,
    disabled: boolean,
    tools: SurfaceTools = {},
  ) {
    gestures.cancel();
    blocked = disabled;
    editingSurface = !!(tools.brush || tools.modifier);
    transform.detach();
    mode = tools.brush ? null : (tools.modifier?.mode ?? tool);
    active = objects.update(plate, tools);
    enterPlate(plateNumber, plate.items);
    transform.enabled = Boolean(active && mode && mode !== "face" && !blocked);
    if (active && mode && mode !== "face" && !blocked) {
      transform.showX = transform.showY = true;
      transform.showZ = !!active.modifier || mode !== "translate";
      transform.showXY = mode !== "rotate";
      transform.showXZ = transform.showYZ = !!active.modifier || mode === "scale";
      transform.setMode(mode);
      transform.attach(active.modifier?.group ?? active.group);
    }
    render();
  }

  function dispose() {
    controls.removeEventListener("change", render);
    transform.removeEventListener("change", render);
    gestures.dispose();
    resize.disconnect();
    stage.dispose();
    if (frame !== null) cancelAnimationFrame(frame);
  }
  view("iso");
  return { update, view, cancel: gestures.cancel, dispose };
}
