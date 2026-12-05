import { keepPreviousData, useQueries } from "@tanstack/react-query";
import { useEffect } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { AnalyticsSparkline } from "@/components/analytics-sparkline";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { inputClasses } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  getBusinessSeries,
  type BusinessMetric,
  type BusinessMetricRow,
  type BusinessSeriesFilter,
} from "@/lib/api/analytics";
import { followAnalytics } from "@/lib/events";
import { currentLocale, uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import type { PrintStatisticsRead } from "@/types";

const PERIODS = ["7d", "30d", "90d", "1y", "all", "custom"] as const;
const METRICS: readonly BusinessMetric[] = [
  "print_outcomes",
  "success_rate",
  "print_cost",
  "print_filament_kg",
];
const DAYS = { "7d": 7, "30d": 30, "90d": 90, "1y": 365 };
const OUTCOMES = [
  { key: "completed", labelKey: "Completed", color: "var(--chart-1)" },
  { key: "failed", labelKey: "Failed", color: "var(--chart-4)" },
  { key: "cancelled", labelKey: "Cancelled", color: "var(--chart-3)" },
] as const;

function formatBusinessDate(bucket: string) {
  return new Intl.DateTimeFormat(currentLocale(), {
    month: "short",
    day: "numeric",
    year: "numeric",
  }).format(new Date(`${bucket}T00:00:00`));
}

function value(row: BusinessMetricRow, name: string) {
  const metric = row.values[name];
  if (!metric) return null;
  if ("value" in metric) return metric.value;
  return metric.denominator ? (100 * metric.numerator) / metric.denominator : null;
}

function MetricPanel({
  title,
  rows,
  measure,
  suffix,
}: {
  title: string;
  rows: BusinessMetricRow[];
  measure: string;
  suffix?: string;
}) {
  const data = rows.map((row) => ({
    bucket: row.keys.bucket,
    value: value(row, measure),
    n: row.values[measure]?.n,
  }));
  const total = data.reduce((sum, item) => sum + (item.n ?? 0), 0);
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent>
        <p className="text-xs text-muted-foreground">
          {uiText("stats.seriesSample", { count: total })}
        </p>
        <ResponsiveContainer width="100%" height={220}>
          <LineChart data={data}>
            <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
            <XAxis dataKey="bucket" minTickGap={28} tickFormatter={formatBusinessDate} />
            <YAxis unit={suffix} />
            <Tooltip
              formatter={(numeric) => [numeric, title]}
              labelFormatter={(label) => {
                const point = data.find((item) => item.bucket === label);
                return point ? `${formatBusinessDate(point.bucket)} · n = ${point.n ?? 0}` : "";
              }}
            />
            <Line
              dataKey="value"
              stroke="var(--chart-1)"
              dot={false}
              connectNulls={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </CardContent>
    </Card>
  );
}

export function StatisticsSeries({ stats }: { stats: PrintStatisticsRead | undefined }) {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const period = PERIODS.find((option) => option === params.get("range")) ?? "30d";
  const defaultStep = period === "all" || period === "1y" ? "month" : "day";
  const step =
    (["day", "week", "month"] as const).find((item) => item === params.get("step")) ?? defaultStep;
  const customFrom = params.get("from") ?? "";
  const customTo = params.get("to") ?? "";
  const firstDay = new Date(`${customFrom}T00:00:00`);
  const lastDay = new Date(`${customTo}T00:00:00`);
  const validCustom =
    Number.isFinite(firstDay.getTime()) &&
    Number.isFinite(lastDay.getTime()) &&
    firstDay <= lastDay;
  const getFilters = (): BusinessSeriesFilter => {
    const now = new Date();
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const weekStart = currentLocale() === "en" ? 6 : 0;
    const filters: BusinessSeriesFilter = {
      step,
      timezone: tz,
      weekStart,
    };
    if (period === "custom" && validCustom) {
      filters.from = firstDay.toISOString();
      const last = new Date(lastDay);
      last.setDate(last.getDate() + 1);
      filters.to = last.toISOString();
    } else if (period !== "all" && period !== "custom") {
      const first = new Date(now);
      first.setDate(first.getDate() - DAYS[period]);
      filters.from = first.toISOString();
      filters.to = now.toISOString();
    }
    const printer = params.get("printer");
    const collection = params.get("collection");
    const material = params.get("material");
    if (printer) filters.printer = printer;
    if (collection) filters.collection = collection;
    if (material) filters.material = material;
    return filters;
  };
  const enabled = period !== "custom" || validCustom;
  const [outcomes, success, cost, filament] = useQueries({
    queries: METRICS.map((metric) => ({
      queryKey: ["business-analytics-series", metric, params.toString(), currentLocale()],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        getBusinessSeries(metric, getFilters(), signal),
      placeholderData: keepPreviousData,
      enabled,
      staleTime: 30_000,
      refetchOnWindowFocus: false,
    })),
  });
  const refetchers = [outcomes.refetch, success.refetch, cost.refetch, filament.refetch];
  const [refreshOutcomes, refreshSuccess, refreshCost, refreshFilament] = refetchers;
  useEffect(() => {
    if (!enabled) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const unsubscribe = followAnalytics(() => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        for (const refresh of [refreshOutcomes, refreshSuccess, refreshCost, refreshFilament])
          void refresh({ cancelRefetch: false });
      }, 2000);
    });
    return () => {
      clearTimeout(timer);
      unsubscribe();
    };
  }, [enabled, refreshOutcomes, refreshSuccess, refreshCost, refreshFilament]);

  function update(key: string, nextValue: string) {
    const next = new URLSearchParams(params);
    if (nextValue) next.set(key, nextValue);
    else next.delete(key);
    router.replace(`${pathname}?${next}`, { resetScroll: false });
  }
  const filters = [
    {
      key: "printer",
      labelKey: "Printer",
      options: (stats?.top_printers ?? []).flatMap((item) =>
        item.printer_id === null ? [] : [{ value: String(item.printer_id), text: item.name }],
      ),
    },
    {
      key: "material",
      labelKey: "Material",
      options: [
        ...new Set(
          stats?.top_filaments.flatMap((item) =>
            item.material_type ? [item.material_type] : [],
          ) ?? [],
        ),
      ].map((text) => ({ value: text, text })),
    },
    {
      key: "collection",
      labelKey: "Collection",
      options: (stats?.top_collections ?? []).flatMap((item) =>
        item.collection_id === null ? [] : [{ value: String(item.collection_id), text: item.name }],
      ),
    },
  ] as const;
  const responses = [outcomes, success, cost, filament];
  const rowsFrom = (result: typeof outcomes) =>
    result.data && "rows" in result.data ? result.data.rows : [];
  const outcomeRows = rowsFrom(outcomes).map((row) => ({
    bucket: row.keys.bucket,
    completed: value(row, "completed"),
    failed: value(row, "failed"),
    cancelled: value(row, "cancelled"),
  }));
  const ready = responses.some((result) => result.data && "rows" in result.data);
  return (
    <section aria-label={uiText("stats.series")} className="space-y-4">
      <div className="flex flex-wrap gap-3">
        <label className="grid gap-1 text-xs">
          {uiText("Range")}
          <select
            className={inputClasses}
            value={period}
            onChange={(event) => update("range", event.target.value)}
          >
            {PERIODS.map((item) => (
              <option key={item} value={item}>
                {item === "all" ? uiText("All") : item === "custom" ? uiText("Custom") : item}
              </option>
            ))}
          </select>
        </label>
        {period === "custom" && (
          <>
            <label className="grid gap-1 text-xs">
              {uiText("stats.seriesFrom")}
              <input
                type="date"
                className={inputClasses}
                value={customFrom}
                onChange={(event) => update("from", event.target.value)}
              />
            </label>
            <label className="grid gap-1 text-xs">
              {uiText("stats.seriesTo")}
              <input
                type="date"
                className={inputClasses}
                value={customTo}
                onChange={(event) => update("to", event.target.value)}
              />
            </label>
          </>
        )}
        <label className="grid gap-1 text-xs">
          {uiText("Step")}
          <select
            className={inputClasses}
            value={step}
            onChange={(event) => update("step", event.target.value)}
          >
            <option value="day">{uiText("stats.seriesDay")}</option>
            <option value="week">{uiText("stats.seriesWeek")}</option>
            <option value="month">{uiText("stats.seriesMonth")}</option>
          </select>
        </label>
        {filters.map(({ key, labelKey, options }) => (
          <label key={key} className="grid gap-1 text-xs">
            {uiText(labelKey)}
            <select
              className={inputClasses}
              value={params.get(key) ?? ""}
              onChange={(event) => update(key, event.target.value)}
            >
              <option value="">{uiText("All")}</option>
              {options.map((item) => (
                <option key={item.value} value={item.value}>
                  {item.text}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      {!ready && enabled && responses.some((result) => result.isLoading) && (
        <Skeleton className="h-52" />
      )}
      {!ready && enabled && responses.every((result) => !result.isFetching) && (
        <p className="text-sm text-muted-foreground">{uiText("stats.seriesUnavailable")}</p>
      )}
      {ready && (
        <div
          className={
            responses.some((result) => result.isFetching) ? "space-y-4 opacity-60" : "space-y-4"
          }
        >
          <Card>
            <CardHeader>
              <CardTitle>{uiText("stats.seriesOutcomes")}</CardTitle>
            </CardHeader>
            <CardContent>
              <ResponsiveContainer width="100%" height={220}>
                <BarChart data={outcomeRows}>
                  <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
                  <XAxis dataKey="bucket" minTickGap={28} tickFormatter={formatBusinessDate} />
                  <YAxis allowDecimals={false} />
                  <Tooltip labelFormatter={(label) => formatBusinessDate(String(label))} />
                  {OUTCOMES.map(({ key, labelKey, color }) => (
                    <Bar
                      key={key}
                      dataKey={key}
                      name={uiText(labelKey)}
                      stackId="outcomes"
                      fill={color}
                      isAnimationActive={false}
                    />
                  ))}
                </BarChart>
              </ResponsiveContainer>
            </CardContent>
          </Card>
          <div className="grid gap-4 lg:grid-cols-3">
            <MetricPanel
              title={uiText("stats.seriesSuccess")}
              rows={rowsFrom(success)}
              measure="success_rate"
              suffix="%"
            />
            <MetricPanel title={uiText("Cost")} rows={rowsFrom(cost)} measure="total_cost" />
            <MetricPanel
              title={uiText("Filament")}
              rows={rowsFrom(filament)}
              measure="filament_kg"
              suffix=" kg"
            />
          </div>
          <div className="max-w-40">
            <AnalyticsSparkline
              values={rowsFrom(success).map((row) => value(row, "success_rate"))}
              label={uiText("stats.seriesSuccess")}
            />
          </div>
        </div>
      )}
    </section>
  );
}
