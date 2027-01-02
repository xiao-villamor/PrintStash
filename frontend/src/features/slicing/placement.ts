import { Box3, Euler, MathUtils, Quaternion, Vector3 } from "three";
import type { BedExclusion, BuildVolume, Pose, SliceProfile, SliceSettings } from "@/types/slicing";

export const origin: Pose = { x: 0, y: 0, rx: 0, ry: 0, rz: 0, scale: 100 };
export const maxTriangles = 2_000_000;
export const maxObjects = 16;

export interface MeshSource {
  partIndex?: number;
  name: string;
  positions: Float32Array;
  file: File | null;
}

export interface Piece extends BuildVolume {
  source: MeshSource;
  pose: Pose;
  center: Vector3;
  rotation: Euler;
}

const epsilon = 1e-5;
export interface PrintableBed extends BuildVolume {
  exclusions?: BedExclusion[];
  margin?: number;
  clearance?: number;
  minHeight?: number;
}
export function printableBed(profile: SliceProfile, settings: SliceSettings): PrintableBed {
  const { brim_type, brim_width, skirt_loops } = settings;
  const brim = brim_type === "outer_only" || brim_type === "auto_brim" ? brim_width : 0;
  const skirt = skirt_loops
    ? (profile.skirt_distance_mm ?? 0) + skirt_loops * profile.nozzle_mm * 1.5
    : 0;
  return {
    ...profile.bed,
    margin: brim + skirt,
    clearance: Math.max(2, 2 * brim),
    minHeight: (settings.expert?.initial_layer_print_height ?? profile.initial_layer_height_mm) / 2,
  };
}
const angle = (degrees: number) => MathUtils.degToRad(degrees % 360);

export function validPose({ x, y, rx, ry, rz, scale }: Pose) {
  return (
    Math.abs(x) <= 1000 &&
    Math.abs(y) <= 1000 &&
    [rx, ry, rz].every((value) => Math.abs(value) <= 36000) &&
    scale >= 0.01 &&
    scale <= 10000
  );
}

export function atPose(source: MeshSource, pose: Pose): Piece {
  const { positions } = source;
  if (!positions.length || positions.length % 9 || !validPose(pose))
    throw new RangeError("slicing_invalid_source");
  const { rx, ry, rz, scale } = pose;
  const rotation = new Euler(angle(rx), angle(ry), angle(rz), "ZYX");
  const point = new Vector3();
  const box = new Box3();
  const quaternion = new Quaternion().setFromEuler(rotation);
  for (let i = 0; i < positions.length; i += 3) {
    point
      .fromArray(positions, i)
      .applyQuaternion(quaternion)
      .multiplyScalar(scale / 100);
    box.expandByPoint(point);
  }
  const { x: width, y: depth, z: height } = box.getSize(point);
  if (![width, depth, height].every((value) => Number.isFinite(value) && value > 0))
    throw new RangeError("slicing_invalid_source");
  return { source, pose, width, depth, height, rotation, center: box.getCenter(new Vector3()) };
}

export function triangleCount(items: Piece[]) {
  return items.reduce((sum, item) => sum + item.source.positions.length / 9, 0);
}

type Conflict =
  | { kind: "exclusion" | "thin"; index: number }
  | { kind: "outside"; index: number }
  | { kind: "overlap"; left: number; right: number };
export function inspectPlate(items: Piece[], bed: PrintableBed): Conflict | null {
  const margin = bed.margin ?? 0;
  const clearance = bed.clearance ?? 2;
  for (const [index, a] of items.entries()) {
    if (a.height < (bed.minHeight ?? 0)) return { kind: "thin", index };
    if (
      a.height > bed.height + epsilon ||
      a.width + 2 * (Math.abs(a.pose.x) + margin) > bed.width + epsilon ||
      a.depth + 2 * (Math.abs(a.pose.y) + margin) > bed.depth + epsilon
    )
      return { kind: "outside", index };
    const x = a.width / 2 + margin;
    const y = a.depth / 2 + margin;
    if (
      bed.exclusions?.some(
        (zone) =>
          a.pose.x + x > zone.left &&
          a.pose.x - x < zone.right &&
          a.pose.y + y > zone.front &&
          a.pose.y - y < zone.back,
      )
    )
      return { kind: "exclusion", index };
    for (let j = 0; j < index; j++) {
      const b = items[j];
      if (
        Math.abs(a.pose.x - b.pose.x) < (a.width + b.width) / 2 + clearance - epsilon &&
        Math.abs(a.pose.y - b.pose.y) < (a.depth + b.depth) / 2 + clearance - epsilon
      )
        return { kind: "overlap", left: j, right: index };
    }
  }
  return null;
}

interface Slot {
  index: number;
  width: number;
  depth: number;
}
interface Row {
  width: number;
  depth: number;
  parts: Slot[];
}

function packRows(slots: Slot[], width: number, limit: number, gap: number) {
  const rows: Row[] = [];
  for (const slot of slots) {
    let row = rows.find(
      (candidate) =>
        candidate.parts.length < limit && candidate.width + gap + slot.width <= width + epsilon,
    );
    if (!row) {
      row = { width: 0, depth: slot.depth, parts: [] };
      rows.push(row);
    }
    row.width += slot.width + (row.parts.length ? gap : 0);
    row.parts.push(slot);
  }
  return rows;
}

function centerRows(items: Piece[], rows: Row[], depth: number, vertical: boolean, gap: number) {
  let y = -depth / 2;
  const result: Piece[] = [];
  for (const row of rows) {
    let x = -row.width / 2;
    for (const slot of row.parts) {
      const a = x + slot.width / 2;
      const b = y + row.depth / 2;
      const item = items[slot.index];
      const pose = { ...item.pose, x: vertical ? b : a, y: vertical ? a : b };
      result[slot.index] = { ...item, pose };
      x += slot.width + gap;
    }
    y += row.depth + gap;
  }
  return result;
}

export function arrange(items: Piece[], bed: PrintableBed): Piece[] | null {
  const gap = Math.max(10, bed.clearance ?? 2);
  const margins = 2 * (bed.margin ?? 0);
  let best: Piece[] | null = null;
  let shortest = Infinity;
  for (const vertical of [false, true]) {
    const u = vertical ? "depth" : "width";
    const v = vertical ? "width" : "depth";
    const slots = items
      .map((item, index) => ({ index, width: item[u], depth: item[v] }))
      .sort((a, b) => b.depth - a.depth || b.width - a.width);
    for (let limit = 1; limit <= items.length; limit++) {
      const rows = packRows(slots, bed[u] - margins, limit, gap);
      const width = Math.max(...rows.map((row) => row.width));
      const depth = rows.reduce((total, row) => total + row.depth + gap, -gap);
      if (width + margins > bed[u] + epsilon || depth + margins > bed[v] + epsilon) continue;
      const score = Math.hypot(width, depth);
      if (score >= shortest) continue;
      const next = centerRows(items, rows, depth, vertical, gap);
      if (inspectPlate(next, bed) || !next.every((item) => validPose(item.pose))) continue;
      best = next;
      shortest = score;
    }
  }
  return best;
}
