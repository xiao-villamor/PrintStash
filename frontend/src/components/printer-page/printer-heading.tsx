import { OctagonAlert, RefreshCw } from "lucide-react";

import { CommandReceipt } from "@/components/printer-controls";
import { MachinePortrait } from "@/components/printer-machine";
import { PrinterStatusBadge } from "@/components/printer-status-badge";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { printerControlAvailability } from "@/features/printers/controls";
import { printerKeys, type usePrinterResources } from "@/features/printers/queries";
import { uiText } from "@/lib/locale";
import { providerLabel } from "@/lib/printer-providers";
import type { PrinterRead } from "@/types";
import type { PrinterCommands } from "./use-printer-commands";
import { connectionLabel, type PrinterTelemetry } from "./use-printer-telemetry";
import type { PrinterTab } from "./use-printer-tabs";

function EmergencyStop({
  commands: { emergency, receipts },
  connected,
}: {
  commands: PrinterCommands;
  connected: boolean;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <CommandReceipt receipt={receipts.emergency} pending={emergency.sending} />
      <Button
        size="sm"
        variant="danger"
        disabled={!connected || emergency.sending}
        onClick={emergency.ask}
      >
        <OctagonAlert className="size-3.5" aria-hidden="true" />
        {uiText("Emergency stop")}
      </Button>
    </div>
  );
}

/** Tabs that carry their own refresh, or have nothing of the page's to read again. */
function hasOwnActions(tab: PrinterTab, printer: PrinterRead) {
  return (
    tab === "cameras" ||
    tab === "materials" ||
    tab === "maintenance" ||
    tab === "diagnostics" ||
    (tab === "files" && printer.capabilities.can_list_files)
  );
}

/** Which printer this is, whether it answers, and the actions that concern all of it. */
export function PrinterHeading({
  printer,
  telemetry,
  tab,
  resources,
  commands,
}: {
  printer: PrinterRead;
  telemetry: PrinterTelemetry;
  tab: PrinterTab;
  resources: ReturnType<typeof usePrinterResources>;
  commands: PrinterCommands;
}) {
  const availability = printerControlAvailability(printer, telemetry.snapshot, telemetry.live);
  return (
    <div className="flex items-start gap-4">
      <MachinePortrait printer={printer} />
      <div className="min-w-0 flex-1">
        <PageHeader
          title={printer.name}
          description={
            <span className="inline-flex flex-wrap items-center gap-2">
              <PrinterStatusBadge status={printer.status} />
              {providerLabel(printer)} · {connectionLabel(printer, telemetry.state)}
              {printer.capabilities.support_level === "beta" && (
                <span className="inline-flex rounded-full bg-foreground/10 px-2 py-0.5 text-2xs font-medium text-foreground/80">
                  {uiText("Beta")}
                </span>
              )}
            </span>
          }
          actions={
            hasOwnActions(tab, printer) ? null : (
              <>
                {tab === "status" && availability.moonraker && printer.access.can_control && (
                  <EmergencyStop commands={commands} connected={availability.connected} />
                )}
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    if (tab === "config") void resources.refresh(printerKeys.config(printer.id));
                    else void resources.refreshAll();
                  }}
                  disabled={tab === "config" && resources.loadingConfig}
                >
                  <RefreshCw className="h-4 w-4" aria-hidden />
                  {uiText("Refresh")}
                </Button>
              </>
            )
          }
        />
      </div>
    </div>
  );
}
