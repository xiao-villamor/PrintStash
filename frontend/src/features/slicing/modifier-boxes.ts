import * as T from "three";
import type { Pose, SliceModifier } from "@/types/slicing";
import type { Piece } from "./placement";

export interface BoxTarget {
  group: T.Group;
  piece: Piece;
  box: { index: number; value: SliceModifier };
}

export function positionBox({ group, piece, box: { value } }: BoxTarget) {
  group.position.set(value.x, value.y, value.z - piece.height / 2);
  group.scale.set(value.width, value.depth, value.height);
}

export function changedBox(target: BoxTarget, changes: Partial<SliceModifier>): Pose {
  const {
    piece: { pose },
    box: { index },
  } = target;
  return {
    ...pose,
    modifiers: pose.modifiers?.map((box, i) => (i === index ? { ...box, ...changes } : box)),
  };
}

const precise = (n: number) => Math.round(n * 100) / 100 || 0;
const dimension = (n: number) => Math.min(2000, Math.max(0.01, precise(n)));

export function readBox(target: BoxTarget, mode: "scale" | "translate" | "rotate") {
  const {
    piece,
    group,
    box: { value },
  } = target;
  const { position, scale } = group;
  const changes =
    mode === "scale"
      ? { width: dimension(scale.x), depth: dimension(scale.y), height: dimension(scale.z) }
      : {
          x: precise(position.x),
          y: precise(position.y),
          z: precise(position.z + piece.height / 2),
        };
  const box = { ...value, ...changes };
  box.z = Math.max(box.height / 2, box.z);
  positionBox({ ...target, box: { ...target.box, value: box } });
  return changedBox(target, box);
}

export function modifierBoxes(tones: Record<SliceModifier["kind"], string>) {
  const geometry = new T.BoxGeometry();
  const outline = new T.EdgesGeometry(geometry);
  const materials = new Map<string, { surface: T.MeshBasicMaterial; line: T.LineBasicMaterial }>();
  function colors(kind: SliceModifier["kind"], selected: boolean) {
    const id = kind + String(selected);
    let material = materials.get(id);
    if (!material) {
      const params = { color: tones[kind], transparent: true, depthTest: false, depthWrite: false };
      material = {
        surface: new T.MeshBasicMaterial({ ...params, opacity: selected ? 0.31 : 0.14 }),
        line: new T.LineBasicMaterial({ ...params, opacity: selected ? 1 : 0.65 }),
      };
      materials.set(id, material);
    }
    return material;
  }
  function attach(parent: T.Group, piece: Piece, selection?: number) {
    let target: BoxTarget | null = null;
    for (const [index, value] of (piece.pose.modifiers ?? []).entries()) {
      const { line, surface } = colors(value.kind, selection === index);
      const group = new T.Group();
      const mesh = new T.Mesh(geometry, surface);
      const border = new T.LineSegments(outline, line);
      mesh.renderOrder = 2;
      border.renderOrder = 3;
      group.add(mesh, border);
      parent.add(group);
      const box = { piece, group, box: { index, value } };
      positionBox(box);
      if (selection === index) target = box;
    }
    return target;
  }
  function dispose() {
    geometry.dispose();
    outline.dispose();
    for (const { surface, line } of materials.values()) {
      surface.dispose();
      line.dispose();
    }
  }
  return { attach, dispose };
}
