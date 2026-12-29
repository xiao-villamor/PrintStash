import { knownUiText } from "@/lib/locale";
import type { PrinterSnapshot } from "@/types";

/** Why the printer takes no command from PrintStash, or null when it may. */
export function readOnlyReason(snapshot: PrinterSnapshot): string | null {
  return snapshot.device?.developer_mode === "off" ? knownUiText("bambu_developer_mode_off") : null;
}
