import type { FleetSummary } from "@/types";

export type FleetPrinterRow = FleetSummary["printers"][number];
export type FleetLoadedSlot = NonNullable<FleetPrinterRow["loaded_material_slots"]>[number];

export function loadedFeeds(row: FleetPrinterRow | undefined): FleetLoadedSlot[] {
  if (!row) return [];
  // Older servers publish only the display label for each loaded slot.
  return (
    row.loaded_material_slots ??
    row.loaded_slots.map((label, index) => ({
      slot_key: String(index),
      label,
      material_type: null,
      material_brand: null,
      spool_filament_id: null,
      color_hex: null,
      spool_id: null,
      spool_name: null,
      remain_percent: null,
    }))
  );
}

export function hasSupplies(row: FleetPrinterRow | undefined): boolean {
  return Boolean(
    row && (row.nozzle_diameter_mm != null || loadedFeeds(row).length > 0 || row.power),
  );
}
