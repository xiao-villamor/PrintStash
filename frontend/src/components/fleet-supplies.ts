import type { FleetSummary } from "@/types";

export type FleetPrinterRow = FleetSummary["printers"][number];
export type FleetLoadedSlot = NonNullable<FleetPrinterRow["loaded_material_slots"]>[number];

function feedKnownByLabelOnly(label: string, index: number): FleetLoadedSlot {
  return {
    slot_key: String(index),
    label,
    material_type: null,
    material_brand: null,
    spool_filament_id: null,
    color_hex: null,
    spool_id: null,
    spool_name: null,
    remain_percent: null,
  };
}

export function loadedFeeds(row: FleetPrinterRow | undefined): FleetLoadedSlot[] {
  if (!row) return [];
  return row.loaded_material_slots ?? row.loaded_slots.map(feedKnownByLabelOnly);
}

export function hasSupplies(row: FleetPrinterRow | undefined): boolean {
  return Boolean(
    row && (row.nozzle_diameter_mm != null || loadedFeeds(row).length > 0 || row.power),
  );
}
