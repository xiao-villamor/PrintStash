import type { ColorRange, ObjectOptions, Pose, SupportRange } from "@/types/slicing";
import type { Piece } from "./placement";

export const maxPaintRanges = 4096;
export const maxModifiers = 8;
export const maxFilaments = 4;

function validRanges(ranges: (ColorRange | SupportRange)[], faces: number) {
  if (ranges.length > maxPaintRanges) return false;
  let previous = -1;
  for (const range of ranges) {
    const { first, last } = range;
    if (
      !Number.isInteger(first) ||
      !Number.isInteger(last) ||
      first <= previous ||
      last < first ||
      last >= faces
    )
      return false;
    if ("filament" in range && !validSlot(range.filament)) return false;
    if ("mode" in range && range.mode !== "enforce" && range.mode !== "block") return false;
    previous = last;
  }
  return true;
}

function validSlot(slot: number) {
  return Number.isInteger(slot) && slot >= 1 && slot <= maxFilaments;
}

export function validOptions(pose: ObjectOptions, faces: number) {
  return (
    validSlot(pose.filament ?? 1) &&
    (pose.modifiers?.length ?? 0) <= maxModifiers &&
    validRanges(pose.colors ?? [], faces) &&
    validRanges(pose.supports ?? [], faces)
  );
}

export function transformPose(current: Pose, { x, y, rx, ry, rz, scale }: Pose): Pose {
  return { ...current, x, y, rx, ry, rz, scale };
}

export function changeOptions(current: Pose, changes: ObjectOptions): Pose {
  const { x, y, rx, ry, rz, scale } = current;
  const { filament, overrides, colors, supports, modifiers } = { ...current, ...changes };
  const next: Pose = { x, y, rx, ry, rz, scale };
  if (filament !== undefined && filament !== 1) next.filament = filament;
  if (overrides && Object.keys(overrides).length) next.overrides = overrides;
  if (colors?.length) next.colors = colors;
  if (supports?.length) next.supports = supports;
  if (modifiers?.length) next.modifiers = modifiers;
  return next;
}

export function fitsPalette(items: Piece[], count: number) {
  const last = Math.max(1, count);
  return items.every(
    ({ pose }) =>
      (pose.filament ?? 1) <= last &&
      !pose.colors?.some((range) => range.filament > last || !count),
  );
}
