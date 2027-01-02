import * as T from "three";
import { readColorToken } from "@/lib/theme-tokens";
import type { FilamentSlot } from "@/types/slicing";
import { selectionFrame } from "./selection";
import type { PickedPart } from "./plate-gestures";
import { modifierBoxes, type BoxTarget } from "./modifier-boxes";
import { paintLayer, type Brush } from "./face-paint";
import { plateBrush, brushCursor, type PaintTarget } from "./paint-stroke";
import type { MeshSource, Piece } from "./placement";
import type { Plate } from "./plate-state";

export interface SurfaceTools {
  filaments?: FilamentSlot[];
  brush?: Brush;
  modifier?: { index: number; mode: "translate" | "scale" };
}

export interface ActiveObject {
  piece: Piece;
  group: T.Group;
  radius: number;
  modifier: BoxTarget | null;
}

function createMesh(source: MeshSource) {
  const geometry = new T.BufferGeometry();
  geometry.setAttribute("position", new T.BufferAttribute(source.positions, 3));
  geometry.computeBoundingSphere();
  return geometry;
}

function partMaterials() {
  const base = { flatShading: true, side: T.DoubleSide };
  const faces = new T.MeshStandardMaterial({ ...base, vertexColors: true });
  const materials = new Map<string, T.MeshStandardMaterial>();
  function solid(color: string) {
    const value = materials.get(color) ?? new T.MeshStandardMaterial({ ...base, color });
    materials.set(color, value);
    return value;
  }
  function keep(colors: string[]) {
    for (const [color, material] of materials) {
      if (colors.includes(color)) continue;
      material.dispose();
      materials.delete(color);
    }
  }
  return {
    faces,
    solid,
    keep,
    dispose() {
      keep([]);
      faces.dispose();
    },
  };
}

interface Part extends PaintTarget {
  group: T.Group;
  piece: Piece;
  decorated: boolean;
}

function partMeshes(
  scene: T.Scene,
  colors: { selected: string; normal: string },
  frame: ReturnType<typeof selectionFrame>,
) {
  const materials = partMaterials();
  const enforce = readColorToken("--scene-build-y");
  const block = readColorToken("--scene-build-x");
  const boxes = modifierBoxes({
    modifier: readColorToken("--chart-2"),
    negative: readColorToken("--chart-3"),
    support_enforcer: enforce,
    support_blocker: block,
  });
  const geometries = new Map<MeshSource, T.BufferGeometry>();
  let parts: Part[] = [];
  function clear() {
    for (const part of parts) {
      scene.remove(part.group);
      if (part.decorated) part.mesh.geometry.dispose();
    }
    parts = [];
  }
  function update(plate: Plate, tools: SurfaceTools) {
    clear();
    const slots = tools.filaments?.map((item) => item.color) ?? [];
    materials.keep([...slots, colors.normal, colors.selected]);
    for (const [source, geometry] of geometries) {
      if (!plate.items.some((item) => item.source === source)) {
        geometry.dispose();
        geometries.delete(source);
      }
    }
    let active: ActiveObject | null = null;
    for (const [index, piece] of plate.items.entries()) {
      const { source, pose, center, height, rotation } = piece;
      const selected = index === plate.selected;
      const original = geometries.get(source) ?? createMesh(source);
      geometries.set(source, original);
      const base = selected ? colors.selected : colors.normal;
      const color = slots[(pose.filament ?? 1) - 1] ?? base;
      const painting = selected ? tools.brush?.layer : undefined;
      const layer =
        painting || pose.colors?.length || pose.supports?.length
          ? paintLayer(piece, { base, slots, enforce, block }, painting ?? null)
          : undefined;
      const geometry = layer ? new T.BufferGeometry() : original;
      if (layer) {
        geometry.setAttribute("position", new T.BufferAttribute(source.positions, 3));
        geometry.setAttribute("color", layer.attribute);
        geometry.boundingSphere = original.boundingSphere;
      }
      const mesh = new T.Mesh(geometry, layer ? materials.faces : materials.solid(color));
      mesh.rotation.copy(rotation);
      mesh.scale.setScalar(pose.scale / 100);
      mesh.position.copy(center).negate();
      const group = new T.Group();
      group.add(mesh);
      group.position.set(pose.x, pose.y, height / 2);
      scene.add(group);
      const modifier = boxes.attach(group, piece, selected ? tools.modifier?.index : undefined);
      parts.push({
        mesh,
        piece,
        group,
        source,
        decorated: !!layer,
        layer: painting ? layer : undefined,
      });
      if (selected) {
        group.add(frame.fit(piece));
        const radius = ((geometry.boundingSphere?.radius ?? height / 2) * pose.scale) / 100;
        active = { piece, group, radius, modifier };
      }
    }
    return { active, parts };
  }
  function dispose() {
    clear();
    for (const geometry of geometries.values()) geometry.dispose();
    boxes.dispose();
    materials.dispose();
  }
  return { update, dispose };
}

export function plateObjects(
  scene: T.Scene,
  colors: { selected: string; normal: string },
  canvas: HTMLCanvasElement,
  camera: T.OrthographicCamera,
) {
  const frame = selectionFrame();
  const model = partMeshes(scene, colors, frame);
  const painter = plateBrush(canvas, camera);
  const cursor = brushCursor(canvas, camera);
  const ray = new T.Raycaster();
  let items: Part[] = [];
  let brush: Brush | undefined;
  let modifier: BoxTarget | null = null;
  function update(plate: Plate, tools: SurfaceTools) {
    const { active, parts } = model.update(plate, tools);
    items = parts;
    brush = tools.brush;
    cursor.set(brush?.diameter ?? 0);
    modifier = active?.modifier ?? null;
    painter.reset(brush ? parts : []);
    canvas.classList.toggle("cursor-crosshair", !!brush);
    canvas.classList.toggle("cursor-grab", !brush);
    canvas.classList.toggle("active:cursor-grabbing", !brush);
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
    if (modifier) {
      const hit = ray.intersectObject(modifier.group.children[0], false)[0];
      if (!hit?.face) return null;
      return {
        ...modifier,
        index: items.findIndex((part) => part.piece === modifier!.piece),
        normal: hit.face.normal,
      };
    }
    const meshes = items.map((p) => p.mesh);
    const hit = ray.intersectObjects<T.Mesh>(meshes, false)[0];
    if (!hit?.face) return null;
    const index = meshes.indexOf(hit.object);
    const normal = hit.face.normal.clone().transformDirection(hit.object.matrixWorld);
    if (normal.dot(ray.ray.direction) > 0) normal.negate();
    return { index, piece: items[index].piece, group: items[index].group, normal };
  }
  function paint(event: PointerEvent) {
    return brush ? painter.start(event, items, brush) : undefined;
  }
  function dispose() {
    model.dispose();
    frame.dispose();
    painter.reset([]);
    cursor.dispose();
  }
  return { update, pick, paint, dispose, refresh: cursor.refresh };
}
