import { uiText } from "@/lib/locale";

/** A restored job waits for an operator: the backup cannot know what printed after it. */
export const RESTORED_FROM_BACKUP = "restored_from_backup";

const FILE_REFUSALS = new Set(["printer_file_not_visible", "printer_file_list_too_large"]);

/** A start stopped by the printer's own file list, which a person can retry. */
export function isFileRefusal(code: string): boolean {
  return FILE_REFUSALS.has(code);
}

export function queueHoldLabel(code: string): string {
  switch (code) {
    case RESTORED_FROM_BACKUP:
      return uiText("Restored from a backup. Check that it has not printed yet, then release it.");
    case "feed_assignment_required":
      return uiText("Assign a feed for each filament.");
    case "feed_slot_empty":
      return uiText("An assigned feed is empty.");
    case "feed_material_changed":
      return uiText("An assigned feed has a different material.");
    case "feed_color_changed":
      return uiText("An assigned feed has a different color.");
    case "feed_unit_missing":
      return uiText("An assigned AMS unit is missing.");
    case "feed_mapping_unsupported":
      return uiText("Feed assignment is unavailable for this printer or AMS.");
    case "start_window_missed":
      return uiText("fleet.start.missed");
    default:
      return uiText("Current feed information is unavailable.");
  }
}
