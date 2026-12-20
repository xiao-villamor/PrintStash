/**
 * How far each point of one mesh lies from the surface of another, signed.
 *
 * A positive distance is outside the other surface and a negative one inside
 * it, judged by the face normal of the nearest triangle: the reading the
 * deviation map colours as material added or removed. Distances under `floor`
 * stop the search early and read as zero; the smallest tolerance a person can
 * choose is far above it. Points with no surface within `cap` are told inside
 * from outside by ray parity and read as `±cap`, so one stray feature cannot
 * make every other query search the whole mesh.
 */
import { BufferAttribute, BufferGeometry, DoubleSide, Matrix4, Ray, Vector3 } from "three";
import { MeshBVH, type HitPointInfo } from "three-mesh-bvh";
import type { MeshBounds } from "./measured-mesh";

export interface MeshSurface {
  bvh: MeshBVH;
  /** The triangle index the BVH reordered; `faceIndex` reads through it. */
  index: ArrayLike<number>;
  positions: Float32Array;
}

export interface DistanceLimits {
  floor: number;
  cap: number;
}

export function meshSurface(positions: Float32Array): MeshSurface {
  const geometry = new BufferGeometry();
  geometry.setAttribute("position", new BufferAttribute(positions, 3));
  const bvh = new MeshBVH(geometry);
  const index = geometry.getIndex();
  if (index === null) throw new Error("mesh_bvh_without_index");
  return { bvh, index: index.array, positions };
}

const point = new Vector3();
const offset = new Vector3();
const normal = new Vector3();
const edgeA = new Vector3();
const edgeB = new Vector3();
const hit: HitPointInfo = { point: new Vector3(), distance: 0, faceIndex: 0 };

/** The unit normal of a surface triangle, as the mesh winds it. */
export function surfaceNormal(surface: MeshSurface, face: number, target: Vector3): Vector3 {
  const { index, positions } = surface;
  const a = index[face * 3] * 3;
  const b = index[face * 3 + 1] * 3;
  const c = index[face * 3 + 2] * 3;
  edgeA.set(
    positions[b] - positions[a],
    positions[b + 1] - positions[a + 1],
    positions[b + 2] - positions[a + 2],
  );
  edgeB.set(
    positions[c] - positions[a],
    positions[c + 1] - positions[a + 1],
    positions[c + 2] - positions[a + 2],
  );
  return target.crossVectors(edgeA, edgeB).normalize();
}

/** Signed distance of every point, after `transform`, to `surface`. */
export function signedDistances(
  surface: MeshSurface,
  points: Float32Array,
  transform: Matrix4 | null,
  limits: DistanceLimits,
  onProgress?: (done: number) => void,
): Float32Array<ArrayBuffer> {
  const count = points.length / 3;
  const distances = new Float32Array(count);
  for (let index = 0; index < count; index += 1) {
    point.fromArray(points, index * 3);
    if (transform) point.applyMatrix4(transform);
    distances[index] = signedDistance(surface, point, limits);
    if (onProgress && (index & 0xffff) === 0xffff) onProgress(index + 1);
  }
  onProgress?.(count);
  return distances;
}

export function signedDistance(surface: MeshSurface, at: Vector3, limits: DistanceLimits): number {
  const found = surface.bvh.closestPointToPoint(at, hit, limits.floor, limits.cap);
  // The search skips boxes beyond the cap but may still return a triangle past
  // it from a box that reached inside; either way the reading is the cap.
  if (found === null || found.distance >= limits.cap)
    return isInside(surface, at) ? -limits.cap : limits.cap;
  if (found.distance <= limits.floor) return 0;
  offset.subVectors(at, found.point);
  surfaceNormal(surface, found.faceIndex, normal);
  const cosine = offset.dot(normal) / found.distance;
  // Off a triangle's interior the nearest point sits on an edge or corner the
  // triangle shares, and the offset may run along its face instead of across
  // it: a face of the old solid buried beside a new rib lies in the plane of
  // the face next to the rib. The normal only tells the side when the offset
  // runs along it; otherwise ray parity decides.
  if (Math.abs(cosine) < FACE_COSINE)
    return isInside(surface, at) ? -found.distance : found.distance;
  return cosine < 0 ? -found.distance : found.distance;
}

/** Above this, the offset runs along the face normal (within about 25°). */
const FACE_COSINE = 0.9;

const ray = new Ray();
// Skewed off the axes: a ray along an axis runs straight through the shared
// diagonal of an axis-aligned face and counts it twice.
const AXES = [
  new Vector3(1, 0.0137, 0.0071).normalize(),
  new Vector3(-0.0093, 1, 0.0119).normalize(),
  new Vector3(0.0061, -0.0107, 1).normalize(),
];

/** Ray parity in three directions; two of three decide, so one leak cannot. */
export function isInside(surface: MeshSurface, at: Vector3): boolean {
  let inside = 0;
  for (const axis of AXES) {
    ray.set(at, axis);
    if (surface.bvh.raycast(ray, DoubleSide).length % 2 === 1) inside += 1;
  }
  return inside >= 2;
}

/** Area of each triangle of a soup. */
export function triangleAreas(positions: Float32Array): Float32Array<ArrayBuffer> {
  const areas = new Float32Array(positions.length / 9);
  for (let triangle = 0; triangle < areas.length; triangle += 1) {
    const base = triangle * 9;
    edgeA.set(
      positions[base + 3] - positions[base],
      positions[base + 4] - positions[base + 1],
      positions[base + 5] - positions[base + 2],
    );
    edgeB.set(
      positions[base + 6] - positions[base],
      positions[base + 7] - positions[base + 1],
      positions[base + 8] - positions[base + 2],
    );
    areas[triangle] = edgeA.cross(edgeB).length() / 2;
  }
  return areas;
}

/**
 * Enclosed volume by the divergence theorem. Exact for a closed, consistently
 * wound mesh; the magnitude is reported, so an inside-out export still reads
 * its size.
 */
export function enclosedVolume(positions: Float32Array): number {
  let volume = 0;
  for (let base = 0; base < positions.length; base += 9) {
    const [ax, ay, az] = [positions[base], positions[base + 1], positions[base + 2]];
    const [bx, by, bz] = [positions[base + 3], positions[base + 4], positions[base + 5]];
    const [cx, cy, cz] = [positions[base + 6], positions[base + 7], positions[base + 8]];
    volume += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx);
  }
  return Math.abs(volume / 6);
}

/** The box a soup spans. */
export function soupBounds(positions: Float32Array): MeshBounds {
  const lower = [Infinity, Infinity, Infinity];
  const upper = [-Infinity, -Infinity, -Infinity];
  for (let index = 0; index < positions.length; index += 1) {
    const axis = index % 3;
    if (positions[index] < lower[axis]) lower[axis] = positions[index];
    if (positions[index] > upper[axis]) upper[axis] = positions[index];
  }
  return { min: [lower[0], lower[1], lower[2]], max: [upper[0], upper[1], upper[2]] };
}

/** The diagonal of a soup's bounding box. */
export function boundsDiagonal(positions: Float32Array): number {
  const { min, max } = soupBounds(positions);
  return Math.hypot(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
}
