import { uiText, type MessageKey } from "@/lib/locale";
import type { FailureCategory } from "@/types";

export const FAILURE_CATEGORY_LABELS = {
  adhesion: "Adhesion",
  spaghetti: "Spaghetti",
  clog: "Nozzle clog",
  layer_shift: "Layer shift",
  filament_runout: "Filament runout",
  power_loss: "Power loss",
  firmware_error: "Firmware error",
  user_cancelled: "Cancelled by user",
  unknown: "Unknown",
} as const satisfies Record<FailureCategory, MessageKey>;

export function isFailureCategory(value: string): value is FailureCategory {
  return Object.hasOwn(FAILURE_CATEGORY_LABELS, value);
}

/** The translated name of a failure category, or null for one this version does not know. */
export function failureCategoryLabel(category: string) {
  return isFailureCategory(category) ? uiText(FAILURE_CATEGORY_LABELS[category]) : null;
}
