import { useCallback, useRef, useState } from "react";

import { usePrinterHeaterHistory } from "@/features/printers/inspection";
import {
  activePrintState,
  emptyHeaterHistory,
  observeHeaters,
} from "@/features/printers/telemetry";
import { uiText } from "@/lib/locale";
import { useNow } from "@/lib/use-now";
import type { PrinterRead, PrinterSnapshot } from "@/types";
import { startsAnotherPrint, tellsPrintsApart, type PrintStats } from "./printer-snapshot";

/**
 * `waiting` has heard nothing yet. `silent` hears the server, which has no report of the
 * printer to give. `lost` knew the state, and does not any more. Only a report ends it.
 */
export type TelemetryState = "waiting" | "silent" | "live" | "lost" | "offline";

interface TelemetryFrame {
  snapshot: PrinterSnapshot;
  reported: PrinterSnapshot;
  full: boolean;
  at: number;
}

/**
 * What the printer last reported, and the heater curve those reports have drawn. A frame
 * carries what it `reported` and the whole `snapshot` it was folded into. Losing the
 * connection drops the readings, and a later one starts another segment of the curve.
 * `run` changes with the print on the machine, so that what concerned one print can end with it.
 */
export function usePrinterTelemetry(printer: PrinterRead | null) {
  const [snapshot, setSnapshot] = useState<PrinterSnapshot>({});
  const [state, setState] = useState<TelemetryState>("waiting");
  const [heardAt, setHeardAt] = useState<number | null>(null);
  const [observed, setObserved] = useState(emptyHeaterHistory);
  const heaters = usePrinterHeaterHistory(printer, observed);
  const connection = useRef(0);
  const [run, setRun] = useState(0);
  const lastPrint = useRef<PrintStats | null>(null);

  const report = useCallback((frame: TelemetryFrame) => {
    const reportedBy = connection.current;
    setState("live");
    setSnapshot(frame.snapshot);
    setHeardAt(frame.at);
    const stats = frame.snapshot.print_stats;
    if (stats && tellsPrintsApart(stats)) {
      if (lastPrint.current && startsAnotherPrint(lastPrint.current, stats))
        setRun((current) => current + 1);
      lastPrint.current = stats;
    }
    setObserved((history) =>
      observeHeaters(history, frame.reported, frame.at, reportedBy, frame.full),
    );
  }, []);

  const serverAlive = useCallback(
    () => setState((previous) => (previous === "waiting" ? "silent" : previous)),
    [],
  );

  const disconnect = useCallback((next: "lost" | "offline") => {
    connection.current += 1;
    setSnapshot({});
    setState((previous) => {
      const neverKnown = previous === "waiting" || previous === "silent";
      return next === "lost" && neverKnown ? "waiting" : next;
    });
  }, []);

  const forgetHeaters = useCallback(() => setObserved(emptyHeaterHistory), []);

  return {
    snapshot,
    state,
    live: state === "live",
    heardAt,
    heaters,
    run,
    report,
    serverAlive,
    disconnect,
    forgetHeaters,
  };
}

export type PrinterTelemetry = ReturnType<typeof usePrinterTelemetry>;

const IDLE_READING = { currentMs: 2 * 60_000, checkMs: 10_000 };
const PRINTING_READING = { currentMs: 20_000, checkMs: 5_000 };

/**
 * Whether the last report still describes the printer. A working connection to the server
 * says nothing about the printer behind it, which may have stopped reporting. A running
 * print reports every few seconds, and an idle printer may have nothing to say.
 */
export function useCurrentReading({ live, heardAt, snapshot }: PrinterTelemetry): boolean {
  const { currentMs, checkMs } = activePrintState(snapshot.print_stats?.state)
    ? PRINTING_READING
    : IDLE_READING;
  const now = useNow(checkMs).getTime();
  return live && heardAt !== null && now - heardAt < currentMs;
}

export function connectionLabel(printer: PrinterRead, telemetry: TelemetryState) {
  if (telemetry === "live") return uiText("Live");
  if (telemetry === "offline" || printer.status === "offline") return uiText("Offline");
  if (telemetry === "silent") return uiText("Waiting for live printer status.");
  return telemetry === "lost" ? uiText("Reconnecting…") : uiText("printers.connecting");
}

export function lastReadingAt(printer: PrinterRead, { heardAt }: PrinterTelemetry): string | null {
  return heardAt === null ? printer.last_seen_at : new Date(heardAt).toISOString();
}

/** Why nothing that depends on the printer's state may be started, once that state is gone. */
export function unknownStateReason(telemetry: TelemetryState) {
  switch (telemetry) {
    case "lost":
      return uiText("Waiting for live printer status.");
    case "offline":
      return uiText(
        "Printer is offline. Check its address and connection before sending commands.",
      );
    case "waiting":
    case "silent":
    case "live":
      return null;
  }
}
