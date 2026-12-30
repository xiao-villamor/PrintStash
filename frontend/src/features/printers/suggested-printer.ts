import type { PrinterRead } from "@/types";

function takesJobs(printer: PrinterRead) {
  return !printer.drain_mode && !printer.start_block;
}

/**
 * The printer a queue draft starts from: one that can print now, the default
 * one first, then one that will take the job later.
 */
export function suggestPrinter(printers: readonly PrinterRead[]): PrinterRead | undefined {
  const open = printers.filter(takesJobs);
  const ready = open.filter((printer) => printer.status === "ready");
  const candidates = ready.length > 0 ? ready : open.length > 0 ? open : printers;
  return candidates.find((printer) => printer.is_default) ?? candidates[0];
}
