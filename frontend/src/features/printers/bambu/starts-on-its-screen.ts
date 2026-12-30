import type { PrinterRead } from "@/types";

/** Whether a person starts a file that was only sent on the printer itself. */
export function startsOnItsScreen(printer: Pick<PrinterRead, "provider">): boolean {
  return printer.provider === "bambu_lan";
}
