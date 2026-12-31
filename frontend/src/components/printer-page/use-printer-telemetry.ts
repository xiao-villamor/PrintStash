import { useCallback, useRef, useState } from "react";

import { usePrinterHeaterHistory } from "@/features/printers/inspection";
import { emptyHeaterHistory, observeHeaters } from "@/features/printers/telemetry";
import { uiText } from "@/lib/locale";
import { useNow } from "@/lib/use-now";
import type { PrinterRead, PrinterSnapshot } from "@/types";

/** `waiting` has heard nothing yet. `lost` knew the state, and does not any more. */
export type TelemetryState = "waiting" | "live" | "lost" | "offline";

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
 */
export function usePrinterTelemetry(printer: PrinterRead | null) {
  const [snapshot, setSnapshot] = useState<PrinterSnapshot>({});
  const [state, setState] = useState<TelemetryState>("waiting");
  const [heardAt, setHeardAt] = useState<number | null>(null);
  const [observed, setObserved] = useState(emptyHeaterHistory);
  const heaters = usePrinterHeaterHistory(printer, observed);
  const connection = useRef(0);

  const report = useCallback((frame: TelemetryFrame) => {
    const reportedBy = connection.current;
    setState("live");
    setSnapshot(frame.snapshot);
    setHeardAt(frame.at);
    setObserved((history) =>
      observeHeaters(history, frame.reported, frame.at, reportedBy, frame.full),
    );
  }, []);

  const disconnect = useCallback((next: "lost" | "offline") => {
    connection.current += 1;
    setSnapshot({});
    setState((previous) => (next === "lost" && previous === "waiting" ? "waiting" : next));
  }, []);

  const forgetHeaters = useCallback(() => setObserved(emptyHeaterHistory), []);

  return {
    snapshot,
    state,
    live: state === "live",
    heardAt,
    heaters,
    report,
    disconnect,
    forgetHeaters,
  };
}

export type PrinterTelemetry = ReturnType<typeof usePrinterTelemetry>;

const CURRENT_READING_MS = 2 * 60_000;

/**
 * Whether the last report still describes the printer. A working connection to the server
 * says nothing about the printer behind it, which may have stopped reporting.
 */
export function useCurrentReading({ live, heardAt }: PrinterTelemetry): boolean {
  const now = useNow(10_000).getTime();
  return live && heardAt !== null && now - heardAt < CURRENT_READING_MS;
}

export function connectionLabel(printer: PrinterRead, telemetry: TelemetryState) {
  if (telemetry === "live") return uiText("Live");
  if (telemetry === "offline" || printer.status === "offline") return uiText("Offline");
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
    case "live":
      return null;
  }
}
