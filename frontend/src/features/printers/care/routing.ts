import { useMaintenanceMutation } from "@/features/printers/queries";
import { drainReasonText, MANUAL_SOFT_DRAIN } from "@/features/printers/routing-hold";
import { knownUiText, uiText } from "@/lib/locale";
import { canSchedulePrinter } from "@/lib/printer-providers";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { PrinterRead } from "@/types";

/** Why a printer is getting no new jobs, or null while it takes them. */
export function routingHoldText(printer: PrinterRead): string | null {
  if (printer.drain_mode) return drainReasonText(printer.drain_reason);
  if (printer.start_block) return knownUiText(printer.start_block);
  return canSchedulePrinter(printer) ? null : uiText("Read-only");
}

export interface RoutingAction {
  label: string;
  onSelect: () => void;
}

/** What someone can change about where new jobs go. A monitor can only leave what it had. */
export function useRoutingActions(onChanged: () => void) {
  const mutation = useMaintenanceMutation();

  async function change(
    printer: PrinterRead,
    payload: Extract<Parameters<typeof mutation.mutateAsync>[0], { kind: "routing" }>["payload"],
  ) {
    const scope = getSessionVersion();
    try {
      await mutation.mutateAsync({ kind: "routing", printerId: printer.id, payload });
      if (scope === getSessionVersion()) onChanged();
    } catch (error) {
      if (scope === getSessionVersion()) toast.error(error);
    }
  }

  function actionsFor(printer: PrinterRead): RoutingAction[] {
    const schedulable = canSchedulePrinter(printer);
    const actions: RoutingAction[] = [];
    if (schedulable || printer.is_default)
      actions.push({
        label: uiText(printer.is_default ? "Unset default" : "Set default"),
        onSelect: () => void change(printer, { is_default: !printer.is_default }),
      });
    if (schedulable || printer.drain_mode)
      actions.push({
        label: uiText(printer.drain_mode ? "printers.takeNewJobs" : "printers.stopNewJobs"),
        onSelect: () =>
          void change(printer, {
            drain_mode: !printer.drain_mode,
            drain_reason: printer.drain_mode ? null : MANUAL_SOFT_DRAIN,
          }),
      });
    return actions;
  }

  return { actionsFor, pending: mutation.isPending };
}
