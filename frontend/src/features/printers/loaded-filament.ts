/**
 * What the printer's slots say about one filament a print needs.
 *
 * This is a reading aid. It never picks a slot, and an uncertain report stays
 * uncertain. The backend's `feed_fit.py` owns the verdict that can hold a
 * print; its two rules are mirrored here so both read alike: material ignores
 * case and outer spaces, and on a printer with several fed tools a filament can
 * only come from its own tool.
 */
import type { MaterialSlotRead } from "@/types";

export interface FilamentNeed {
  toolIndex: number;
  materialType: string | null;
  colorHex: string | null;
  weightG: number | null;
}

export type LoadedFilament =
  | "reported"
  | "other-color"
  /** No slot reports the material. */
  | "missing"
  | "unconfirmed";

function normalize(value: string | null): string {
  return value?.trim().toLowerCase() ?? "";
}

function reportsMaterial(slot: MaterialSlotRead): boolean {
  return !slot.stale && slot.state === "loaded" && normalize(slot.material_type) !== "";
}

function confirmedEmpty(slot: MaterialSlotRead): boolean {
  return !slot.stale && slot.state === "empty";
}

/** `null` when there is nothing to compare: no declared material, or no slots. */
export function loadedFilament(
  need: Pick<FilamentNeed, "toolIndex" | "materialType" | "colorHex">,
  slots: readonly MaterialSlotRead[],
): LoadedFilament | null {
  const material = normalize(need.materialType);
  // An active-spool reference proves neither a slot nor its contents.
  const feeds = slots.filter((slot) => slot.source !== "moonraker_spoolman");
  if (!material || feeds.length === 0) return null;

  const fedTools = new Set(
    feeds.flatMap((slot) => (reportsMaterial(slot) && slot.tool_key ? [slot.tool_key] : [])),
  );
  const candidates =
    fedTools.size > 1 ? feeds.filter((slot) => slot.tool_key === `tool${need.toolIndex}`) : feeds;

  const matching = candidates.filter(
    (slot) => reportsMaterial(slot) && normalize(slot.material_type) === material,
  );
  if (matching.length > 0) {
    const color = normalize(need.colorHex);
    // An unreported color on either side proves no difference.
    const differs =
      color !== "" &&
      matching.every((slot) => slot.color_hex !== null && normalize(slot.color_hex) !== color);
    return differs ? "other-color" : "reported";
  }

  const known = candidates.some(reportsMaterial);
  const allEmpty = candidates.length > 0 && candidates.every(confirmedEmpty);
  return known || allEmpty ? "missing" : "unconfirmed";
}
