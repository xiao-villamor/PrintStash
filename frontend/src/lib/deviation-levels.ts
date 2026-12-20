/**
 * What one mesh's readings amount to at every tolerance a person can choose,
 * worked out once where they are measured.
 *
 * The tolerances are a short closed list, so a worker reads them all in one
 * pass over the readings. Choosing another tolerance on the page then looks
 * an entry up: it never walks the mesh again.
 */

/** Tolerances a person can choose, in millimetres, smallest first. */
export const DEVIATION_TOLERANCES = [0.02, 0.05, 0.1, 0.2, 0.5, 1] as const;
export type DeviationTolerance = (typeof DEVIATION_TOLERANCES)[number];

export function isDeviationTolerance(value: number): value is DeviationTolerance {
  return DEVIATION_TOLERANCES.some((tolerance) => tolerance === value);
}

/** What one mesh reads at one tolerance. */
export interface DeviationLevel {
  /** Area of the triangles with any corner further than the tolerance. */
  changedArea: number;
  /** End of the colour scale, in millimetres. */
  range: number;
  /** Corners at the start of `MeshReadings.outside` whose triangles stand outside the other mesh beyond the tolerance. */
  outsideCorners: number;
}

export interface DeviationReading {
  furthestOutside: number;
  furthestInside: number;
  levels: DeviationLevel[];
  /** See `MeshReadings.outside`. */
  outside: Uint32Array<ArrayBuffer>;
}

/**
 * Reads `distances`, one per corner, against every tolerance. `areas` holds
 * one entry per triangle. A triangle counts as changed when any corner is
 * further than the tolerance either way, and as outside when any corner
 * stands further than the tolerance outside the other mesh.
 */
export function readDeviations(distances: Float32Array, areas: Float32Array): DeviationReading {
  const tolerances = DEVIATION_TOLERANCES;
  const triangles = areas.length;
  if (distances.length !== triangles * 3) throw new Error("deviation_readings_mismatched");
  const changedArea = new Float64Array(tolerances.length);
  // How many tolerances each triangle stands outside of, and how many triangles share each count.
  const outsideClass = new Uint8Array(triangles);
  const perClass = new Uint32Array(tolerances.length + 1);
  let furthestOutside = 0;
  let furthestInside = 0;
  for (let triangle = 0; triangle < triangles; triangle += 1) {
    const base = triangle * 3;
    let far = 0;
    let out = -Infinity;
    for (let corner = base; corner < base + 3; corner += 1) {
      const value = distances[corner];
      if (value > furthestOutside) furthestOutside = value;
      else if (-value > furthestInside) furthestInside = -value;
      const size = value < 0 ? -value : value;
      if (size > far) far = size;
      if (value > out) out = value;
    }
    for (let level = 0; level < tolerances.length && far > tolerances[level]; level += 1)
      changedArea[level] += areas[triangle];
    let outsideOf = 0;
    while (outsideOf < tolerances.length && out > tolerances[outsideOf]) outsideOf += 1;
    outsideClass[triangle] = outsideOf;
    perClass[outsideOf] += 1;
  }
  // Furthest class first, so each tolerance's triangles are a prefix.
  const start = new Uint32Array(tolerances.length + 1);
  let placed = 0;
  for (let outsideOf = tolerances.length; outsideOf >= 1; outsideOf -= 1) {
    start[outsideOf] = placed;
    placed += perClass[outsideOf];
  }
  const outside = new Uint32Array(placed * 3);
  for (let triangle = 0; triangle < triangles; triangle += 1) {
    const outsideOf = outsideClass[triangle];
    if (outsideOf === 0) continue;
    const at = start[outsideOf] * 3;
    start[outsideOf] += 1;
    outside[at] = triangle * 3;
    outside[at + 1] = triangle * 3 + 1;
    outside[at + 2] = triangle * 3 + 2;
  }
  const ranges = deviationRanges(distances);
  let outsideTriangles = placed;
  const levels = tolerances.map((_, level) => {
    // Triangles outside this tolerance stand outside every larger one too.
    if (level > 0) outsideTriangles -= perClass[level];
    return {
      changedArea: changedArea[level],
      range: ranges[level],
      outsideCorners: outsideTriangles * 3,
    };
  });
  return { furthestOutside, furthestInside, levels, outside };
}

const NICE_STEPS = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8];

/** The smallest round step (1, 1.5, 2, 2.5, 3, 4, 5, 6 or 8 times a power of ten) at or above `value`. */
export function niceCeiling(value: number): number {
  if (!(value > 0)) return 0;
  const power = 10 ** Math.floor(Math.log10(value));
  for (const step of NICE_STEPS) if (step * power >= value * (1 - 1e-9)) return step * power;
  return 10 * power;
}

const RANGE_SAMPLES = 100_000;

/**
 * The end of the colour scale at each tolerance: the 98th percentile of the
 * readings beyond it, rounded up, so one stray point does not wash out the
 * map. Always at least twice the tolerance, so the scale has room to show a
 * gradient.
 */
export function deviationRanges(distances: Float32Array): number[] {
  const tolerances = DEVIATION_TOLERANCES;
  const stride = Math.max(1, Math.floor(distances.length / RANGE_SAMPLES));
  const sizes: number[] = [];
  for (let index = 0; index < distances.length; index += stride) {
    const size = Math.abs(distances[index]);
    if (size > tolerances[0]) sizes.push(size);
  }
  const sorted = Float32Array.from(sizes).sort();
  return tolerances.map((tolerance) => {
    let first = 0;
    let last = sorted.length;
    while (first < last) {
      const middle = (first + last) >>> 1;
      if (sorted[middle] > tolerance) last = middle;
      else first = middle + 1;
    }
    const beyond = sorted.length - first;
    if (beyond === 0) return niceCeiling(tolerance * 4);
    const percentile = sorted[first + Math.min(beyond - 1, Math.floor(beyond * 0.98))];
    return niceCeiling(Math.max(percentile, tolerance * 2));
  });
}
