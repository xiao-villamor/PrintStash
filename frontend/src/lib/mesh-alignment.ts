/**
 * The rigid placement that lays one mesh onto another.
 *
 * Design files usually keep their coordinates between versions, so the
 * deviation map measures them where they stand. A version re-exported around
 * another origin, or turned to print on another face, measures as changed
 * everywhere; aligning it first shows what changed in the design itself.
 *
 * The search is point-to-plane ICP. It starts from the original placement,
 * from the 24 quarter-turn orientations about the area centroids, and from
 * turns about each axis in 10° steps, the way a part is turned on the bed.
 * That step divides neither a quarter turn nor the usual tooth or rib
 * counts, so no start sits exactly halfway between two fits of a symmetric
 * part, where every pull cancels.
 *
 * The coarse pass uses every match: a gear half a tooth out matches on its
 * faces, hub and bore, and only its flanks pull it round. The best few are
 * then refined leaving out the worst fifth of the matches at every step, so
 * a feature that really changed does not drag the rest of the part out of
 * place. Among fits equally good, the one turning least wins: the original
 * placement when it fits, so a symmetric part is never turned for nothing,
 * and otherwise the smallest of a symmetric part's equivalent turns. Scale
 * is never changed: a part printed at another size is a change in the design.
 */
import { Matrix4, Vector3 } from "three";
import { surfaceNormal, type MeshSurface } from "./mesh-deviation";

export interface MeshAlignment {
  /** Column-major 4×4, taking the moving mesh into the surface's frame. */
  matrix: number[];
  /** Root mean square of the kept matches after alignment, in mesh units. */
  residual: number;
}

/** Share of the matches each refining step keeps, nearest first. */
const TRIM = 0.8;
const BED_TURN_STEP = Math.PI / 18;
/**
 * Fits this close are equally good: within a share of the best residual plus
 * millimetres, so two near-perfect fits tie however small both are. The
 * earlier passes stop short of converging, so they allow more.
 */
const SCREEN_TIE = { relative: 0.25, absolute: 0.05 };
const COARSE_TIE = { relative: 0.1, absolute: 0.01 };
const FINAL_TIE = { relative: 0.005, absolute: 1e-4 };
const SCREEN_SAMPLES = 150;
const SCREEN_STEPS = 4;
/** Starts that survive the screen into the coarse pass. */
const SCREENED = 6;
const COARSE_SAMPLES = 600;
const FINE_SAMPLES = 2_500;
const COARSE_STEPS = 8;
const FINE_STEPS = 40;
const SHORTLIST = 3;

export function alignMesh(surface: MeshSurface, moving: Float32Array): MeshAlignment {
  const screen = samplePoints(moving, SCREEN_SAMPLES, 3);
  const coarse = samplePoints(moving, COARSE_SAMPLES, 1);
  const fine = samplePoints(moving, FINE_SAMPLES, 2);
  const from = areaCentroid(moving);
  const to = areaCentroid(surface.positions);
  const about = (turn: Matrix4) =>
    new Matrix4()
      .makeTranslation(to.x, to.y, to.z)
      .multiply(turn)
      .multiply(new Matrix4().makeTranslation(-from.x, -from.y, -from.z));
  const starts = [new Matrix4(), ...quarterTurns().map(about), ...bedTurns().map(about)];
  const screened = withOriginal(
    rank(
      starts.map((start, order) => ({
        order,
        ...refine(surface, screen, start, SCREEN_STEPS, 1),
      })),
      SCREEN_TIE,
    ),
    SCREENED,
  );
  const ranked = rank(
    screened.map((candidate) => ({
      order: candidate.order,
      ...refine(surface, coarse, candidate.matrix, COARSE_STEPS, 1),
    })),
    COARSE_TIE,
  );
  const refined = withOriginal(ranked, SHORTLIST).map((candidate) => ({
    order: candidate.order,
    ...refine(surface, fine, candidate.matrix, FINE_STEPS, TRIM),
  }));
  const [chosen] = rank(refined, FINAL_TIE);
  return { matrix: chosen.matrix.toArray(), residual: chosen.residual };
}

/** All 24 rotations that map the axes onto the axes. */
export function quarterTurns(): Matrix4[] {
  const turns: Matrix4[] = [];
  const permutations = [
    [0, 1, 2],
    [0, 2, 1],
    [1, 0, 2],
    [1, 2, 0],
    [2, 0, 1],
    [2, 1, 0],
  ];
  for (const permutation of permutations) {
    for (let signs = 0; signs < 8; signs += 1) {
      // Row-major entries; row r has its one ±1 in column permutation[r].
      const entries = Array.from({ length: 16 }, () => 0);
      entries[15] = 1;
      for (let row = 0; row < 3; row += 1)
        entries[row * 4 + permutation[row]] = signs & (1 << row) ? -1 : 1;
      const matrix = new Matrix4().fromArray(entries).transpose();
      if (matrix.determinant() > 0) turns.push(matrix);
    }
  }
  return turns;
}

/** How far a placement turns, in radians. */
function turnAngle(matrix: Matrix4): number {
  const m = matrix.elements;
  return Math.acos(Math.min(1, Math.max(-1, (m[0] + m[5] + m[10] - 1) / 2)));
}

interface Candidate extends Fit {
  /** 0 for the original placement. */
  order: number;
}

function byResidual(a: Candidate, b: Candidate): number {
  return a.residual - b.residual || a.order - b.order;
}

/**
 * Best fit first, except that fits tied with the best come in order of how
 * little they turn: the least turn reads as the intended one, and the
 * original placement, turned by nothing, wins its ties.
 */
function rank(candidates: Candidate[], tie: { relative: number; absolute: number }): Candidate[] {
  const sorted = [...candidates].sort(byResidual);
  const limit = sorted[0].residual * (1 + tie.relative) + tie.absolute;
  const turns = new Map(sorted.map((candidate) => [candidate, turnAngle(candidate.matrix)]));
  const tied = sorted
    .filter((candidate) => candidate.residual <= limit)
    .sort((a, b) => turns.get(a)! - turns.get(b)! || a.order - b.order);
  return [...tied, ...sorted.filter((candidate) => candidate.residual > limit)];
}

/** The best `count` of a ranking, with the original placement always among them. */
function withOriginal(ranked: Candidate[], count: number): Candidate[] {
  const best = ranked.slice(0, count);
  if (!best.some((candidate) => candidate.order === 0))
    best.push(ranked.find((candidate) => candidate.order === 0)!);
  return best;
}

/** Turns about each axis in steps of 10°, leaving out the quarter turns. */
export function bedTurns(): Matrix4[] {
  const turns: Matrix4[] = [];
  const steps = Math.round((2 * Math.PI) / BED_TURN_STEP);
  for (const axis of [new Vector3(1, 0, 0), new Vector3(0, 1, 0), new Vector3(0, 0, 1)])
    for (let step = 1; step < steps; step += 1)
      if (step % (steps / 4) !== 0)
        turns.push(new Matrix4().makeRotationAxis(axis, step * BED_TURN_STEP));
  return turns;
}

const moved = new Vector3();
const normal = new Vector3();
const offset = new Vector3();
const arm = new Vector3();
const torque = new Vector3();
const hit = { point: new Vector3(), distance: 0, faceIndex: 0 };

interface Match {
  at: Vector3;
  normal: Vector3;
  residual: number;
  distance: number;
}

function matches(surface: MeshSurface, samples: Float32Array, matrix: Matrix4): Match[] {
  const found: Match[] = [];
  for (let index = 0; index < samples.length; index += 3) {
    moved.fromArray(samples, index).applyMatrix4(matrix);
    const closest = surface.bvh.closestPointToPoint(moved, hit);
    if (closest === null) continue;
    surfaceNormal(surface, closest.faceIndex, normal);
    offset.subVectors(moved, closest.point);
    found.push({
      at: moved.clone(),
      normal: normal.clone(),
      residual: offset.dot(normal),
      distance: closest.distance,
    });
  }
  return found;
}

function kept(found: Match[], trim: number): Match[] {
  if (found.length === 0 || trim >= 1) return found;
  const sorted = found.map((match) => match.distance).sort((a, b) => a - b);
  const limit = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * trim))];
  return found.filter((match) => match.distance <= limit);
}

function rms(found: Match[]): number {
  if (found.length === 0) return Infinity;
  return Math.sqrt(found.reduce((sum, match) => sum + match.distance ** 2, 0) / found.length);
}

interface Fit {
  matrix: Matrix4;
  residual: number;
}

function refine(
  surface: MeshSurface,
  samples: Float32Array,
  start: Matrix4,
  steps: number,
  trim: number,
): Fit {
  const matrix = start.clone();
  for (let step = 0; step < steps; step += 1) {
    const used = kept(matches(surface, samples, matrix), trim);
    const update = pointToPlaneStep(used);
    if (update === null) break;
    matrix.premultiply(update.matrix);
    if (update.angle < 1e-7 && update.shift < 1e-6) break;
  }
  return { matrix, residual: rms(kept(matches(surface, samples, matrix), trim)) };
}

/**
 * One linearised point-to-plane step about the matches' centroid, where the
 * rotation and translation are least coupled.
 */
function pointToPlaneStep(used: Match[]): { matrix: Matrix4; angle: number; shift: number } | null {
  if (used.length < 6) return null;
  const center = new Vector3();
  for (const match of used) center.add(match.at);
  center.divideScalar(used.length);
  const system = Array.from({ length: 6 }, () => Array.from({ length: 7 }, () => 0));
  for (const match of used) {
    arm.subVectors(match.at, center);
    torque.crossVectors(arm, match.normal);
    const row = [torque.x, torque.y, torque.z, match.normal.x, match.normal.y, match.normal.z];
    for (let i = 0; i < 6; i += 1) {
      for (let j = 0; j < 6; j += 1) system[i][j] += row[i] * row[j];
      system[i][6] -= row[i] * match.residual;
    }
  }
  const trace = system.reduce((sum, row, index) => sum + row[index], 0);
  for (let i = 0; i < 6; i += 1) system[i][i] += trace * 1e-9 + 1e-12;
  const solution = solve(system);
  if (solution === null) return null;
  const rotation = new Vector3(solution[0], solution[1], solution[2]);
  const shift = new Vector3(solution[3], solution[4], solution[5]);
  const angle = rotation.length();
  const turn =
    angle > 0
      ? new Matrix4().makeRotationAxis(rotation.clone().divideScalar(angle), angle)
      : new Matrix4();
  // x' = R(x - c) + c + t
  const matrix = new Matrix4()
    .makeTranslation(center.x + shift.x, center.y + shift.y, center.z + shift.z)
    .multiply(turn)
    .multiply(new Matrix4().makeTranslation(-center.x, -center.y, -center.z));
  return { matrix, angle, shift: shift.length() };
}

/** Gaussian elimination with partial pivoting on an augmented n×(n+1) system. */
export function solve(system: number[][]): number[] | null {
  const size = system.length;
  const rows = system.map((row) => [...row]);
  for (let column = 0; column < size; column += 1) {
    let pivot = column;
    for (let row = column + 1; row < size; row += 1)
      if (Math.abs(rows[row][column]) > Math.abs(rows[pivot][column])) pivot = row;
    if (Math.abs(rows[pivot][column]) < 1e-18) return null;
    [rows[column], rows[pivot]] = [rows[pivot], rows[column]];
    for (let row = column + 1; row < size; row += 1) {
      const factor = rows[row][column] / rows[column][column];
      for (let k = column; k <= size; k += 1) rows[row][k] -= factor * rows[column][k];
    }
  }
  const solution = Array.from({ length: size }, () => 0);
  for (let row = size - 1; row >= 0; row -= 1) {
    let value = rows[row][size];
    for (let k = row + 1; k < size; k += 1) value -= rows[row][k] * solution[k];
    solution[row] = value / rows[row][row];
  }
  return solution.every(Number.isFinite) ? solution : null;
}

/** The area-weighted centroid of a soup's surface. */
export function areaCentroid(positions: Float32Array): Vector3 {
  const centroid = new Vector3();
  let total = 0;
  for (let base = 0; base < positions.length; base += 9) {
    const area = triangleArea(positions, base);
    total += area;
    for (let corner = 0; corner < 9; corner += 3) {
      centroid.x += (positions[base + corner] * area) / 3;
      centroid.y += (positions[base + corner + 1] * area) / 3;
      centroid.z += (positions[base + corner + 2] * area) / 3;
    }
  }
  return total > 0 ? centroid.divideScalar(total) : centroid;
}

/**
 * `count` points spread over a soup's surface by area, the same ones for the
 * same mesh and seed.
 */
export function samplePoints(positions: Float32Array, count: number, seed: number): Float32Array {
  const triangles = positions.length / 9;
  const cumulative = new Float64Array(triangles);
  let total = 0;
  for (let triangle = 0; triangle < triangles; triangle += 1) {
    total += triangleArea(positions, triangle * 9);
    cumulative[triangle] = total;
  }
  const samples = new Float32Array(count * 3);
  if (total === 0) return new Float32Array(0);
  let state = seed >>> 0 || 1;
  const random = () => {
    // xorshift32: deterministic, fast and plenty for spreading samples.
    state ^= state << 13;
    state ^= state >>> 17;
    state ^= state << 5;
    return (state >>> 0) / 4_294_967_296;
  };
  for (let sample = 0; sample < count; sample += 1) {
    const target = random() * total;
    let low = 0;
    let high = triangles - 1;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (cumulative[middle] < target) low = middle + 1;
      else high = middle;
    }
    let u = random();
    let v = random();
    if (u + v > 1) {
      u = 1 - u;
      v = 1 - v;
    }
    const base = low * 9;
    for (let axis = 0; axis < 3; axis += 1) {
      const a = positions[base + axis];
      samples[sample * 3 + axis] =
        a + u * (positions[base + 3 + axis] - a) + v * (positions[base + 6 + axis] - a);
    }
  }
  return samples;
}

function triangleArea(positions: Float32Array, base: number): number {
  const abx = positions[base + 3] - positions[base];
  const aby = positions[base + 4] - positions[base + 1];
  const abz = positions[base + 5] - positions[base + 2];
  const acx = positions[base + 6] - positions[base];
  const acy = positions[base + 7] - positions[base + 1];
  const acz = positions[base + 8] - positions[base + 2];
  return Math.hypot(aby * acz - abz * acy, abz * acx - abx * acz, abx * acy - aby * acx) / 2;
}
