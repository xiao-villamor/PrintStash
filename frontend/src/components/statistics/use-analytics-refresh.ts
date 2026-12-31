import { useEffect, useEffectEvent } from "react";

import { followAnalytics } from "@/lib/events";

/** One read per burst: a projection can publish several changes in a row. */
const SETTLE_MS = 2000;

/** Reads again once the statistics catch up with a print or a correction. */
export function useAnalyticsRefresh(refresh: () => void) {
  const settled = useEffectEvent(refresh);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const unsubscribe = followAnalytics(() => {
      clearTimeout(timer);
      timer = setTimeout(() => settled(), SETTLE_MS);
    });
    return () => {
      clearTimeout(timer);
      unsubscribe();
    };
  }, []);
}
