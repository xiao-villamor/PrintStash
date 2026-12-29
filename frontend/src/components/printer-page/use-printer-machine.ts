import { useMachineSetup } from "@/features/printers/materials";
import type { PrinterRead } from "@/types";

/**
 * The nozzle and the loaded materials, read only while the status tab shows them.
 * Only some Flashforge models have a material station, and its slots tell which.
 */
export function usePrinterMachine(
  printerId: number,
  printer: PrinterRead | null,
  showsStatus: boolean,
) {
  const flashforge = printer?.provider === "flashforge";
  const reportsMaterials =
    printer?.provider === "bambu_lan" || Boolean(printer?.capabilities.can_report_material_state);
  const setup = useMachineSetup(
    printerId,
    showsStatus &&
      printer?.access.can_view === true &&
      (printer.provider === "moonraker" || flashforge || reportsMaterials),
  );
  if (!flashforge) return { setup, reportsMaterials };
  const hasStation = setup.slots.some((slot) => slot.source === "flashforge_station");
  return {
    setup: hasStation ? setup : { ...setup, nozzle: undefined, slots: [] },
    reportsMaterials: hasStation,
  };
}

export type PrinterMachine = ReturnType<typeof usePrinterMachine>;
