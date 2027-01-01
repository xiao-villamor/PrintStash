import { Euler, MathUtils, Matrix4, Quaternion, Vector3 } from "three";
import type { Pose } from "@/types/slicing";
import { atPose, inspectPlate, maxTriangles, type Piece, type PrintableBed } from "./placement";

const down = new Vector3(0, 0, -1);
const precision = 1e-5;
const sampleBlocks = 2048;
const directionLimit = 12;

function degrees(angle: number) {
  const rounded = Math.round(MathUtils.radToDeg(angle) * 1e9) / 1e9;
  return rounded === 0 ? 0 : rounded;
}

function preciseZyxPose(pose: Pose, q: Quaternion): Pose {
  const m = new Matrix4().makeRotationFromQuaternion(q).elements;
  const horizontal = Math.hypot(m[0], m[1]);
  const singular = horizontal < 1e-12;
  return {
    ...pose,
    rx: singular ? 0 : degrees(Math.atan2(m[6], m[10])),
    ry: degrees(Math.atan2(-m[2], horizontal)),
    rz: degrees(singular ? Math.atan2(-m[4], m[5]) : Math.atan2(m[1], m[0])),
  };
}

export function placeOnFace(piece: Piece, worldNormal: Vector3): Pose {
  const length = worldNormal.length();
  if (!Number.isFinite(length) || !length) throw new RangeError("slicing_invalid_source");
  const normal = worldNormal.clone().divideScalar(length);
  const axis = new Vector3().crossVectors(normal, down);
  const sine = axis.length();
  if (sine < 1e-12 && normal.z < 0) return piece.pose;
  if (sine < 1e-12) axis.set(1, 0, 0);
  else axis.divideScalar(sine);
  const turn = new Quaternion().setFromAxisAngle(axis, Math.atan2(sine, normal.dot(down)));
  return preciseZyxPose(
    piece.pose,
    turn.multiply(new Quaternion().setFromEuler(piece.rotation)).normalize(),
  );
}

interface Facet {
  a: Vector3;
  b: Vector3;
  c: Vector3;
  normal: Vector3;
  area: number;
}

function rankingFacets(points: Float32Array) {
  const count = points.length / 9;
  const block = Math.ceil(count / sampleBlocks);
  const areas = new Float64Array(block);
  const facets: Facet[] = [];
  function add(i: number, area: number) {
    const a = new Vector3().fromArray(points, i);
    const b = new Vector3().fromArray(points, i + 3);
    const c = new Vector3().fromArray(points, i + 6);
    const normal = new Vector3().subVectors(b, a).cross(c.clone().sub(a)).normalize();
    facets.push({ a, b, c, normal, area });
  }
  for (let start = 0; start < count; start += block) {
    const length = Math.min(count - start, block);
    let largest = 0;
    let total = 0;
    for (let j = 0; j < length; j++) {
      const i = (start + j) * 9;
      const x = points[i],
        y = points[i + 1],
        z = points[i + 2];
      const u = points[i + 3] - x,
        v = points[i + 4] - y,
        w = points[i + 5] - z;
      const a = points[i + 6] - x,
        b = points[i + 7] - y,
        c = points[i + 8] - z;
      const nx = v * c - w * b,
        ny = w * a - u * c,
        nz = u * b - v * a;
      areas[j] = Math.sqrt(nx * nx + ny * ny + nz * nz);
      total += areas[j];
      if (areas[j] > areas[largest]) largest = j;
    }
    if (!total) continue;
    add((start + largest) * 9, areas[largest]);
    const remaining = total - areas[largest];
    if (remaining <= 0) continue;
    const inverseGoldenRatio = (Math.sqrt(5) - 1) / 2;
    let target = remaining * (((start / block) * inverseGoldenRatio) % 1);
    for (let j = 0; j < length; j++) {
      if (j === largest) continue;
      target -= areas[j];
      if (target < 0) {
        add((start + j) * 9, remaining);
        break;
      }
    }
  }
  return facets;
}

function directions(facets: Facet[], current: Vector3) {
  const bins = new Map<number, { area: number; face: Facet }>();
  const bucket = (part: number) => Math.round(part * 1000) + 1000;
  for (const face of facets) {
    const { x, y, z } = face.normal;
    const key = (bucket(x) * 2001 + bucket(y)) * 2001 + bucket(z);
    const bin = bins.get(key);
    if (!bin) bins.set(key, { area: face.area, face });
    else {
      bin.area += face.area;
      if (face.area > bin.face.area) bin.face = face;
    }
  }
  const candidates = [current];
  function add(direction: Vector3) {
    if (!candidates.some((item) => item.distanceToSquared(direction) < 1e-14))
      candidates.push(direction);
  }
  for (const axis of [0, 1, 2]) {
    for (const sign of [-1, 1]) add(new Vector3().setComponent(axis, sign));
  }
  const sorted = Array.from(bins.values()).sort((a, b) => b.area - a.area);
  for (const bin of sorted.slice(0, directionLimit)) add(bin.face.normal);
  return candidates;
}

function extent(facets: Facet[], direction: Vector3) {
  let min = Infinity;
  let max = -Infinity;
  for (const { a, b, c } of facets) {
    const x = a.dot(direction),
      y = b.dot(direction),
      z = c.dot(direction);
    min = Math.min(min, x, y, z);
    max = Math.max(max, x, y, z);
  }
  return { max, size: max - min };
}

function rank(facets: Facet[], direction: Vector3, current: Vector3, diagonal: number) {
  const { max, size } = extent(facets, direction);
  const bottom = max - Math.max(precision, size * 1e-5);
  let contact: Facet | undefined;
  let base = 0;
  let unsupported = 0;
  let area = 0;
  for (const face of facets) {
    area += face.area;
    const facing = face.normal.dot(direction);
    if (facing <= Math.SQRT1_2) continue;
    if (
      face.a.dot(direction) >= bottom &&
      face.b.dot(direction) >= bottom &&
      face.c.dot(direction) >= bottom
    ) {
      base += face.area;
      if (!contact || face.area > contact.area) contact = face;
    } else unsupported += (face.area * (facing - Math.SQRT1_2)) / (1 - Math.SQRT1_2);
  }
  const score =
    (2 * base - unsupported) / area - (0.08 * size) / diagonal + 0.01 * current.dot(direction);
  return { direction, score, contact, height: size };
}

function position(piece: Piece, bed: PrintableBed) {
  if (piece.height > bed.height + precision || piece.height < (bed.minHeight ?? 0)) return null;
  if (!inspectPlate([piece], bed)) return piece.pose;
  const margin = bed.margin ?? 0;
  const halfX = piece.width / 2 + margin;
  const halfY = piece.depth / 2 + margin;
  const x = Math.min(1000, bed.width / 2 - halfX);
  const y = Math.min(1000, bed.depth / 2 - halfY);
  if (x < -precision || y < -precision) return null;
  const xs = [MathUtils.clamp(piece.pose.x, -Math.max(0, x), Math.max(0, x))];
  const ys = [MathUtils.clamp(piece.pose.y, -Math.max(0, y), Math.max(0, y))];
  for (const zone of bed.exclusions ?? []) {
    xs.push(zone.left - halfX, zone.right + halfX);
    ys.push(zone.front - halfY, zone.back + halfY);
  }
  let best: Pose | null = null;
  let distance = Infinity;
  for (const targetX of xs) {
    if (Math.abs(targetX) > x + precision || Math.abs(targetX) > 1000) continue;
    for (const targetY of ys) {
      const delta = Math.hypot(targetX - piece.pose.x, targetY - piece.pose.y);
      if (delta >= distance || Math.abs(targetY) > y + precision || Math.abs(targetY) > 1000)
        continue;
      const pose = { ...piece.pose, x: targetX, y: targetY };
      if (inspectPlate([{ ...piece, pose }], bed)) continue;
      best = pose;
      distance = delta;
    }
  }
  return best;
}

function fit(item: Piece, bed: PrintableBed) {
  const unchanged = position(item, bed);
  if (unchanged === item.pose) return unchanged;
  const pose = { ...item.pose, rz: (item.pose.rz % 360) + 90 };
  const turned = position({ ...item, width: item.depth, depth: item.width, pose }, bed);
  return turned === pose ? turned : (unchanged ?? turned);
}

function rotationAt({ rx, ry, rz }: Pose) {
  const rad = MathUtils.degToRad;
  return new Quaternion().setFromEuler(new Euler(rad(rx), rad(ry), rad(rz), "ZYX"));
}

function* alignments(pose: Pose, face?: Facet) {
  yield pose;
  if (!face) return;
  const rotation = rotationAt(pose);
  const corners = [face.a, face.b, face.c];
  const angles = new Set([0]);
  for (const [index, corner] of corners.entries()) {
    const edge = corner
      .clone()
      .sub(corners[(index + 1) % 3])
      .applyQuaternion(rotation);
    const yaw = degrees(Math.atan2(edge.y, edge.x));
    const delta = Math.round(yaw / 90) * 90 - yaw;
    if (angles.has(delta)) continue;
    angles.add(delta);
    yield { ...pose, rz: (pose.rz % 360) + delta };
  }
}

function trial(piece: Piece, pose: Pose, height: number, facets: Facet[], bed: PrintableBed) {
  if (pose === piece.pose) return fit(piece, bed);
  const inverse = rotationAt(pose).invert();
  const scale = pose.scale / 100;
  const width = extent(facets, new Vector3(1, 0, 0).applyQuaternion(inverse)).size * scale;
  const depth = extent(facets, new Vector3(0, 1, 0).applyQuaternion(inverse)).size * scale;
  const minHeight = Math.max(height, bed.minHeight ?? 0);
  if (!fit({ ...piece, pose, width, depth, height: minHeight }, bed)) return null;
  return fit(atPose(piece.source, pose), bed);
}

export function autoOrient(piece: Piece, bed: PrintableBed): Pose | null {
  const { positions } = piece.source;
  if (
    positions.length > maxTriangles * 9 ||
    Math.max(piece.width, piece.depth, piece.height) >
      Math.hypot(bed.width, bed.depth, bed.height) + precision
  )
    return null;
  const facets = rankingFacets(positions);
  if (!facets.length) return null;
  const scale = piece.pose.scale / 100;
  const diagonal = Math.hypot(piece.width, piece.depth, piece.height) / scale;
  const rotation = new Quaternion().setFromEuler(piece.rotation);
  const current = down.clone().applyQuaternion(rotation.clone().invert());
  const candidates = directions(facets, current)
    .map((direction) => rank(facets, direction, current, diagonal))
    .sort((a, b) => Number(Boolean(b.contact)) - Number(Boolean(a.contact)) || b.score - a.score);
  for (const { direction, height, contact } of candidates) {
    if (height * scale > bed.height + precision) continue;
    const pose = placeOnFace(piece, direction.clone().applyQuaternion(rotation));
    for (const aligned of alignments(pose, contact)) {
      const placed = trial(piece, aligned, height * scale, facets, bed);
      if (placed) return placed;
    }
  }
  return null;
}
