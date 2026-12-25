import type { DeviationTolerance } from "./deviation-levels";
import type { MeasuredMesh, MeshReadings } from "./measured-mesh";

export interface MeasuredPair {
  reference: MeasuredMesh;
  compare: MeasuredMesh;
  cap: number;
}

export interface MeshDeviations {
  compare: MeshReadings;
  reference: MeshReadings;
}

export interface DeviationSummary {
  changedFraction: number;
  maxAdded: number;
  maxRemoved: number;
  addedBeyond: boolean;
  removedBeyond: boolean;
  referenceVolume: number;
  compareVolume: number;
  range: number;
}

export function summarizeDeviation(
  pair: MeasuredPair,
  deviations: MeshDeviations,
  tolerance: DeviationTolerance,
): DeviationSummary {
  const forward = deviations.compare;
  const backward = deviations.reference;
  const maxAdded = Math.max(forward.furthestOutside, backward.furthestInside, 0);
  const maxRemoved = Math.max(forward.furthestInside, backward.furthestOutside, 0);
  const beyond = pair.cap * 0.999;
  const changed = forward.at(tolerance).changedArea + backward.at(tolerance).changedArea;
  const total = pair.compare.area + pair.reference.area;
  return {
    changedFraction: total > 0 ? changed / total : 0,
    maxAdded,
    maxRemoved,
    addedBeyond: maxAdded >= beyond,
    removedBeyond: maxRemoved >= beyond,
    referenceVolume: pair.reference.volume,
    compareVolume: pair.compare.volume,
    range: forward.at(tolerance).range,
  };
}

export type Rgb = readonly [number, number, number];

/**
 * A `#rrggbb` colour as linear channels, 0–1: the scale mixes its colours in
 * linear light, as the shader lights them.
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

/** Texels of the colour scale: fine enough for the smallest tolerance on a broad range. */
export const RAMP_TEXELS = 4096;

/**
 * The colour scale as RGBA bytes, written into `target`, read across from
 * −`range` to +`range` millimetres. The map looks each corner's distance up
 * here, so a new tolerance rewrites these texels and nothing else. A texel
 * any part of which lies within the tolerance reads unchanged, so an exact
 * match never takes a colour however broad the range. `mirrored` reads the
 * scale the other way round, for the reference seen from the new version.
 * The colours mix in linear light and are stored sRGB-encoded, as an sRGB
 * texture the GPU decodes on reading; four bytes, not three, since WebGPU has
 * no three-byte texture format.
 */
export function deviationRamp(
  tolerance: number,
  range: number,
  palette: DeviationPalette,
  mirrored: boolean,
  target: Uint8Array = new Uint8Array(RAMP_TEXELS * 4),
): Uint8Array {
  const texels = target.length / 4;
  const width = (2 * range) / texels;
  for (let texel = 0; texel < texels; texel += 1) {
    const low = -range + texel * width;
    const high = low + width;
    const middle = (low + high) / 2;
    const color =
      low <= tolerance && high >= -tolerance
        ? palette.same
        : deviationColor(mirrored ? -middle : middle, tolerance, range, palette);
    const at = texel * 4;
    target[at] = srgbByte(color[0]);
    target[at + 1] = srgbByte(color[1]);
    target[at + 2] = srgbByte(color[2]);
    target[at + 3] = 255;
  }
  return target;
}

function srgbByte(linear: number): number {
  const encoded = linear <= 0.0031308 ? linear * 12.92 : 1.055 * linear ** (1 / 2.4) - 0.055;
  return encoded * 255 + 0.5;
}
