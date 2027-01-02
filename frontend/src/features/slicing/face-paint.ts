import { BufferAttribute, Color, DynamicDrawUsage } from "three";
import type { ColorRange, SupportRange } from "@/types/slicing";
import { maxPaintRanges } from "./part-options";
import type { Piece } from "./placement";
import type { EditPlate } from "./plate-state";

export type PaintLayer = "supports" | "colors";
export interface Brush {
  layer: PaintLayer;
  ink: number;
  diameter: number;
}

export interface PaintColors {
  base: string;
  slots: string[];
  enforce: string;
  block: string;
}

function pack(mask: Uint8Array, layer: PaintLayer): EditPlate {
  const colors: ColorRange[] = [];
  const supports: SupportRange[] = [];
  for (let first = 0; first < mask.length;) {
    const value = mask[first];
    if (!value) {
      first++;
      continue;
    }
    if (colors.length + supports.length >= maxPaintRanges) return { kind: "paintLimit" };
    let last = first;
    while (last + 1 < mask.length && mask[last + 1] === value) last++;
    if (layer === "colors") colors.push({ first, last, filament: value });
    else supports.push({ first, last, mode: value === 1 ? "enforce" : "block" });
    first = last + 1;
  }
  return { kind: "object", changes: layer === "colors" ? { colors } : { supports } };
}

function triangleBytes(hex: string) {
  const { r, g, b } = new Color(hex);
  return new Uint8Array([r, g, b, r, g, b, r, g, b].map((channel) => Math.round(channel * 255)));
}

export function paintLayer(piece: Piece, tones: PaintColors, active: PaintLayer | null) {
  const count = piece.source.positions.length / 9;
  const slots = [triangleBytes(tones.base), ...tones.slots.map(triangleBytes)];
  const markers = [null, triangleBytes(tones.enforce), triangleBytes(tones.block)];
  const colors = new Uint8Array(count);
  const supports = new Uint8Array(count);
  for (const { first, last, filament } of piece.pose.colors ?? [])
    colors.fill(filament, first, last + 1);
  if (active !== "colors") {
    for (const { first, last, mode } of piece.pose.supports ?? [])
      supports.fill(mode === "enforce" ? 1 : 2, first, last + 1);
  }
  const bytes = new Uint8Array(count * 9);
  const attribute = new BufferAttribute(bytes, 3, true).setUsage(DynamicDrawUsage);
  const base = slots[piece.pose.filament ?? 1] ?? slots[0];
  function write(index: number) {
    const color = markers[supports[index]] ?? (colors[index] ? slots[colors[index]] : base);
    bytes.set(color ?? base, index * 9);
  }
  for (let i = 0; i < count; i++) write(i);
  function begin(ink: number) {
    if (!active) throw new RangeError("slicing_invalid_plate");
    const layer = active;
    const mask = layer === "colors" ? colors : supports;
    const previous = mask.slice();
    let changed = false;
    let failed = false;
    function apply(faces: Iterable<number> | null, erase: boolean) {
      if (!faces) {
        failed = true;
        return;
      }
      if (failed) return;
      const next = erase ? 0 : ink;
      let first = count;
      let last = -1;
      for (const index of faces) {
        if (mask[index] === next) continue;
        mask[index] = next;
        write(index);
        first = Math.min(first, index);
        last = Math.max(last, index);
      }
      if (first <= last) {
        attribute.addUpdateRange(first * 9, (last - first + 1) * 9);
        attribute.needsUpdate = true;
        changed = true;
      }
    }
    function cancel() {
      if (!changed) return;
      mask.set(previous);
      for (let i = 0; i < count; i++) write(i);
      attribute.clearUpdateRanges();
      attribute.needsUpdate = true;
      changed = false;
    }
    function finish(): EditPlate | null {
      if (!failed && (!changed || mask.every((value, i) => value === previous[i]))) return null;
      const result = failed ? { kind: "paintLimit" as const } : pack(mask, layer);
      if (result.kind === "paintLimit") cancel();
      return result;
    }
    return { apply, finish, cancel };
  }
  return { attribute, begin };
}
