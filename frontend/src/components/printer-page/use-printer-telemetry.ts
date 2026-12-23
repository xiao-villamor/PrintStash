import { useCallback, useRef, useState } from "react";

import { usePrinterHeaterHistory } from "@/features/printers/inspection";
import { emptyHeaterHistory, observeHeaters } from "@/features/printers/telemetry";
import { uiText } from "@/lib/locale";
import type { PrinterRead, PrinterSnapshot } from "@/types";

export type TelemetryState = "waiting" | "live" | "offline";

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
  const [observed, setObserved] = useState(emptyHeaterHistory);
  const heaters = usePrinterHeaterHistory(printer, observed);
  const connection = useRef(0);

  const report = useCallback((frame: TelemetryFrame) => {
    const reportedBy = connection.current;
    setState("live");
    setSnapshot(frame.snapshot);
    setObserved((history) =>
      observeHeaters(history, frame.reported, frame.at, reportedBy, frame.full),
    );
  }, []);

  const disconnect = useCallback((next: "waiting" | "offline") => {
    connection.current += 1;
    setSnapshot({});
    setState(next);
  }, []);

  const forgetHeaters = useCallback(() => setObserved(emptyHeaterHistory), []);

  return { snapshot, state, live: state === "live", heaters, report, disconnect, forgetHeaters };
}

export type PrinterTelemetry = ReturnType<typeof usePrinterTelemetry>;

export function connectionLabel(printer: PrinterRead, telemetry: TelemetryState) {
  if (telemetry === "live") return uiText("Live");
  return telemetry === "offline" || printer.status === "offline"
    ? uiText("Offline")
    : uiText("Reconnecting…");
}
