import { keepPreviousData, useQueries } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { CHART_TICK, type BucketStyle } from "@/components/statistics/chart-format";
import { TrendChart, type TrendPoint } from "@/components/statistics/trend-chart";
import { inputClasses } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  getBusinessSeries,
  type BusinessMetric,
  type BusinessMetricRow,
  type BusinessSeriesFilter,
} from "@/lib/api/analytics";
import { formatCurrency } from "@/lib/currency";
import { followAnalytics } from "@/lib/events";
import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { cn } from "@/lib/utils";
import type { PrintStatisticsRead } from "@/types";

const PERIODS = ["7d", "30d", "90d", "1y", "all", "custom"] as const;
const METRICS: readonly BusinessMetric[] = [
  "print_outcomes",
  "success_rate",
  "print_cost",
  "print_filament_kg",
];
const DAYS = { "7d": 7, "30d": 30, "90d": 90, "1y": 365 };
type Step = "day" | "week" | "month";
type Outcome = "completed" | "failed" | "cancelled";
// Finished work in the main series colour; failures in the danger colour; a
// cancellation is neither, so it stays a quiet grey.
const OUTCOMES = [
  { key: "completed", labelKey: "Completed", fill: "var(--chart-1)", swatch: "bg-chart-blue" },
  { key: "failed", labelKey: "Failed", fill: "var(--destructive)", swatch: "bg-destructive" },
  {
    key: "cancelled",
    labelKey: "Cancelled",
    fill: "var(--muted-foreground)",
    swatch: "bg-muted-foreground",
  },
] as const satisfies readonly { key: Outcome; labelKey: string; fill: string; swatch: string }[];

function bucketFormatter(step: Step) {
  return (bucket: string, style: BucketStyle) => {
    const date = new Date(`${bucket}T00:00:00`);
    if (step === "month") {
      return new Intl.DateTimeFormat(currentLocale(), {
        month: style === "long" ? "long" : "short",
        year: style === "long" ? "numeric" : "2-digit",
      }).format(date);
    }
    const day = new Intl.DateTimeFormat(currentLocale(), {
      month: "short",
      day: "numeric",
      ...(style === "long" && step === "day" && { weekday: "short", year: "numeric" }),
    }).format(date);
    return step === "week" && style === "long" ? uiText("stats.weekOf", { date: day }) : day;
  };
}

function value(row: BusinessMetricRow, name: string) {
  const metric = row.values[name];
  if (!metric) return null;
  if ("value" in metric) return metric.value;
  return metric.denominator ? (100 * metric.numerator) / metric.denominator : null;
}

interface OutcomeBucket {
  bucket: string;
  completed: number;
  failed: number;
  cancelled: number;
}

function OutcomeTooltip({
  active,
  payload,
  label,
  formatBucket,
}: {
  active?: boolean;
  payload?: { payload: OutcomeBucket }[];
  label?: string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point || !label) return null;
  const decided = point.completed + point.failed;
  return (
    <div className="min-w-48 rounded-lg border bg-popover px-3 py-2 text-sm text-popover-foreground shadow-md">
      <div className="mb-1.5 font-semibold">{formatBucket(label, "long")}</div>
      {OUTCOMES.map(({ key, labelKey, swatch }) => (
        <div key={key} className="flex items-center gap-2">
          <span aria-hidden className={cn("size-2 rounded-sm", swatch)} />
          <span className="flex-1">{uiText(labelKey)}</span>
          <span className="font-mono tabular-nums">{formatNumber(point[key])}</span>
        </div>
      ))}
      {decided > 0 && (
        <div className="mt-1.5 flex justify-between gap-2 border-t pt-1.5 text-muted-foreground">
          <span>{uiText("stats.seriesSuccess")}</span>
          <span className="font-mono tabular-nums">
            {formatNumber(point.completed / decided, {
              style: "percent",
              maximumFractionDigits: 1,
            })}
          </span>
        </div>
      )}
    </div>
  );
}

function OutcomesPanel({ rows, step }: { rows: OutcomeBucket[]; step: Step }) {
  const formatBucket = bucketFormatter(step);
  const totals = Object.fromEntries(
    OUTCOMES.map(({ key }) => [key, rows.reduce((sum, row) => sum + row[key], 0)]),
  );
  return (
    <StatsPanel
      title={uiText("stats.seriesOutcomes")}
      status={
        <ul className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {OUTCOMES.map(({ key, labelKey, swatch }) => (
            <li key={key} className="flex items-center gap-1.5">
              <span aria-hidden className={cn("size-2 rounded-sm", swatch)} />
              {uiText(labelKey)}
              <span className="font-mono text-foreground tabular-nums">
                {formatNumber(totals[key] ?? 0)}
              </span>
            </li>
          ))}
        </ul>
      }
    >
      <figure aria-label={uiText("stats.seriesOutcomes")} className="m-0 px-2 pb-2 pt-3">
        <ResponsiveContainer width="100%" height={240}>
          <BarChart data={rows} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barGap={0}>
            <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
            <XAxis
              dataKey="bucket"
              tickFormatter={(bucket: string) => formatBucket(bucket, "short")}
              tickLine={false}
              axisLine={false}
              minTickGap={32}
              tick={CHART_TICK}
            />
            <YAxis
              allowDecimals={false}
              width={36}
              tickLine={false}
              axisLine={false}
              tick={CHART_TICK}
            />
            <Tooltip
              isAnimationActive={false}
              cursor={{ fill: "var(--muted)", opacity: 0.5 }}
              content={<OutcomeTooltip formatBucket={formatBucket} />}
            />
            {OUTCOMES.map(({ key, labelKey, fill }) => (
              <Bar
                key={key}
                dataKey={key}
                name={uiText(labelKey)}
                stackId="outcomes"
                fill={fill}
                fillOpacity={key === "cancelled" ? 0.45 : 1}
                maxBarSize={22}
                isAnimationActive={false}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </figure>
    </StatsPanel>
  );
}

function MeasurePanel({
  title,
  summary,
  points,
  step,
  formatValue,
  domain,
}: {
  title: string;
  /** The whole range in one figure, such as its success rate or total cost. */
  summary: string;
  points: TrendPoint[];
  step: Step;
  formatValue: (value: number) => string;
  domain?: [number, number];
}) {
  return (
    <StatsPanel
      title={title}
      status={
        <span className="font-mono text-sm font-semibold text-foreground tabular-nums">
          {summary}
        </span>
      }
    >
      <div className="px-2 pb-2 pt-3">
        <TrendChart
          points={points}
          label={title}
          comparing={false}
          seriesLabel={title}
          formatValue={formatValue}
          formatBucket={bucketFormatter(step)}
          domain={domain}
          height={180}
          allowDecimals
        />
      </div>
    </StatsPanel>
  );
}

function FilterSelect({
  label,
  value: selected,
  onChange,
  children,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  children: ReactNode;
}) {
  return (
    <label className="flex items-center gap-2 text-xs text-muted-foreground">
      {label}
      <select
        className={cn(inputClasses, "h-8 w-auto text-sm text-foreground")}
        value={selected}
        onChange={(event) => onChange(event.target.value)}
      >
        {children}
      </select>
    </label>
  );
}

export function StatisticsSeries({
  stats,
  currency = null,
}: {
  stats: PrintStatisticsRead | undefined;
  currency?: string | null;
}) {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const period = PERIODS.find((option) => option === params.get("range")) ?? "30d";
  const defaultStep = period === "all" || period === "1y" ? "month" : "day";
  const step: Step =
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
  const outcomeRows: OutcomeBucket[] = rowsFrom(outcomes).map((row) => ({
    bucket: row.keys.bucket,
    completed: value(row, "completed") ?? 0,
    failed: value(row, "failed") ?? 0,
    cancelled: value(row, "cancelled") ?? 0,
  }));
  const pointsOf = (result: typeof outcomes, measure: string): TrendPoint[] =>
    rowsFrom(result).map((row) => ({ day: row.keys.bucket, current: value(row, measure) }));
  const sum = (points: TrendPoint[]) =>
    points.reduce((total, point) => total + (point.current ?? 0), 0);
  const completed = outcomeRows.reduce((total, row) => total + row.completed, 0);
  const decided = completed + outcomeRows.reduce((total, row) => total + row.failed, 0);
  const successPoints = pointsOf(success, "success_rate");
  const costPoints = pointsOf(cost, "total_cost");
  const filamentPoints = pointsOf(filament, "filament_kg");
  const lowestRate = Math.min(
    ...successPoints.flatMap((point) => (point.current === null ? [] : [point.current])),
  );
  const percent = (rate: number) => formatNumber(rate / 100, { style: "percent" });
  const money = (amount: number) =>
    currency === null
      ? formatNumber(amount, { maximumFractionDigits: 2 })
      : formatCurrency(amount, currency);
  const kilograms = (amount: number) =>
    `${formatNumber(amount, { maximumFractionDigits: amount < 10 ? 2 : 1 })} kg`;
  const ready = responses.some((result) => result.data && "rows" in result.data);
  return (
    <section aria-label={uiText("stats.series")} className="space-y-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <FilterSelect
          label={uiText("Range")}
          value={period}
          onChange={(next) => update("range", next)}
        >
          {PERIODS.map((item) => (
            <option key={item} value={item}>
              {item === "all" ? uiText("All") : item === "custom" ? uiText("Custom") : item}
            </option>
          ))}
        </FilterSelect>
        {period === "custom" && (
          <>
            <label className="flex items-center gap-2 text-xs text-muted-foreground">
              {uiText("stats.seriesFrom")}
              <input
                type="date"
                className={cn(inputClasses, "h-8 w-auto text-sm text-foreground")}
                value={customFrom}
                onChange={(event) => update("from", event.target.value)}
              />
            </label>
            <label className="flex items-center gap-2 text-xs text-muted-foreground">
              {uiText("stats.seriesTo")}
              <input
                type="date"
                className={cn(inputClasses, "h-8 w-auto text-sm text-foreground")}
                value={customTo}
                onChange={(event) => update("to", event.target.value)}
              />
            </label>
          </>
        )}
        <FilterSelect label={uiText("Step")} value={step} onChange={(next) => update("step", next)}>
          <option value="day">{uiText("stats.seriesDay")}</option>
          <option value="week">{uiText("stats.seriesWeek")}</option>
          <option value="month">{uiText("stats.seriesMonth")}</option>
        </FilterSelect>
        <span aria-hidden className="hidden h-5 border-l sm:block" />
        {filters.map(({ key, labelKey, options }) => (
          <FilterSelect
            key={key}
            label={uiText(labelKey)}
            value={params.get(key) ?? ""}
            onChange={(next) => update(key, next)}
          >
            <option value="">{uiText("All")}</option>
            {options.map((item) => (
              <option key={item.value} value={item.value}>
                {item.text}
              </option>
            ))}
          </FilterSelect>
        ))}
      </div>
      {!ready && enabled && responses.some((result) => result.isLoading) && (
        <div className="space-y-4">
          <Skeleton className="h-72" />
          <div className="grid gap-4 lg:grid-cols-3">
            <Skeleton className="h-56" />
            <Skeleton className="h-56" />
            <Skeleton className="h-56" />
          </div>
        </div>
      )}
      {!ready && enabled && responses.every((result) => !result.isFetching) && (
        <p className="rounded-lg border bg-card px-4 py-6 text-sm text-muted-foreground">
          {uiText("stats.seriesUnavailable")}
        </p>
      )}
      {ready && (
        <div
          className={cn("space-y-4", responses.some((result) => result.isFetching) && "opacity-60")}
        >
          <OutcomesPanel rows={outcomeRows} step={step} />
          <div className="grid gap-4 lg:grid-cols-3">
            <MeasurePanel
              title={uiText("stats.seriesSuccess")}
              summary={decided ? percent((100 * completed) / decided) : "—"}
              points={successPoints}
              step={step}
              formatValue={percent}
              domain={[
                Number.isFinite(lowestRate)
                  ? Math.max(0, Math.floor(lowestRate / 10) * 10 - 10)
                  : 0,
                100,
              ]}
            />
            <MeasurePanel
              title={uiText("Cost")}
              summary={money(sum(costPoints))}
              points={costPoints}
              step={step}
              formatValue={money}
            />
            <MeasurePanel
              title={uiText("Filament")}
              summary={kilograms(sum(filamentPoints))}
              points={filamentPoints}
              step={step}
              formatValue={kilograms}
            />
          </div>
        </div>
      )}
    </section>
  );
}
