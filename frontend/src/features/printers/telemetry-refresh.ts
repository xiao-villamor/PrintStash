import { useEffect, useRef } from "react";

import { followPrinterTelemetry } from "@/lib/events";

export function useTelemetryRefresh(
  printerId: number,
  enabled: boolean,
  cadence: number,
  refetch: () => void,
  reset: () => void,
) {
  const latest = useRef({ cadence, refetch, reset });
  useEffect(() => {
    latest.current = { cadence, refetch, reset };
  }, [cadence, refetch, reset]);
  useEffect(() => {
    if (!enabled) return;
    let last = performance.now();
    let timer: ReturnType<typeof setTimeout> | undefined;
    function request() {
      if (timer !== undefined || document.hidden) return;
      timer = setTimeout(
        () => {
          timer = undefined;
          if (document.hidden) return;
          last = performance.now();
          latest.current.refetch();
        },
        Math.max(0, last + latest.current.cadence - performance.now()),
      );
    }
    function visible() {
      if (!document.hidden) request();
    }
    const unsubscribe = followPrinterTelemetry(printerId, (notice) => {
      if (notice.type === "resync" || notice.type === "subscribed") latest.current.reset();
      request();
    });
    document.addEventListener("visibilitychange", visible);
    return () => {
      clearTimeout(timer);
      unsubscribe();
      document.removeEventListener("visibilitychange", visible);
    };
  }, [enabled, printerId]);
}
