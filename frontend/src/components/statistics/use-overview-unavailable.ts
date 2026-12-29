import { useSeries } from "@/components/statistics/catalog-queries";
import { UNSCOPED } from "@/lib/dashboard-scope";
import { overviewWindows } from "@/lib/statistics-overview";
import type { StatsRange } from "@/lib/stats-range";

/**
 * Whether there is no analytics projection, so the page shows the legacy overview.
 * The default overview's first chart reads the same series, so asking costs nothing extra.
 */
export function useOverviewUnavailable(range: StatsRange, enabled = true): boolean {
  const windows = overviewWindows(range, new Date());
  const probe = useSeries(
    "print_outcomes",
    windows?.current,
    windows ? "day" : "month",
    UNSCOPED,
    enabled,
  );
  return probe.data !== undefined && "status" in probe.data;
}
