import { useMemo } from "react";
import type { FailedDestination } from "@/lib/api/fleet";
import { useFleetSummary } from "@/lib/queries";
import type { FleetSummary, PrinterRead } from "@/types";

type FleetRow = FleetSummary["printers"][number];
export type FleetRows = ReadonlyMap<number, FleetRow>;

/**
 * What the fleet summary says about each printer. A printer record carries neither
 * maintenance nor a finished part, so a destination is proposed only from these rows.
 * They are absent until a summary has been read, and `settled` while none is in flight.
 */
export function useDestinationHolds(enabled: boolean) {
  const summary = useFleetSummary({ enabled });
  const printers = summary.isSuccess ? summary.data.printers : undefined;
  const rows = useMemo<FleetRows | undefined>(
    () => printers && new Map(printers.map((row) => [row.printer_id, row])),
    [printers],
  );
  return { rows, settled: !summary.isPending && !summary.isFetching };
}

function takesJobs(printer: PrinterRead) {
  return !printer.drain_mode && !printer.start_block;
}

function held(row: FleetRow | undefined) {
  return row !== undefined && (row.drain_mode || row.maintenance || row.pending_operator_release);
}

function preferred(printers: readonly PrinterRead[]): PrinterRead | undefined {
  return printers.find((printer) => printer.is_default) ?? printers[0];
}

function readyThenBusy(printers: readonly PrinterRead[]): PrinterRead | undefined {
  return (
    preferred(printers.filter(({ status }) => status === "ready")) ??
    preferred(printers.filter(({ status }) => status === "printing" || status === "paused"))
  );
}

/**
 * The printer a file goes to now unless a person chooses: a ready one, then a busy
 * one. None when every printer is out of service, or when the fleet summary does not
 * confirm that one is free.
 */
export function suggestSendPrinter(
  printers: readonly PrinterRead[],
  rows: FleetRows | undefined,
): PrinterRead | undefined {
  if (!rows) return undefined;
  return readyThenBusy(
    printers.filter(
      (printer) => takesJobs(printer) && rows.has(printer.id) && !held(rows.get(printer.id)),
    ),
  );
}

/**
 * The printer a queue draft starts from: one that can print, then one that will later.
 * The queue waits for a held printer, so a missing fleet summary does not empty it.
 */
export function suggestPrinter(
  printers: readonly PrinterRead[],
  rows?: FleetRows,
): PrinterRead | undefined {
  const open = printers.filter((printer) => takesJobs(printer) && !held(rows?.get(printer.id)));
  return readyThenBusy(open) ?? preferred(open) ?? preferred(printers);
}

/**
 * The printers a send dialog opens on. A printer asked for by the caller, or the one where
 * the file last failed, is the only one offered: when it is not available there is none.
 */
export function openingPrinters(
  available: readonly PrinterRead[],
  preselected: number | undefined,
  failed: FailedDestination | null,
  mayChoose: boolean,
  rows: FleetRows | undefined,
) {
  if (preselected !== undefined || failed) {
    const id = preselected ?? failed?.printer?.id;
    const only = available.find((printer) => printer.id === id);
    return { send: only, queue: only };
  }
  return {
    send: mayChoose || available.length === 1 ? suggestSendPrinter(available, rows) : undefined,
    queue: suggestPrinter(available, rows),
  };
}
