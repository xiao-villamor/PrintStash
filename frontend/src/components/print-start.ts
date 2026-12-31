import { activePrintState } from "@/features/printers/telemetry";
import { SHARED_PRINTER_CONTRACT } from "@/generated/printer-contracts";
import type { ApiError } from "@/lib/errors";
import { uiText } from "@/lib/locale";
import type { PrinterRead, PrinterSnapshot } from "@/types";

type Occupation = "printing" | "paused" | "busy";

const BUSY_STATES = new Set(["cancelling", "attention", "busy"]);

const REFUSED_BEFORE_START = new Set([
  "printer_not_ready",
  "printer_busy",
  "bed_release_required",
  "printer_did_not_answer",
  "printer_file_not_visible",
  "printer_file_list_too_large",
  "feed_spool_mapping_conflict",
  "dispatch_interrupted_before_start",
]);

function printInTheWay(
  printer: Pick<PrinterRead, "status">,
  live?: PrinterSnapshot,
): Occupation | null {
  const state = live?.print_stats?.state ?? printer.status;
  return BUSY_STATES.has(state) ? "busy" : activePrintState(state);
}

export function startBlockedBy(printer: PrinterRead, live?: PrinterSnapshot): string | null {
  switch (printInTheWay(printer, live)) {
    case "paused":
      return uiText(
        "A print is paused on this printer. Finish or cancel it before starting another.",
      );
    case "printing":
      return uiText("This printer is printing. Wait for it to finish before starting another.");
    case "busy":
      return uiText("This printer is busy or needs attention. Check it before starting a print.");
    case null:
      return null;
  }
}

export function occupiedDestinations(
  printers: readonly PrinterRead[],
): { reason: string; takesFile: boolean } | null {
  const occupied = printers.filter((printer) => printInTheWay(printer));
  if (!occupied.length) return null;
  const takesFile = occupied.every(
    ({ provider }) => !SHARED_PRINTER_CONTRACT.providers[provider].requiresReadyBeforeSend,
  );
  const names = { value1: occupied.map((printer) => printer.name).join(", ") };
  return {
    reason: takesFile
      ? uiText("modelDetail.printInTheWay", names)
      : uiText("modelDetail.printInTheWayQueueOnly", names),
    takesFile,
  };
}

export function refusedBeforeStart({ status, code }: ApiError): boolean {
  return status === 409 && code != null && REFUSED_BEFORE_START.has(code);
}
