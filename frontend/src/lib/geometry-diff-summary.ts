/**
 * What the measured deviations mean at the tolerance a person chose.
 *
 * The workers measure once; everything here is cheap enough to run again on
 * every tolerance change, on the page. Distances are in the meshes' units,
 * millimetres for every Artifact the viewer reads.
 */
import type { MeshDeviations, PreparedMeshes } from "./geometry-diff-client";

export interface DeviationSummary {
  /** Share of both surfaces, by area, further apart than the tolerance. */
  changedFraction: number;
  /** Furthest the compare version reaches outside the reference. */
  maxAdded: number;
  /** Furthest the reference reaches outside the compare version. */
  maxRemoved: number;
  /** A maximum at the search cap is only known to be at least that. */
  addedBeyond: boolean;
  removedBeyond: boolean;
  referenceVolume: number;
  compareVolume: number;
}

export function summarizeDeviation(
  deviations: MeshDeviations,
  prepared: PreparedMeshes,
  tolerance: number,
): DeviationSummary {
  const forward = extremes(deviations.compare);
  const backward = extremes(deviations.reference);
  const maxAdded = Math.max(forward.outside, backward.inside, 0);
  const maxRemoved = Math.max(forward.inside, backward.outside, 0);
  const beyond = prepared.cap * 0.999;
  const changed =
    areaBeyond(deviations.compare, prepared.compareAreas, tolerance) +
    areaBeyond(deviations.reference, prepared.referenceAreas, tolerance);
  const total = sum(prepared.compareAreas) + sum(prepared.referenceAreas);
  return {
    changedFraction: total > 0 ? changed / total : 0,
    maxAdded,
    maxRemoved,
    addedBeyond: maxAdded >= beyond,
    removedBeyond: maxRemoved >= beyond,
    referenceVolume: prepared.referenceVolume,
    compareVolume: prepared.compareVolume,
  };
}

function extremes(distances: Float32Array) {
  let outside = 0;
  let inside = 0;
  for (const value of distances) {
    if (value > outside) outside = value;
    else if (-value > inside) inside = -value;
  }
  return { outside, inside };
}

function sum(values: Float32Array): number {
  let total = 0;
  for (const value of values) total += value;
  return total;
}

/** Area of the triangles with any corner further than `tolerance`. */
function areaBeyond(distances: Float32Array, areas: Float32Array, tolerance: number): number {
  let area = 0;
  for (let triangle = 0; triangle < areas.length; triangle += 1) {
    const base = triangle * 3;
    if (
      Math.abs(distances[base]) > tolerance ||
      Math.abs(distances[base + 1]) > tolerance ||
      Math.abs(distances[base + 2]) > tolerance
    )
      area += areas[triangle];
  }
  return area;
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
 * The end of the colour scale: the 98th percentile of the readings beyond the
 * tolerance, rounded up, so one stray point does not wash out the map. Always
 * at least twice the tolerance, so the scale has room to show a gradient.
 */
export function deviationRange(distances: Float32Array, tolerance: number): number {
  const stride = Math.max(1, Math.floor(distances.length / RANGE_SAMPLES));
  const beyond: number[] = [];
  for (let index = 0; index < distances.length; index += stride) {
    const size = Math.abs(distances[index]);
    if (size > tolerance) beyond.push(size);
  }
  if (beyond.length === 0) return niceCeiling(tolerance * 4);
  beyond.sort((a, b) => a - b);
  const percentile = beyond[Math.min(beyond.length - 1, Math.floor(beyond.length * 0.98))];
  return niceCeiling(Math.max(percentile, tolerance * 2));
}

export type Rgb = readonly [number, number, number];

/**
 * A `#rrggbb` colour as linear channels, 0–1. Vertex colours reach the shader
 * as linear light and leave it gamma-encoded, so sRGB bytes written as they
 * are would show far paler than the token they come from.
 */
export function linearRgb(hex: string): Rgb {
  const match = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i.exec(hex.trim());
  if (!match) throw new Error("deviation_colour_unreadable");
  const decode = (pair: string) => {
    const value = Number.parseInt(pair, 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  };
  return [decode(match[1]), decode(match[2]), decode(match[3])];
}

export interface DeviationPalette {
  same: Rgb;
  added: Rgb;
  removed: Rgb;
}

/** A reading just past the tolerance already shows this much of its colour. */
const FIRST_STEP = 0.35;

/**
 * The colour of one reading on the scale, channels 0–1: the unchanged colour
 * within the tolerance, then towards the added or removed colour, full at the
 * end of the range.
 */
export function deviationColor(
  value: number,
  tolerance: number,
  range: number,
  palette: DeviationPalette,
): Rgb {
  const size = Math.abs(value);
  if (size <= tolerance) return palette.same;
  const span = Math.max(range - tolerance, 1e-9);
  const weight = FIRST_STEP + (1 - FIRST_STEP) * Math.min(1, (size - tolerance) / span);
  const target = value > 0 ? palette.added : palette.removed;
  const mix = (channel: number) =>
    palette.same[channel] + (target[channel] - palette.same[channel]) * weight;
  return [mix(0), mix(1), mix(2)];
}

/**
 * Colours for every corner as normalized RGBA bytes, written into `target`
 * when given. Four bytes, not three: WebGPU has no three-byte vertex format. The same scale as `deviationColor`, unrolled: it runs over millions
 * of corners on every tolerance change.
 */
export function deviationColors(
  distances: Float32Array,
  tolerance: number,
  range: number,
  palette: DeviationPalette,
  target = new Uint8Array(distances.length * 4),
): Uint8Array {
  // A typed byte array truncates: half a step rounds to the nearest byte.
  const span = Math.max(range - tolerance, 1e-9);
  const [sr, sg, sb] = palette.same.map((channel) => channel * 255);
  const [ar, ag, ab] = palette.added.map((channel) => channel * 255);
  const [rr, rg, rb] = palette.removed.map((channel) => channel * 255);
  for (let corner = 0; corner < distances.length; corner += 1) {
    const value = distances[corner];
    const size = value < 0 ? -value : value;
    const at = corner * 4;
    target[at + 3] = 255;
    if (size <= tolerance) {
      target[at] = sr + 0.5;
      target[at + 1] = sg + 0.5;
      target[at + 2] = sb + 0.5;
      continue;
    }
    const weight = FIRST_STEP + (1 - FIRST_STEP) * Math.min(1, (size - tolerance) / span);
    const added = value > 0;
    target[at] = sr + ((added ? ar : rr) - sr) * weight + 0.5;
    target[at + 1] = sg + ((added ? ag : rg) - sg) * weight + 0.5;
    target[at + 2] = sb + ((added ? ab : rb) - sb) * weight + 0.5;
  }
  return target;
}

/**
 * The reference triangles the compare version no longer covers: any corner
 * outside the compare surface by more than the tolerance.
 */
export function removedTriangles(
  positions: Float32Array,
  distances: Float32Array,
  tolerance: number,
): Float32Array<ArrayBuffer> {
  const triangles = positions.length / 9;
  let kept = 0;
  const keep = new Uint8Array(triangles);
  for (let triangle = 0; triangle < triangles; triangle += 1) {
    const base = triangle * 3;
    if (
      distances[base] > tolerance ||
      distances[base + 1] > tolerance ||
      distances[base + 2] > tolerance
    ) {
      keep[triangle] = 1;
      kept += 1;
    }
  }
  const removed = new Float32Array(kept * 9);
  let at = 0;
  for (let triangle = 0; triangle < triangles; triangle += 1) {
    if (!keep[triangle]) continue;
    removed.set(positions.subarray(triangle * 9, triangle * 9 + 9), at);
    at += 9;
  }
  return removed;
}
