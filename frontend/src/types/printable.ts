import type { LibraryBrowseParams } from "./library-browse";
import type { ModelListItem } from "./models";
import type { ReadyFilter } from "./ready-filter";

export type PrintableGroup = "ready" | "check";

export type CheckReason =
  | "material_unknown"
  | "feed_unknown"
  | "feed_choice"
  | "sliced_for_unknown"
  | "sliced_for_other"
  | "printer_model_unknown"
  | "nozzle_unknown"
  | "printer_nozzle_unknown"
  | "weight_unknown"
  | "spool_uncertain"
  | "time_unknown";

export type RevisionChoice = "recommended" | "known_good" | "untested";

export type NothingPrintable = "no_printer" | "no_free_printer" | "no_loaded_filament" | "no_match";

export interface PrintableModel {
  model: ModelListItem;
  printer_id: number;
  printer_name: string;
  file_id: number;
  filename: string;
  revision_number: number;
  revision_label: string | null;
  choice: RevisionChoice;
  plate_index: number | null;
  estimated_time_s: number | null;
  filament_g: number | null;
  sliced_for: string | null;
  reasons: CheckReason[];
}

export interface PrintablePage {
  items: PrintableModel[];
  next_cursor: string | null;
  nothing: NothingPrintable | null;
  filament_amounts: "available" | "not_configured" | "unavailable";
}

export interface PrintableParams extends Omit<LibraryBrowseParams, "auto_scope" | "view"> {
  ready: ReadyFilter;
  group: PrintableGroup;
}
