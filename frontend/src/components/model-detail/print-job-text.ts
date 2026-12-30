import { getErrorMessage } from "@/lib/errors";
import { isMessageKey, uiText } from "@/lib/locale";
import type { ObservedText } from "@/features/printers/observed/text";
import { judgedState } from "@/features/printers/outcomes";
import { hasUnknownOutcome } from "@/lib/print-outcome";
import type { ModelPrintJobRead } from "@/types";

import { PRINT_JOB_PRESENTATION } from "./presentation";

/** How a print ended, or `unknown` while neither the printer nor a person could say. */
export function knownState(job: ModelPrintJobRead) {
  return !job.review && hasUnknownOutcome(job) ? "unknown" : judgedState(job);
}

/** "Failed on Rack 3". */
export function printTitle(job: ModelPrintJobRead): string {
  if (!job.is_print && job.state === "completed")
    return uiText("modelDetail.sentTo", { printer: job.printer_name });
  const ended =
    job.state === "completed" ? uiText("Printed") : PRINT_JOB_PRESENTATION[job.state].label;
  return uiText("modelDetail.printOn", {
    state: knownState(job) === "unknown" ? uiText("Print outcome unknown") : ended,
    printer: job.printer_name,
  });
}

/** What went wrong, in the words the printer's own page uses when it named a fault. */
export function printJobErrorText(
  job: ModelPrintJobRead,
  error: string,
  observed: ObservedText | null,
): string {
  if (job.fault)
    return observed?.(`fault.${job.fault.cause ?? job.fault.part ?? "printer"}`) ?? job.fault.code;
  if (job.source === "manual") return error;
  const key = `printHistory.error.${error}`;
  if (isMessageKey(key)) return uiText(key);
  if (/^\d+$/.test(error)) return uiText("printHistory.printerError", { code: error });
  return /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(error) ? getErrorMessage(error) : error;
}

/** A file that reached the printer, or did not, without anything being printed. */
export function noPrintNote(job: ModelPrintJobRead): string | null {
  return !job.is_print && job.finished_at !== null ? uiText("No print start recorded") : null;
}
