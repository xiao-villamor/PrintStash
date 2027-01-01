import * as T from "three";
import { TransformControls } from "three/addons/controls/TransformControls.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { readColorToken } from "@/lib/theme-tokens";
import { plateGestures, type PickedPart } from "./plate-gestures";
import { selectionFrame } from "./selection";
import { buildPlate, plateView } from "./build-plate";
import type { Pose } from "@/types/slicing";
import type { MeshSource, Piece, PrintableBed } from "./placement";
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

function createMesh(source: MeshSource) {
  const geometry = new T.BufferGeometry();
  geometry.setAttribute("position", new T.BufferAttribute(source.positions, 3));
  geometry.computeBoundingSphere();
  return geometry;
}

interface ActiveObject {
  piece: Piece;
  group: T.Group;
  radius: number;
}

function plateObjects(
  scene: T.Scene,
  colors: ReturnType<typeof sceneColors>,
  canvas: HTMLCanvasElement,
  camera: T.OrthographicCamera,
) {
  const selected = new T.MeshStandardMaterial({
    color: colors.selected,
    flatShading: true,
    side: T.DoubleSide,
  });
  const normal = new T.MeshStandardMaterial({
    color: colors.normal,
    flatShading: true,
    side: T.DoubleSide,
  });
  const ray = new T.Raycaster();
  const geometries = new Map<MeshSource, T.BufferGeometry>();
  const groups: T.Group[] = [];
  const meshes: T.Mesh[] = [];
  const frame = selectionFrame();
  let pieces: Piece[] = [];

  function update(plate: Plate) {
    let active: ActiveObject | null = null;
    for (const group of groups) scene.remove(group);
    groups.length = 0;
    meshes.length = 0;
    pieces = plate.items;
    for (const [source, geometry] of geometries) {
      if (!plate.items.some((item) => item.source === source)) {
        geometry.dispose();
        geometries.delete(source);
      }
    }
    for (const [index, piece] of plate.items.entries()) {
      const { source, pose, center, height, rotation } = piece;
      const geometry = geometries.get(source) ?? createMesh(source);
      geometries.set(source, geometry);
      const mesh = new T.Mesh(geometry, index === plate.selected ? selected : normal);
      mesh.rotation.copy(rotation);
      mesh.scale.setScalar(pose.scale / 100);
      mesh.position.copy(center).negate();
      const group = new T.Group();
      group.add(mesh);
      meshes.push(mesh);
      group.position.set(pose.x, pose.y, height / 2);
      groups.push(group);
      scene.add(group);
      if (index === plate.selected) {
        group.add(frame.fit(piece));
        const radius = ((geometry.boundingSphere?.radius ?? height / 2) * pose.scale) / 100;
        active = { piece, group, radius };
      }
    }
    return active;
  }

  function pick(event: PointerEvent): PickedPart | null {
    const rect = canvas.getBoundingClientRect();
    ray.setFromCamera(
      new T.Vector2(
        (2 * (event.clientX - rect.left)) / rect.width - 1,
        1 - (2 * (event.clientY - rect.top)) / rect.height,
      ),
      camera,
    );
    const hit = ray.intersectObjects<T.Mesh>(meshes, false)[0];
    if (!hit?.face) return null;
    const index = meshes.indexOf(hit.object);
    const normal = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
    if (normal.dot(ray.ray.direction) > 0) normal.negate();
    return { index, piece: pieces[index], group: groups[index], normal };
  }

  function dispose() {
    for (const geometry of geometries.values()) geometry.dispose();
    frame.dispose();
    normal.dispose();
    selected.dispose();
  }

  return { update, pick, dispose };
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

function frameView(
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
    camera.position.copy(offset).add(target);
    camera.zoom = (Math.min(camera.right, camera.top) * 0.84) / active.radius;
  }
  camera.updateProjectionMatrix();
  controls.update();
}

export function plate(
  el: HTMLElement,
  bed: PrintableBed,
  edit: (action: EditPlate) => void,
  report: (pose: Pose | null) => void,
  orientCamera: (camera: T.OrthographicCamera) => void,
) {
  const stage = createStage(el, bed);
  const { renderer, canvas, camera, scene, transform, controls, objects } = stage;
  let active: ActiveObject | null = null;
  let mode: Tool | null = null;
  let blocked = false;

  let frame: number | null = null;
  function render() {
    if (frame === null) frame = requestAnimationFrame(draw);
  }
  function draw() {
    gestures.flush();
    if (active && !transform.dragging) {
      const size = Math.max(
        0.82,
        Math.min(3.35, (8.6 * active.radius * camera.zoom) / (camera.top - camera.bottom)),
      );
      if (Math.abs(transform.size - size) > 0.001) transform.setSize(size);
    }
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
    active: () => active,
    enabled: () => !blocked,
    face: () => mode === "face",
    pick: objects.pick,
    render,
    edit,
    report,
  });
  controls.addEventListener("change", render);
  transform.addEventListener("change", render);

  function update(plate: Plate, tool: Tool | null, disabled: boolean) {
    gestures.cancel();
    blocked = disabled;
    transform.detach();
    mode = tool;
    active = objects.update(plate);
    transform.enabled = Boolean(active && mode && mode !== "face" && !blocked);
    if (active && mode && mode !== "face" && !blocked) {
      transform.showX = transform.showY = true;
      transform.showZ = mode !== "translate";
      transform.showXY = mode !== "rotate";
      transform.showXZ = transform.showYZ = mode === "scale";
      transform.setMode(mode);
      transform.attach(active.group);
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
