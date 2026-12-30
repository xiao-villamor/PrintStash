import { useMemo } from "react";

import {
  identifyRunningPrint,
  printerArtifactInventory,
} from "@/features/printers/artifact-identity";
import { activePrintState } from "@/features/printers/telemetry";
import type { PrinterFileRead, PrinterSnapshot, PrintJobRead, PrintJobState } from "@/types";

const ON_THE_PRINTER: readonly PrintJobState[] = ["started", "printing", "paused"];

/** What this printer is printing, what it printed last and what it prints next. */
export function usePrinterWork(
  printerId: number,
  snapshot: PrinterSnapshot,
  { jobs, files }: { jobs: PrintJobRead[]; files: PrinterFileRead[] },
) {
  const inventory = useMemo(() => printerArtifactInventory(files), [files]);
  const activeState = activePrintState(snapshot.print_stats?.state);
  const own = jobs.filter((job) => job.printer_id === printerId);
  return {
    jobs,
    inventory,
    activeState,
    hasActivePrint: activeState !== null || own.some((job) => ON_THE_PRINTER.includes(job.state)),
    running: activeState
      ? identifyRunningPrint(printerId, snapshot.print_stats, jobs, inventory)
      : null,
    last: own.find((job) => job.finished_at !== null),
    /** A finished print waits for a person to take its part off the bed. */
    unreleased: own.some((job) => job.operator_gate_state === "pending"),
    next: own
      .filter((job) => job.state === "queued")
      .sort((left, right) => left.queue_position - right.queue_position)[0],
  };
}

export type PrinterWork = ReturnType<typeof usePrinterWork>;
