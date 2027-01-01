import { formatNumber, parseDecimalInput } from "@/lib/format";
import { uiText } from "@/lib/locale";
import type { Spool, SpoolReadingKind } from "@/types/inventory";

const MILLIGRAMS = 1000;

export const MAX_GRAMS = 1_000_000;

export type WeightInput = { grams: number } | { problem: "number" | "precision" };

/** Reads a weight as typed, with either decimal separator and an optional sign. */
export function readWeight(text: string): WeightInput {
  const [, sign, digits] = /^\s*([+\-−]?)(.*)$/s.exec(text) ?? [];
  const value = parseDecimalInput(digits ?? "");
  if (value === null) return { problem: "number" };
  const milligrams = Math.round(value * MILLIGRAMS);
  if (Math.abs(value * MILLIGRAMS - milligrams) > 1e-4) return { problem: "precision" };
  const grams = milligrams / MILLIGRAMS;
  return { grams: sign && sign !== "+" && grams !== 0 ? -grams : grams };
}

/** Add weights in milligrams, as the server keeps them. */
function sum(a: number, b: number): number {
  return (Math.round(a * MILLIGRAMS) + Math.round(b * MILLIGRAMS)) / MILLIGRAMS;
}

export function weightChange(from: number, to: number): number {
  return sum(to, -from);
}

/** What the spool holds once this reading is saved. */
export function balanceAfter(
  spool: Pick<Spool, "remaining_g" | "tare_g">,
  kind: SpoolReadingKind,
  grams: number,
): number {
  switch (kind) {
    case "net":
      return grams;
    case "adjust":
      return sum(spool.remaining_g, grams);
    case "gross":
      if (spool.tare_g === null) throw new Error("spool_tare_unknown");
      return sum(grams, -spool.tare_g);
  }
}

export function gramsText(grams: number, { signed = false }: { signed?: boolean } = {}): string {
  return uiText("materials.grams", {
    weight: formatNumber(grams, {
      maximumFractionDigits: 3,
      signDisplay: signed ? "exceptZero" : "auto",
    }),
  });
}
