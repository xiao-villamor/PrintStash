import { useMachineSetup } from "@/features/printers/materials";
import type { PrinterRead } from "@/types";

/** The nozzle and the loaded materials, read only while the status tab shows them. */
export function usePrinterMachine(
  printerId: number,
  printer: PrinterRead | null,
  showsStatus: boolean,
) {
  const reportsMaterials =
    printer?.provider === "bambu_lan" || Boolean(printer?.capabilities.can_report_material_state);
  const setup = useMachineSetup(
    printerId,
    showsStatus &&
      printer?.access.can_view === true &&
      (printer.provider === "moonraker" || reportsMaterials),
  );
  return { setup, reportsMaterials };
}

export type PrinterMachine = ReturnType<typeof usePrinterMachine>;
