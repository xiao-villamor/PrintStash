import { queryOptions, useQueries } from "@tanstack/react-query";

import type { RankingOrder } from "@/components/statistics/ranking-order";
import { getMetricReport, type RankingSort, type ReportMetric } from "@/lib/api/analytics";
import { overviewWindows } from "@/lib/statistics-overview";
import type { StatsRange } from "@/lib/stats-range";

export type LibraryMetric = "top_models" | "collection_totals";

export interface Period {
  from: string | undefined;
  to: string | undefined;
}

const LEADING_ROWS = 50;

export function reportQuery(metric: ReportMetric, { from, to }: Period) {
  return queryOptions({
    queryKey: ["statistics-rankings", metric, from, to],
    queryFn: ({ signal }) => getMetricReport(metric, { from, to }, signal),
    staleTime: 30_000,
  });
}

export function leadingQuery(
  metric: LibraryMetric,
  { from, to }: Period,
  direction: RankingOrder["direction"] = "desc",
  sortBy?: RankingSort,
) {
  return queryOptions({
    queryKey: ["statistics-rankings", metric, from, to, sortBy ?? null, direction],
    queryFn: ({ signal }) =>
      getMetricReport(metric, { from, to }, signal, { limit: LEADING_ROWS, sortBy, direction }),
    staleTime: 30_000,
  });
}

/**
 * What Rankings shows for the period. `unavailable` tells that there is no
 * analytics projection, so the page shows the legacy rankings and their controls.
 */
export function useRankingReads(range: StatsRange, enabled = true) {
  const windows = overviewWindows(range, new Date());
  const period = {
    from: windows?.current.from.toISOString(),
    to: windows?.current.to.toISOString(),
  };
  const reads = useQueries({
    queries: [
      { ...leadingQuery("top_models", period), enabled },
      { ...reportQuery("monthly_printer_totals", period), enabled },
      { ...reportQuery("material_consumption", period), enabled },
      { ...leadingQuery("collection_totals", period), enabled },
    ],
  });
  const unavailable = reads.some((read) => read.data !== undefined && "status" in read.data);
  return { reads, period, unavailable };
}
