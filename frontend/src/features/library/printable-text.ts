import { formatCardDuration, formatGrams } from "@/lib/format";
import { uiText, type MessageKey } from "@/lib/locale";
import type {
  CheckReason,
  NothingPrintable,
  PrintableModel,
  RevisionChoice,
} from "@/types/printable";

const REASONS = {
  material_unknown: "ready.check.material_unknown",
  feed_unknown: "ready.check.feed_unknown",
  feed_choice: "ready.check.feed_choice",
  sliced_for_unknown: "ready.check.sliced_for_unknown",
  sliced_for_other: "ready.check.sliced_for_other",
  printer_model_unknown: "ready.check.printer_model_unknown",
  nozzle_unknown: "ready.check.nozzle_unknown",
  printer_nozzle_unknown: "ready.check.printer_nozzle_unknown",
  weight_unknown: "ready.check.weight_unknown",
  spool_uncertain: "ready.check.spool_uncertain",
  time_unknown: "ready.check.time_unknown",
} as const satisfies Record<CheckReason, MessageKey>;

const CHOICES = {
  recommended: "Recommended",
  known_good: "Known good",
  untested: "ready.untested",
} as const satisfies Record<RevisionChoice, MessageKey>;

const NOTHING = {
  no_printer: "ready.nothing.no_printer",
  no_free_printer: "ready.nothing.no_free_printer",
  no_loaded_filament: "ready.nothing.no_loaded_filament",
  no_match: "ready.nothing.no_match",
} as const satisfies Record<NothingPrintable, MessageKey>;

/** Printer, time and grams; a fact nobody recorded is left out. */
export function printableFacts(item: PrintableModel) {
  const amounts = [
    item.estimated_time_s === null ? null : formatCardDuration(item.estimated_time_s),
    item.filament_g === null ? null : formatGrams(item.filament_g),
  ].filter((fact) => fact !== null);
  return { printer: item.printer_name, amounts: amounts.join(" · ") };
}

/** Which Revision was chosen and why, with its plate when it has plates. */
export function printableRevision(item: PrintableModel): string {
  return [
    uiText("Rev {value1}", { value1: String(item.revision_number) }),
    item.plate_index === null
      ? null
      : uiText("Plate {value1}", { value1: String(item.plate_index) }),
    uiText(CHOICES[item.choice]),
  ]
    .filter((part) => part !== null)
    .join(" · ");
}

export function checkReasons(item: PrintableModel): string {
  return item.reasons
    .map((reason) => uiText(REASONS[reason], { machine: item.sliced_for ?? "" }))
    .join(" · ");
}

export function nothingPrintable(nothing: NothingPrintable | null | undefined): string {
  return uiText(nothing ? NOTHING[nothing] : "ready.nothing.unfinished");
}
