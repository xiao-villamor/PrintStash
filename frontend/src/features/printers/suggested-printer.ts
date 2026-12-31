import type { FailedDestination } from "@/lib/api/fleet";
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

/**
 * The printers a send dialog opens on. A printer asked for by the caller, or the one where
 * the file last failed, is the only one offered: when it is not available there is none.
 */
export function openingPrinters(
  available: readonly PrinterRead[],
  preselected: number | undefined,
  failed: FailedDestination | null,
  mayChoose: boolean,
) {
  if (preselected !== undefined || failed) {
    const id = preselected ?? failed?.printer?.id;
    const only = available.find((printer) => printer.id === id);
    return { send: only, queue: only };
  }
  return {
    send: mayChoose || available.length === 1 ? available[0] : undefined,
    queue: suggestPrinter(available),
  };
}
