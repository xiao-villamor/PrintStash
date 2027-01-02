import type { SlicePlan } from "@/types/slicing";

export const priceFields = [
  ["materialCost", "material"],
  ["electricity", "electricity"],
  ["machineCost", "machine"],
  ["failureAllowance", "failure_allowance"],
] as const;

export const inputFields = ["target", "loaded", "inventoryProfile"] as const;

export function priceInputs(target: SlicePlan["target"]) {
  return {
    target: target?.printer_name,
    loaded: target?.feed?.spool_name ?? target?.feed?.label,
    inventoryProfile: target?.filament?.name,
  };
}
