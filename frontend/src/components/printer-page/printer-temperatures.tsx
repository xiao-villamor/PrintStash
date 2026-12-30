import { HeaterTarget, ThermalPresets } from "@/components/printer-controls";
import { HeaterChart, PartCoolingFan } from "@/components/printer-telemetry";
import type { printerControlAvailability } from "@/features/printers/controls";
import { NozzleReadings } from "@/features/printers/observed";
import { finiteReading } from "@/features/printers/telemetry";
import { uiText } from "@/lib/locale";
import type { PrinterRead } from "@/types";
import type { PrinterCommands } from "./use-printer-commands";
import type { PrinterTelemetry } from "./use-printer-telemetry";

/** The heater curves, with the targets and presets that change them. */
export function PrinterTemperatures({
  printer,
  telemetry: { snapshot, live, heaters },
  commands,
  availability,
  printing,
}: {
  printer: PrinterRead;
  telemetry: PrinterTelemetry;
  commands: PrinterCommands;
  availability: ReturnType<typeof printerControlAvailability>;
  printing: boolean;
}) {
  const heats = availability.moonraker && printer.access.can_control;
  return (
    <section
      className="printer-desk-section printer-desk-fill"
      data-panel="temperatures"
      aria-label={uiText("Temperatures")}
    >
      <div className="printer-desk-heading">
        <h2>{uiText("Temperatures")}</h2>
        {printer.provider === "bambu_lan" && (
          <PartCoolingFan speed={snapshot.fan?.speed} variant="reading" />
        )}
      </div>
      {!live && printer.status === "offline" && (
        <p className="text-xs text-muted-foreground">
          {uiText("Printer is offline. Check its address and connection before sending commands.")}
        </p>
      )}
      <NozzleReadings snapshot={snapshot} />
      <HeaterChart
        snapshot={snapshot}
        history={heaters.history}
        recorded={heaters.recorded}
        live={live}
        renderTarget={
          heats
            ? (series) => {
                const heater = series === "extruder" ? "extruder" : "bed";
                const panel = heater === "extruder" ? "hotend" : "bed";
                return (
                  <HeaterTarget
                    label={uiText(heater === "extruder" ? "Hotend target" : "Bed target")}
                    disabled={!availability.tuning}
                    busy={commands.busy}
                    pending={commands.pending === panel}
                    receipt={commands.receipts[panel]}
                    onApply={(target, clear) => commands.heat(heater, target, clear)}
                  />
                );
              }
            : undefined
        }
      />
      {heats && (
        <ThermalPresets
          disabled={!availability.idle || commands.busy}
          activePrint={printing}
          targets={{
            hotend: finiteReading(snapshot.extruder?.target),
            bed: finiteReading(snapshot.heater_bed?.target),
          }}
          preheat={commands.preheat}
          cooldown={commands.cooldown}
          pending={commands.pending === "thermal-presets"}
          receipt={commands.receipts["thermal-presets"]}
        />
      )}
    </section>
  );
}
