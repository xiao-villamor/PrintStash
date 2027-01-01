"use client";

import { lazy, memo, Suspense, useState, useSyncExternalStore, type ComponentProps } from "react";

import { PrintInsights } from "@/components/print-insights";
import { PrinterJobHistory } from "@/components/printer-file-history";
import { PrinterServiceWorkspace } from "@/components/printer-service-workspace";
import { PrinterTelemetryHistory } from "@/components/printer-telemetry-history";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import { readOnlyReason } from "@/features/printers/bambu";
import { CameraViewer } from "@/features/printers/cameras";
import { PrinterEnergyPanel } from "@/features/printers/energy";
import {
  printerKeys,
  useFinishPhotoArrival,
  usePrinterResources,
} from "@/features/printers/queries";
import { onAuthChange } from "@/lib/auth-store";
import { userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { useSearchParams } from "@/lib/navigation";
import { getSessionVersion } from "@/lib/session-transport";
import { useRequireAuth } from "@/lib/use-require-auth";
import type { PrinterRead, PrintJobRead } from "@/types";
import { PrinterCommandConfirmations } from "./printer-page/printer-command-confirmations";
import { PrinterConfigTab } from "./printer-page/printer-config-tab";
import { PrinterFileDeletionDialog } from "./printer-page/printer-file-deletion-dialog";
import { PrinterFileStartDialog } from "./printer-page/printer-file-start-dialog";
import { PrinterFilesTab } from "./printer-page/printer-files-tab";
import { PrinterHeading } from "./printer-page/printer-heading";
import { PrinterSettingsTab } from "./printer-page/printer-settings-tab";
import { PrinterStatusTab } from "./printer-page/printer-status-tab";
import { PrinterTabBar } from "./printer-page/printer-tab-bar";
import { PrinterUnavailable } from "./printer-page/printer-unavailable";
import { usePrinterCameras } from "./printer-page/use-printer-cameras";
import { usePrinterCommands } from "./printer-page/use-printer-commands";
import { usePrinterConnection } from "./printer-page/use-printer-connection";
import { usePrinterFileInventory } from "./printer-page/use-printer-file-inventory";
import { usePrinterFileStart } from "./printer-page/use-printer-file-start";
import { usePrinterMachine } from "./printer-page/use-printer-machine";
import { usePrinterTabs } from "./printer-page/use-printer-tabs";
import { unknownStateReason, usePrinterTelemetry } from "./printer-page/use-printer-telemetry";
import { usePrinterWork } from "./printer-page/use-printer-work";
import "./printer-detail-content.css";
import "./printer-detail.css";
import "./printer-sections.css";

const FleetAddJobDialog = lazy(() =>
  import("./fleet-add-job").then((module) => ({ default: module.FleetAddJobDialog })),
);

const PrinterDiagnosticsTab = lazy(() =>
  import("./printer-page/printer-diagnostics-tab").then((module) => ({
    default: module.PrinterDiagnosticsTab,
  })),
);

const StableJobHistory = memo(PrinterJobHistory);

function PrinterTelemetryTab({
  printerId,
  jobs,
}: {
  printerId: number;
  jobs: readonly PrintJobRead[];
}) {
  return (
    <div className="printer-workbench" data-layout="telemetry">
      <div className="printer-workbench-column">
        <PrinterTelemetryHistory key={printerId} printerId={printerId} jobs={jobs} />
      </div>
    </div>
  );
}

function PrinterJobsTab(props: ComponentProps<typeof PrinterJobHistory>) {
  return (
    <div className="space-y-4">
      <PrintInsights printerId={props.printer.id} />
      <StableJobHistory {...props} />
    </div>
  );
}

function PrinterAddJobDialog({ printer, onClose }: { printer: PrinterRead; onClose: () => void }) {
  return (
    <Suspense fallback={null}>
      <FleetAddJobDialog open onClose={onClose} printers={[printer]} fixedPrinterId={printer.id} />
    </Suspense>
  );
}

interface PrinterDetailProps {
  printerId: number;
  initialPrinter?: PrinterRead;
}

/**
 * One printer's page. The view orders the reads and places the parts. State that outlives a
 * tab is held there, through the hook that owns it, and lasts for one printer under one
 * account. A live frame draws the view, so the parts that read none of it are memoized.
 */
export function PrinterDetailPage({ printerId, initialPrinter }: PrinterDetailProps) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [initialSession] = useState(session);
  return (
    <PrinterDetailView
      key={`${printerId}:${session}`}
      printerId={printerId}
      initialPrinter={session === initialSession ? initialPrinter : undefined}
    />
  );
}

function PrinterDetailView({ printerId, initialPrinter }: PrinterDetailProps) {
  useUiLocale();
  const auth = useRequireAuth();
  const requestedTab = useSearchParams().get("tab");
  const resources = usePrinterResources(
    printerId,
    initialPrinter,
    requestedTab === "config" || requestedTab === "diagnostics" ? requestedTab : null,
  );
  const { printer, jobs, files } = resources;
  const telemetry = usePrinterTelemetry(printer);
  const cameras = usePrinterCameras(printerId, auth.isAuthenticated);
  useFinishPhotoArrival(printerId, cameras.photographsFinish);
  const tabs = usePrinterTabs(printer, cameras);
  const machine = usePrinterMachine(printerId, printer, tabs.active === "status");
  const work = usePrinterWork(printerId, telemetry.snapshot, resources);
  const connection = usePrinterConnection(printerId, resources, telemetry);
  const commands = usePrinterCommands({
    printerId,
    auth,
    printRun: telemetry.run,
    beginRequest: connection.beginRequest,
  });
  const inventory = usePrinterFileInventory(printerId, auth, connection);
  const fileStart = usePrinterFileStart({
    printerId,
    printer,
    telemetry,
    bedHeld: work.unreleased,
    auth,
    connection,
    onStarted: () => tabs.open("status"),
  });
  const [addJobOpen, setAddJobOpen] = useState(false);

  const stateReason = unknownStateReason(telemetry.state);
  const confirmations = (
    <PrinterCommandConfirmations
      key="confirmations"
      commands={commands}
      blockReason={stateReason}
    />
  );
  if (!printer)
    return (
      <>
        {confirmations}
        <PrinterUnavailable printerId={printerId} resources={resources} cameras={cameras} />
      </>
    );

  const { access } = printer;
  return (
    <>
      {addJobOpen && access.can_print && (
        <PrinterAddJobDialog printer={printer} onClose={() => setAddJobOpen(false)} />
      )}
      <PrinterFileStartDialog fileStart={fileStart} />
      {confirmations}
      <PrinterFileDeletionDialog
        printerName={printer.name}
        deletion={inventory.deletion}
        blockReason={stateReason}
      />
      <div className="w-full space-y-6">
        <PrinterHeading
          printer={printer}
          telemetry={telemetry}
          tab={tabs.active}
          resources={resources}
          commands={commands}
        />
        {(connection.error || resources.error) && (
          <ErrorState
            message={connection.error ?? userMessage(resources.error)}
            onRetry={resources.error ? () => void resources.refreshAll() : undefined}
            retryLabel={uiText("Retry")}
          />
        )}
        <PrinterTabBar printer={printer} cameras={cameras} tabs={tabs} />

        {tabs.active === "status" && (
          <PrinterStatusTab
            printer={printer}
            telemetry={telemetry}
            cameras={cameras}
            work={work}
            machine={machine}
            commands={commands}
            tabs={tabs}
            onAddJob={() => setAddJobOpen(true)}
          />
        )}
        {tabs.active === "telemetry" && <PrinterTelemetryTab printerId={printerId} jobs={jobs} />}
        {tabs.active === "energy" && (
          <div className="printer-workbench" data-layout="energy">
            <PrinterEnergyPanel printerId={printerId} canView={access.can_view} />
          </div>
        )}
        {tabs.active === "files" && (
          <PrinterFilesTab
            printer={printer}
            files={files}
            activeFilename={work.running?.filename}
            authBlockReason={auth.blockReason}
            inventory={inventory}
            deletionBlockReason={stateReason ?? readOnlyReason(telemetry.snapshot)}
            fileStart={fileStart}
            onOpenJobs={() => tabs.open("jobs")}
          />
        )}
        {tabs.active === "cameras" && cameras.catalog && (
          <div className="max-w-4xl">
            <CameraViewer printer={printerId} cameras={cameras.catalog.cameras} />
          </div>
        )}
        <PrinterSettingsTab printer={printer} cameras={cameras} tabs={tabs} />
        {(tabs.active === "materials" || tabs.active === "maintenance") && (
          <PrinterServiceWorkspace
            printer={printer}
            section={tabs.active}
            slotInUse={telemetry.snapshot.material_feed?.slot_key}
            onRoutingChanged={() => void resources.refresh(printerKeys.detail(printerId))}
          />
        )}
        {tabs.active === "jobs" && (
          <PrinterJobsTab
            printer={printer}
            jobs={jobs}
            files={files}
            canViewPhotos={cameras.catalog !== undefined}
          />
        )}
        {tabs.active === "config" && (
          <PrinterConfigTab printerId={printerId} resources={resources} />
        )}
        {tabs.active === "diagnostics" && (
          <Suspense fallback={<Skeleton className="h-64 w-full" />}>
            <PrinterDiagnosticsTab printer={printer} resources={resources} />
          </Suspense>
        )}
      </div>
    </>
  );
}
