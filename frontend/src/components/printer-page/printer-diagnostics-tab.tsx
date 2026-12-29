import { PrinterDiagnosticsPanel } from "@/components/printer-diagnostics";
import { printerKeys, type usePrinterResources } from "@/features/printers/queries";
import { userMessage } from "@/lib/errors";
import type { PrinterRead } from "@/types";

/** Whether each part of the connection to the printer works, and what to send when it does not. */
export function PrinterDiagnosticsTab({
  printer,
  resources: { diagnostics, diagnosticsCheckedAt, diagnosticsError, checkingDiagnostics, refresh },
}: {
  printer: PrinterRead;
  resources: ReturnType<typeof usePrinterResources>;
}) {
  return (
    <PrinterDiagnosticsPanel
      printer={printer}
      result={diagnostics}
      checkedAt={diagnosticsCheckedAt}
      error={diagnosticsError ? userMessage(diagnosticsError) : null}
      running={checkingDiagnostics}
      onRun={() => void refresh(printerKeys.diagnostics(printer.id))}
    />
  );
}
