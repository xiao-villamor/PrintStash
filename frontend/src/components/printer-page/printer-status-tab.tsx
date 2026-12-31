import { PrinterConsole } from "@/components/printer-console";
import { PrinterControls } from "@/components/printer-controls";
import { PrinterRecentRuns } from "@/components/printer-file-history";
import { printerControlAvailability } from "@/features/printers/controls";
import { PrintFailureNotice } from "@/features/printers/failure-alerts";
import type { PrinterRead } from "@/types";
import { PrinterCurrentWork } from "./printer-current-work";
import { PrinterMachinePanel, PrinterStatusRail } from "./printer-status-rail";
import { PrinterTemperatures } from "./printer-temperatures";
import type { PrinterCameras } from "./use-printer-cameras";
import type { PrinterCommands } from "./use-printer-commands";
import type { PrinterMachine } from "./use-printer-machine";
import type { PrinterTabs } from "./use-printer-tabs";
import type { PrinterTelemetry } from "./use-printer-telemetry";
import type { PrinterWork } from "./use-printer-work";

/** The workbench: the running job, its temperatures, the controls and the machine. */
export function PrinterStatusTab({
  printer,
  telemetry,
  cameras,
  work,
  machine,
  commands,
  tabs,
  onAddJob,
}: {
  printer: PrinterRead;
  telemetry: PrinterTelemetry;
  cameras: PrinterCameras;
  work: PrinterWork;
  machine: PrinterMachine;
  commands: PrinterCommands;
  tabs: PrinterTabs;
  onAddJob: () => void;
}) {
  const availability = printerControlAvailability(printer, telemetry.snapshot, telemetry.live);
  const bambu = printer.provider === "bambu_lan";
  const currentWork = (
    <PrinterCurrentWork
      printer={printer}
      telemetry={telemetry}
      work={work}
      commands={commands}
      availability={availability}
      tabs={tabs}
      onAddJob={onAddJob}
      notice={
        <PrintFailureNotice
          printer={printer}
          printing={work.hasActivePrint}
          canDismiss={printer.access.can_control}
          onOpenCamera={cameras.canView ? () => tabs.open("cameras") : undefined}
        />
      }
    />
  );
  const temperatures = (
    <PrinterTemperatures
      printer={printer}
      telemetry={telemetry}
      commands={commands}
      availability={availability}
      printing={work.activeState !== null}
    />
  );
  if (availability.moonraker)
    return (
      <div className="printer-workbench" data-layout="klipper">
        {currentWork}
        {temperatures}
        <PrinterControls
          printer={printer}
          snapshot={telemetry.snapshot}
          live={telemetry.live}
          busy={commands.busy}
          pending={commands.pending}
          receipts={commands.receipts}
          setup={machine.setup}
          materialsHref={
            printer.access.can_print || printer.access.can_admin
              ? tabs.hrefFor("materials")
              : undefined
          }
          run={commands.run}
        />
        {printer.access.can_admin && (
          <PrinterConsole
            key={printer.id}
            printerId={printer.id}
            live={telemetry.live}
            busy={commands.busy}
            printing={work.activeState === "printing"}
          />
        )}
        <PrinterMachinePanel
          printer={printer}
          telemetry={telemetry}
          machine={machine}
          commands={commands}
          tabs={tabs}
        />
      </div>
    );
  const rail = (
    <PrinterStatusRail
      printer={printer}
      telemetry={telemetry}
      machine={machine}
      commands={commands}
      tabs={tabs}
    />
  );
  return (
    <div className="printer-workbench" data-layout={bambu ? "bambu" : "overview"}>
      {bambu && rail}
      <div className="printer-workbench-column">
        {currentWork}
        {temperatures}
        {bambu && (
          <PrinterRecentRuns
            printerId={printer.id}
            jobs={work.jobs}
            inventory={work.inventory}
            jobsHref={tabs.hrefFor("jobs")}
          />
        )}
      </div>
      {!bambu && rail}
    </div>
  );
}
