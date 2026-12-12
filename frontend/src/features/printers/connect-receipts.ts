import type { PrinterFileRead, PrinterRead } from "@/types";

/** Remote Files lists only receipts for bytes uploaded through this binding. */
export function labReceipt(file: PrinterFileRead, printerId: number) {
  return (
    file.printer_id === printerId &&
    file.matched_by === "upload_history" &&
    file.file_id !== null &&
    !!file.sha256 &&
    !file.missing_since
  );
}

export function canStartLabReceipt(printer: PrinterRead, file: PrinterFileRead) {
  return (
    !!printer.connect_site &&
    printer.status === "ready" &&
    printer.access.can_print &&
    printer.capabilities.can_start &&
    labReceipt(file, printer.id)
  );
}

// HTTP intranet installs can use getRandomValues even when randomUUID is unavailable.
export function startOperationId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
}
