/**
 * Catalog reads shared by every Statistics panel. Panels that ask the same
 * question share one query, so a dashboard reads each series once.
 */
import { useQuery } from "@tanstack/react-query";

import {
  getBusinessSeries,
  getMetricReport,
  type BusinessMetric,
  type RankingCut,
  type ReportMetric,
} from "@/lib/api/analytics";
import { scopeFilters, type PanelScope } from "@/lib/dashboard-scope";
import { currentLocale } from "@/lib/locale";
import type { Window } from "@/lib/statistics-overview";

export type CalendarStep = "day" | "week" | "month";

export function useSeries(
  metric: BusinessMetric,
  window: Window | undefined,
  step: CalendarStep,
  scope: PanelScope,
  enabled = true,
) {
  const filters = {
    step,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    weekStart: currentLocale() === "en" ? 6 : 0,
    from: window?.from.toISOString(),
    to: window?.to.toISOString(),
    ...scopeFilters(scope),
  };
  return useQuery({
    queryKey: ["dashboard-series", metric, filters],
    queryFn: ({ signal }) => getBusinessSeries(metric, filters, signal),
    enabled,
    staleTime: 30_000,
  });
}

export function useReport(
  metric: ReportMetric,
  window: Window | undefined,
  scope: PanelScope,
  { enabled = true, cut }: { enabled?: boolean; cut?: RankingCut } = {},
) {
  const filters = {
    from: window?.from.toISOString(),
    to: window?.to.toISOString(),
    ...scopeFilters(scope),
  };
  return useQuery({
    queryKey: ["dashboard-report", metric, filters, cut],
    queryFn: ({ signal }) => getMetricReport(metric, filters, signal, cut),
    enabled,
    staleTime: 30_000,
  });
}
