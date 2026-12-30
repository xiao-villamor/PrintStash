import type { FleetPrinterRow } from "@/components/fleet-supplies";
import { routingHold } from "@/features/printers/routing-hold";
import type { PrinterRead, PrinterStatus } from "@/types";

export const STATUS_PRIORITY = {
  printing: 0,
  paused: 1,
  error: 2,
  offline: 3,
  ready: 4,
  unknown: 5,
} satisfies Record<PrinterStatus, number>;

function isPrinterStatus(value: string | undefined): value is PrinterStatus {
  return value !== undefined && Object.hasOwn(STATUS_PRIORITY, value);
}

export function liveStatus(printer: PrinterRead, row: FleetPrinterRow | undefined): PrinterStatus {
  return isPrinterStatus(row?.status) ? row.status : printer.status;
}

export function isUnreachable(printer: PrinterRead, row: FleetPrinterRow | undefined) {
  const status = liveStatus(printer, row);
  return status === "offline" || (status === "error" && Boolean(printer.last_error));
}

const REFUSED_SIGN_IN =
  /\b40[13]\b|unauthori[sz]ed|forbidden|password|access.code|api.key|credential|auth/i;

export function needsSetup(printer: PrinterRead, status: PrinterStatus): boolean {
  return status !== "offline" || REFUSED_SIGN_IN.test(printer.last_error ?? "");
}

export function holdOf(printer: PrinterRead, row: FleetPrinterRow | undefined) {
  return routingHold(row ?? { drain_mode: printer.drain_mode });
}

export function isReady(printer: PrinterRead, row: FleetPrinterRow | undefined) {
  return (
    liveStatus(printer, row) === "ready" &&
    row?.current_job_id == null &&
    holdOf(printer, row) === null
  );
}

export function needsAttention(printer: PrinterRead, row: FleetPrinterRow | undefined) {
  const status = liveStatus(printer, row);
  return (
    status === "error" ||
    status === "offline" ||
    status === "unknown" ||
    row?.failure_suspected === true ||
    holdOf(printer, row) !== null
  );
}
