import type { MaterialSlotRead } from "@/types";

export interface FilamentNeed {
  toolIndex: number;
  materialType: string | null;
  colorHex: string | null;
  weightG: number | null;
}

export type LoadedFilament = "reported" | "other-color" | "missing" | "unconfirmed";

function normalize(value: string | null): string {
  return value?.trim().toLowerCase() ?? "";
}

const EVIDENCE: ReadonlySet<MaterialSlotRead["source"]> = new Set(["manual", "bambu_ams"]);

function isEvidence(slot: MaterialSlotRead): boolean {
  return !slot.stale && EVIDENCE.has(slot.source);
}

function reportsMaterial(slot: MaterialSlotRead): boolean {
  return isEvidence(slot) && slot.state === "loaded" && normalize(slot.material_type) !== "";
}

function confirmedEmpty(slot: MaterialSlotRead): boolean {
  return isEvidence(slot) && slot.state === "empty";
}

/** `null` when there is nothing to compare: no declared material, or no slots. */
export function loadedFilament(
  need: Pick<FilamentNeed, "toolIndex" | "materialType" | "colorHex">,
  slots: readonly MaterialSlotRead[],
): LoadedFilament | null {
  const material = normalize(need.materialType);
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
    const differs =
      color !== "" &&
      matching.every((slot) => slot.color_hex !== null && normalize(slot.color_hex) !== color);
    return differs ? "other-color" : "reported";
  }

  const known = candidates.some(reportsMaterial);
  const allEmpty = candidates.length > 0 && candidates.every(confirmedEmpty);
  return known || allEmpty ? "missing" : "unconfirmed";
}
