import { useMachineSetup } from "@/features/printers/materials";
import type { MaterialSlotRead, PrinterRead } from "@/types";

function possibleStation(provider: PrinterRead["provider"]): MaterialSlotRead["source"] | null {
  switch (provider) {
    case "flashforge":
      return "flashforge_station";
    case "creality_lan":
      return "creality_cfs";
    case "elegoo_centauri":
      return "elegoo_canvas";
    default:
      return null;
  }
}

/**
 * The nozzle and the loaded materials, read only while the status tab shows them.
 * Only some printers of a provider have a material station, and its slots tell which.
 */
export function usePrinterMachine(
  printerId: number,
  printer: PrinterRead | null,
  showsStatus: boolean,
) {
  const station = printer && possibleStation(printer.provider);
  const reportsMaterials =
    printer?.provider === "bambu_lan" || Boolean(printer?.capabilities.can_report_material_state);
  const setup = useMachineSetup(
    printerId,
    showsStatus &&
      printer?.access.can_view === true &&
      (printer.provider === "moonraker" || station !== null || reportsMaterials),
  );
  if (!station) return { setup, reportsMaterials };
  const hasStation = setup.slots.some((slot) => slot.source === station);
  return {
    setup: hasStation ? setup : { ...setup, nozzle: undefined, slots: [] },
    reportsMaterials: hasStation,
  };
}

export type PrinterMachine = ReturnType<typeof usePrinterMachine>;
