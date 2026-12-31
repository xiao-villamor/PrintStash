import { OctagonAlert, RefreshCw } from "lucide-react";

import { CommandReceipt } from "@/components/printer-controls";
import { MachinePortrait } from "@/components/printer-machine";
import { PrinterStatusBadge, type PrinterBadgeStatus } from "@/components/printer-status-badge";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { printerControlAvailability } from "@/features/printers/controls";
import { printerKeys, type usePrinterResources } from "@/features/printers/queries";
import { activePrintState } from "@/features/printers/telemetry";
import { formatDuration, parseApiInstant, timeAgo } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { providerLabel } from "@/lib/printer-providers";
import { useNow } from "@/lib/use-now";
import type { PrinterRead, PrinterStatus } from "@/types";
import type { PrinterCommands } from "./use-printer-commands";
import { lastReadingAt, useCurrentReading, type PrinterTelemetry } from "./use-printer-telemetry";
import type { PrinterTab } from "./use-printer-tabs";

function EmergencyStop({ emergency }: { emergency: PrinterCommands["emergency"] }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <CommandReceipt
        receipt={
          emergency.sent
            ? { kind: "success", message: uiText("Emergency stop command sent") }
            : undefined
        }
        pending={false}
      />
      <Button size="sm" variant="destructive" disabled={emergency.sending} onClick={emergency.ask}>
        <OctagonAlert className="size-4" aria-hidden="true" />
        {uiText("Emergency stop")}
      </Button>
    </div>
  );
}

function hasOwnRefresh(tab: PrinterTab, printer: PrinterRead) {
  return (
    tab === "cameras" ||
    tab === "materials" ||
    tab === "maintenance" ||
    tab === "diagnostics" ||
    (tab === "files" && printer.capabilities.can_list_files)
  );
}

function isOnlyTheLastResult(
  { provider }: Pick<PrinterRead, "provider">,
  { faults }: PrinterTelemetry["snapshot"],
) {
  return provider === "bambu_lan" && faults?.active.length === 0;
}

function headingStatus(
  printer: PrinterRead,
  { state, snapshot }: PrinterTelemetry,
): PrinterBadgeStatus {
  const saved: PrinterStatus = printer.status;
  if (state === "offline") return "offline";
  if (state === "lost") return "unknown";
  if (state === "silent") return saved === "offline" ? "offline" : "unknown";
  if (state === "waiting") return saved;

  const printState = snapshot.print_stats?.state;
  if (!printState) {
    const controller = snapshot.webhooks?.state;
    if (controller === "ready" || controller === "error") return controller;
    if (controller === "shutdown") return "offline";
    return controller || saved === "offline" ? "unknown" : saved;
  }

  switch (printState) {
    case "busy":
    case "cancelling":
      return "busy";
    case "standby":
    case "idle":
    case "ready":
    case "prepare":
    case "complete":
    case "cancelled":
      return "ready";
    case "error":
      return isOnlyTheLastResult(printer, snapshot) ? "ready" : "error";
    case "attention":
    case "failed":
      return "error";
    case "shutdown":
      return "offline";
    default:
      return activePrintState(printState) ?? "unknown";
  }
}

export function LastReading({ at }: { at: string }) {
  const now = useNow(5_000).getTime();
  const seconds = Math.floor((now - (parseApiInstant(at)?.getTime() ?? now)) / 1000);
  const age =
    seconds >= 10 && seconds < 60
      ? uiText("{value1} ago", { value1: formatDuration(seconds) })
      : timeAgo(at);
  return uiText("Last reading {value1}", { value1: age });
}

/**
 * Which printer this is, the one state it is in, and the actions that concern all of it. The
 * emergency stop is on every tab. Tabs that carry their own refresh leave the page's out.
 */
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
  const readAt = lastReadingAt(printer, telemetry);
  const current = useCurrentReading(telemetry);
  return (
    <div className="flex items-start gap-4">
      <MachinePortrait printer={printer} />
      <div className="min-w-0 flex-1">
        <PageHeader
          title={printer.name}
          description={
            <span className="inline-flex flex-wrap items-center gap-2">
              <PrinterStatusBadge status={headingStatus(printer, telemetry)} />
              <span>
                {providerLabel(printer)}
                {current ? (
                  <> · {uiText("Live")}</>
                ) : (
                  readAt && (
                    <>
                      {" · "}
                      <LastReading at={readAt} />
                    </>
                  )
                )}
              </span>
            </span>
          }
          actions={
            <>
              {availability.moonraker && printer.access.can_control && (
                <EmergencyStop emergency={commands.emergency} />
              )}
              {!hasOwnRefresh(tab, printer) && (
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
              )}
            </>
          }
        />
      </div>
    </div>
  );
}
