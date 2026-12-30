import { getErrorMessage } from "@/lib/errors";
import { isMessageKey, uiText } from "@/lib/locale";
import type { ModelPrintJobRead } from "@/types";

import { PRINT_JOB_PRESENTATION } from "./presentation";

/** "Failed on Rack 3". */
export function printTitle(job: ModelPrintJobRead): string {
  return uiText("modelDetail.printOn", {
    state: job.state === "completed" ? uiText("Printed") : PRINT_JOB_PRESENTATION[job.state].label,
    printer: job.printer_name,
  });
}

export function printJobErrorText(job: ModelPrintJobRead, error: string): string {
  if (job.source === "manual") return error;
  const key = `printHistory.error.${error}`;
  if (isMessageKey(key)) return uiText(key);
  if (/^\d+$/.test(error)) return uiText("printHistory.printerError", { code: error });
  // Printer history can carry a recorded diagnostic sentence or a stable code.
  return /^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$/.test(error) ? getErrorMessage(error) : error;
}
