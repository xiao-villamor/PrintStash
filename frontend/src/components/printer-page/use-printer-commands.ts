import { useRef, useState } from "react";

import type { CommandResult } from "@/components/printer-bed-surface";
import type { PREHEAT_PRESETS, PrinterCommandPanel } from "@/features/printers/controls";
import { cancelPrinter, pausePrinter, resumePrinter, setPrinterTemperature } from "@/lib/api";
import { parseApiError } from "@/lib/errors";
import { uiMessage } from "@/lib/locale";
import type { UseRequireAuthReturn } from "@/lib/use-require-auth";
import {
  displayCommandReceipts,
  type CommandOutcome,
  type CommandOutcomes,
  type CommandSuccess,
} from "./command-receipts";
import { useEmergencyStop } from "./use-emergency-stop";
import type { PrinterConnection } from "./use-printer-connection";

type CommandKey = keyof CommandOutcomes;

async function setBothHeaters(
  printerId: number,
  hotend: number,
  bed: number,
  request: ReturnType<PrinterConnection["beginRequest"]>,
) {
  await setPrinterTemperature(printerId, "extruder", hotend);
  if (request.isCurrent()) await setPrinterTemperature(printerId, "bed", bed);
}

/**
 * Commands to this printer: one at a time, each confirmed or refused where it was given.
 * The emergency stop deliberately bypasses that lock. It passes a command that is still
 * unanswered, and holds back every other one until it has its own answer. Cancelling
 * discards a running print for good, so it asks first, like the emergency stop. A typed
 * heater target is cleared only once the printer has taken it. What was asked of one print,
 * and the question about cancelling it, end when `printRun` says another one is running.
 */
export function usePrinterCommands({
  printerId,
  auth,
  printRun,
  beginRequest,
}: {
  printerId: number;
  auth: UseRequireAuthReturn;
  printRun: number;
  beginRequest: PrinterConnection["beginRequest"];
}) {
  const [pending, setPending] = useState<PrinterCommandPanel | null>(null);
  const [outcomes, setOutcomes] = useState<CommandOutcomes>({});
  const [jobOutcomeRun, setJobOutcomeRun] = useState(printRun);
  const [cancelAskedFor, setCancelAskedFor] = useState<number | null>(null);
  const commandPending = useRef<symbol | null>(null);
  const emergency = useEmergencyStop(printerId, auth);

  function settle(key: CommandKey, outcome: CommandOutcome | undefined) {
    setOutcomes((previous) => ({ ...previous, [key]: outcome }));
  }

  async function run<T>(
    key: PrinterCommandPanel,
    command: () => Promise<T>,
    success: CommandSuccess,
    report?: (result: CommandResult) => void,
  ) {
    if (!auth.isAuthenticated) {
      auth.showAuthRequiredToast();
      return;
    }
    if (commandPending.current || emergency.inFlight()) return;
    const operation = Symbol(key);
    commandPending.current = operation;
    const request = beginRequest();
    setPending(key);
    settle(key, undefined);
    if (key === "job") setJobOutcomeRun(printRun);
    try {
      await command();
      if (!request.isCurrent()) return;
      if (report) report({ kind: "success" });
      else settle(key, { kind: "success", message: success });
    } catch (e) {
      if (!request.isCurrent()) return;
      const result = { kind: "error", error: parseApiError(e) } as const;
      if (report) report(result);
      else settle(key, result);
    } finally {
      if (commandPending.current === operation) {
        commandPending.current = null;
        setPending(null);
      }
    }
  }

  function heatBoth(hotend: number, bed: number, success: CommandSuccess) {
    const command = () => setBothHeaters(printerId, hotend, bed, beginRequest());
    void run("thermal-presets", command, success);
  }

  async function confirmCancel() {
    await run("job", () => cancelPrinter(printerId), uiMessage("Cancel command sent"));
    setCancelAskedFor(null);
  }

  return {
    pending,
    busy: pending !== null || emergency.sending,
    receipts: displayCommandReceipts(
      jobOutcomeRun === printRun ? outcomes : { ...outcomes, job: undefined },
    ),
    run,
    pause: () => run("job", () => pausePrinter(printerId), uiMessage("Pause command sent")),
    resume: () => run("job", () => resumePrinter(printerId), uiMessage("Resume command sent")),
    preheat: (preset: (typeof PREHEAT_PRESETS)[number]) =>
      heatBoth(
        preset.hotend,
        preset.bed,
        uiMessage("{value1} preheat command sent", { value1: preset.name }),
      ),
    cooldown: () => heatBoth(0, 0, uiMessage("Cooldown command sent")),
    heat: (heater: "extruder" | "bed", target: number, clear: () => void) => {
      const panel = heater === "extruder" ? "hotend" : "bed";
      return run(
        panel,
        () => setPrinterTemperature(printerId, heater, target),
        { target },
        (result) => {
          if (result.kind === "success") clear();
          settle(
            panel,
            result.kind === "success" ? { kind: "success", message: { target } } : result,
          );
        },
      );
    },
    cancellation: {
      open: cancelAskedFor === printRun,
      ask: () => setCancelAskedFor(printRun),
      dismiss: () => setCancelAskedFor(null),
      confirm: confirmCancel,
    },
    emergency,
  };
}

export type PrinterCommands = ReturnType<typeof usePrinterCommands>;
