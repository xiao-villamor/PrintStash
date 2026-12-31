import { Suspense } from "react";

import { PrinterBedSurface } from "@/components/printer-bed-surface";
import { MachineIdentity, MachineMaterials } from "@/components/printer-machine";
import { PartCoolingFan } from "@/components/printer-telemetry";
import { MachineControls } from "@/features/printers/bambu";
import { PrinterAddress, PrinterMaintenance, ThisPrinter } from "@/features/printers/observed";
import { finiteReading } from "@/features/printers/telemetry";
import type { PrinterRead } from "@/types";
import { LastReading } from "./printer-heading";
import type { PrinterCommands } from "./use-printer-commands";
import type { PrinterMachine } from "./use-printer-machine";
import {
  connectionLabel,
  lastReadingAt,
  useCurrentReading,
  type PrinterTelemetry,
} from "./use-printer-telemetry";
import type { PrinterTabs } from "./use-printer-tabs";

interface MachinePanelProps {
  printer: PrinterRead;
  telemetry: PrinterTelemetry;
  machine: PrinterMachine;
  commands: PrinterCommands;
  tabs: PrinterTabs;
}

export function PrinterMachinePanel({
  printer,
  telemetry,
  machine: { setup },
  commands,
  tabs,
}: MachinePanelProps) {
  const { access, provider } = printer;
  const { snapshot, live, state } = telemetry;
  const moonraker = provider === "moonraker";
  const current = useCurrentReading(telemetry);
  const readAt = lastReadingAt(printer, telemetry);
  return (
    <MachineIdentity
      printer={printer}
      status={
        live && !current && readAt ? <LastReading at={readAt} /> : connectionLabel(printer, state)
      }
      nozzle={setup.nozzle}
      address={moonraker && access.can_admin && <PrinterAddress printer={printer} />}
      summary={{
        chamber:
          finiteReading(snapshot["temperature_sensor chamber"]?.temperature) ??
          finiteReading(snapshot["heater_generic chamber"]?.temperature) ??
          undefined,
        cardPresent: snapshot.bambu_storage?.card_present,
        live: current,
        openSettings: access.can_admin ? () => tabs.open("settings") : undefined,
      }}
    >
      {moonraker && (
        <PrinterBedSurface
          printerId={printer.id}
          control={{ printer, snapshot, live, busy: commands.busy, run: commands.run }}
        />
      )}
    </MachineIdentity>
  );
}

/** The machine itself: what it is, what is loaded in it and how its bed lies. */
export function PrinterStatusRail(props: MachinePanelProps) {
  const {
    printer,
    telemetry: { snapshot, live },
    machine: { setup, reportsMaterials },
    commands,
    tabs,
  } = props;
  const { access, provider } = printer;
  const moonraker = provider === "moonraker";
  return (
    <aside className="printer-workbench-column">
      <PrinterMachinePanel {...props} />
      {provider === "bambu_lan" && (
        <Suspense fallback={null}>
          <MachineControls
            printer={printer}
            snapshot={snapshot}
            live={live}
            busy={commands.busy}
            pending={commands.pending}
            receipts={commands.receipts}
            run={commands.run}
          />
        </Suspense>
      )}
      {!moonraker && (reportsMaterials || setup.slots.length > 0) && (
        <MachineMaterials
          setup={setup}
          reportsMaterials={reportsMaterials}
          snapshot={snapshot}
          slotInUse={snapshot.material_feed?.slot_key}
          openMaterials={
            access.can_print || access.can_admin ? () => tabs.open("materials") : undefined
          }
        />
      )}
      {provider !== "bambu_lan" && finiteReading(snapshot.fan?.speed) !== null && (
        <div className="printer-desk-section">
          <PartCoolingFan speed={snapshot.fan?.speed} />
        </div>
      )}
      <PrinterMaintenance printer={printer} snapshot={snapshot} />
      {!moonraker && <ThisPrinter printer={printer} snapshot={snapshot} />}
    </aside>
  );
}
