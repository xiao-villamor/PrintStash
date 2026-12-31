import type { FailedDestination } from "@/lib/api/fleet";
import type { PrinterRead } from "@/types";

function takesJobs(printer: PrinterRead) {
  return !printer.drain_mode && !printer.start_block;
}

function preferred(printers: readonly PrinterRead[]): PrinterRead | undefined {
  return printers.find((printer) => printer.is_default) ?? printers[0];
}

/**
 * The printer a file goes to now unless a person chooses: a ready one, then a busy
 * one. None when every printer is out of service.
 */
export function suggestSendPrinter(printers: readonly PrinterRead[]): PrinterRead | undefined {
  const open = printers.filter(takesJobs);
  return (
    preferred(open.filter(({ status }) => status === "ready")) ??
    preferred(open.filter(({ status }) => status === "printing" || status === "paused"))
  );
}

/** The printer a queue draft starts from: one that can print, then one that will later. */
export function suggestPrinter(printers: readonly PrinterRead[]): PrinterRead | undefined {
  return (
    suggestSendPrinter(printers) ?? preferred(printers.filter(takesJobs)) ?? preferred(printers)
  );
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
    send: mayChoose || available.length === 1 ? suggestSendPrinter(available) : undefined,
    queue: suggestPrinter(available),
  };
}
