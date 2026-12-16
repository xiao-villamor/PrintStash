import { queryOptions } from "@tanstack/react-query";
import { getFleetHistory, type FleetHistory, type FleetPeriod } from "@/lib/api/analytics";

/**
 * Fleet utilization and state history in the viewer's time zone. Printers
 * analytics and Home read the same entry, so both show one answer.
 */
export function fleetHistoryOptions(period: FleetPeriod, timezone: string) {
  return queryOptions({
    queryKey: ["fleet-analytics-history", period, timezone],
    queryFn: ({ signal }) => getFleetHistory(period, timezone, signal),
    staleTime: 30_000,
  });
}

export function isFleetHistory(
  value: Awaited<ReturnType<typeof getFleetHistory>> | undefined,
): value is FleetHistory {
  return value !== undefined && "t" in value;
}
