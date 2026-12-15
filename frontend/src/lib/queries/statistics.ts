import { queryOptions } from "@tanstack/react-query";
import { getPrintStatistics } from "@/lib/api/statistics";
import { statsRangeKey, statsWindow, type StatsRange } from "@/lib/stats-range";
import { queryKeys } from "@/lib/query-client";

export const statisticsKeys = {
  all: ["print-stats"] as const,
  period: queryKeys.printStats,
};

export function printStatisticsOptions(
  range: StatsRange,
  read: typeof getPrintStatistics = getPrintStatistics,
) {
  return queryOptions({
    queryKey: statisticsKeys.period(statsRangeKey(range)),
    queryFn: ({ signal }) => read(statsWindow(range, new Date()), { signal }),
  });
}
