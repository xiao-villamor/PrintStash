import type { FleetPrinterRow } from "@/components/fleet-supplies";
import { uiText } from "@/lib/locale";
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

export function routingHold(printer: PrinterRead, row: FleetPrinterRow | undefined) {
  if (row?.maintenance) return uiText("Maintenance");
  if (row?.pending_operator_release) return uiText("Operator release required");
  if (row?.drain_mode ?? printer.drain_mode) return uiText("Draining");
  return null;
}

export function isReady(printer: PrinterRead, row: FleetPrinterRow | undefined) {
  return (
    liveStatus(printer, row) === "ready" &&
    row?.current_job_id == null &&
    routingHold(printer, row) === null
  );
}

export function needsAttention(printer: PrinterRead, row: FleetPrinterRow | undefined) {
  const status = liveStatus(printer, row);
  return (
    status === "error" ||
    status === "offline" ||
    status === "unknown" ||
    row?.failure_suspected === true ||
    routingHold(printer, row) !== null
  );
}
