import { Suspense } from "react";

import { PrinterBedSurface } from "@/components/printer-bed-surface";
import { PrinterConsole } from "@/components/printer-console";
import { MachineIdentity, MachineMaterials } from "@/components/printer-machine";
import { PartCoolingFan } from "@/components/printer-telemetry";
import { MachineControls } from "@/features/printers/bambu";
import { PrinterMaintenance, ThisPrinter } from "@/features/printers/observed";
import { finiteReading } from "@/features/printers/telemetry";
import type { PrinterRead } from "@/types";
import type { PrinterCommands } from "./use-printer-commands";
import type { PrinterMachine } from "./use-printer-machine";
import { connectionLabel, type PrinterTelemetry } from "./use-printer-telemetry";
import type { PrinterTabs } from "./use-printer-tabs";

/** The machine itself: what it is, what is loaded in it and how its bed lies. */
export function PrinterStatusRail({
  printer,
  telemetry: { snapshot, live, state },
  machine: { setup, reportsMaterials },
  commands,
  tabs,
}: {
  printer: PrinterRead;
  telemetry: PrinterTelemetry;
  machine: PrinterMachine;
  commands: PrinterCommands;
  tabs: PrinterTabs;
}) {
  const { access, capabilities, provider } = printer;
  const moonraker = provider === "moonraker";
  const takesGcode = moonraker && capabilities.can_send_gcode;
  return (
    <aside className="printer-workbench-column">
      <MachineIdentity
        printer={printer}
        status={connectionLabel(printer, state)}
        nozzle={setup.nozzle}
        summary={{
          chamber:
            finiteReading(snapshot["temperature_sensor chamber"]?.temperature) ??
            finiteReading(snapshot["heater_generic chamber"]?.temperature) ??
            undefined,
          cardPresent: snapshot.bambu_storage?.card_present,
          live,
          openSettings: access.can_admin ? () => tabs.open("settings") : undefined,
        }}
      />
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
      {moonraker && (
        <PrinterBedSurface
          printerId={printer.id}
          control={{ printer, snapshot, live, busy: commands.busy, run: commands.run }}
        />
      )}
      {takesGcode && access.can_admin && (
        <PrinterConsole key={printer.id} printerId={printer.id} live={live} busy={commands.busy} />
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
      {!takesGcode && provider !== "bambu_lan" && finiteReading(snapshot.fan?.speed) !== null && (
        <div className="printer-desk-section">
          <PartCoolingFan speed={snapshot.fan?.speed} />
        </div>
      )}
      <PrinterMaintenance printer={printer} snapshot={snapshot} />
      <ThisPrinter printer={printer} snapshot={snapshot} />
    </aside>
  );
}
