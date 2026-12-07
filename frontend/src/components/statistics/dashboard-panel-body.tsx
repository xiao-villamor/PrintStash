import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import {
  bucketFormatter,
  CHART_TICK,
  type BucketStyle,
} from "@/components/statistics/chart-format";
import { TrendChart, type TrendPoint } from "@/components/statistics/trend-chart";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import {
  getBusinessSeries,
  getMetricReport,
  type BusinessMetric,
  type BusinessMetricRow,
  type MetricReportRow,
  type ReportMetric,
} from "@/lib/api/analytics";
import type {
  DashboardMeasure,
  DashboardPanel,
  FigurePanel,
  PrinterPanel,
  TrendPanel,
} from "@/lib/api/dashboards";
import {
  formatMeasure,
  measureMetric,
  measureValue,
  panelTitle,
  printerValues,
} from "@/lib/dashboard-panels";
import { failureCategoryLabel } from "@/lib/failure-categories";
import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import {
  pointChange,
  relativeChange,
  type Change,
  type OverviewWindows,
  type Window,
} from "@/lib/statistics-overview";
import { cn } from "@/lib/utils";

type Unavailable = { status: "unavailable" };
type Step = TrendPanel["step"];

/** Where a measure going up is good news, bad news, or neither. */
const UP_IS = {
  completed_prints: "good",
  failed_prints: "bad",
  success_rate: "good",
  print_hours: "good",
  filament_kg: "neutral",
  print_cost: "bad",
} satisfies Record<DashboardMeasure, "good" | "bad" | "neutral">;

function seriesFilters(window: Window | undefined, step: Step, printerId: number | null) {
  return {
    step,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    weekStart: currentLocale() === "en" ? 6 : 0,
    from: window?.from.toISOString(),
    to: window?.to.toISOString(),
    printer: printerId === null ? undefined : String(printerId),
  };
}

function useSeries(
  metric: BusinessMetric,
  window: Window | undefined,
  step: Step,
  printerId: number | null,
  enabled = true,
) {
  const filters = seriesFilters(window, step, printerId);
  return useQuery({
    queryKey: ["dashboard-series", metric, step, filters.printer, filters.from, filters.to],
    queryFn: ({ signal }) => getBusinessSeries(metric, filters, signal),
    enabled,
    staleTime: 30_000,
  });
}

function useReport(metric: ReportMetric, window: Window | undefined, printerId: number | null) {
  const filters = {
    from: window?.from.toISOString(),
    to: window?.to.toISOString(),
    printer: printerId === null ? undefined : String(printerId),
  };
  return useQuery({
    queryKey: ["dashboard-report", metric, filters.printer, filters.from, filters.to],
    queryFn: ({ signal }) => getMetricReport(metric, filters, signal),
    staleTime: 30_000,
  });
}

function Status<Row>({
  query,
  height,
  children,
}: {
  query: UseQueryResult<{ rows: Row[] } | Unavailable>;
  height: number;
  children: (rows: Row[]) => ReactNode;
}) {
  if (query.isPending) return <Skeleton className="w-full" style={{ height }} />;
  if (query.isError)
    return (
      <ErrorState
        message={uiText("dashboards.panelFailed")}
        retryLabel={uiText("Retry")}
        onRetry={() => void query.refetch()}
      />
    );
  if ("status" in query.data)
    return <p className="py-6 text-sm text-muted-foreground">{uiText("dashboards.unavailable")}</p>;
  return children(query.data.rows);
}

function Empty() {
  return <p className="py-6 text-sm text-muted-foreground">{uiText("No data for this period")}</p>;
}

/** Buckets in date order; a day window counts every day, a printed one or not. */
function points(
  rows: BusinessMetricRow[],
  measure: DashboardMeasure,
  step: Step,
  window: Window | undefined,
  previous: BusinessMetricRow[] | null,
): TrendPoint[] {
  const byBucket = (source: BusinessMetricRow[]) => {
    const buckets = new Map<string, BusinessMetricRow[]>();
    for (const row of source)
      buckets.set(row.keys.bucket, [...(buckets.get(row.keys.bucket) ?? []), row]);
    return buckets;
  };
  const current = byBucket(rows);
  const days =
    step === "day" && window ? window.days : [...current.keys()].sort((a, b) => a.localeCompare(b));
  const earlier = previous ? byBucket(previous) : null;
  return days.map((day, index) => {
    const point: TrendPoint = { day, current: measureValue(current.get(day) ?? [], measure) };
    if (earlier && window) {
      const priorDay = previousDay(window, index);
      point.previous =
        priorDay === null ? null : measureValue(earlier.get(priorDay) ?? [], measure);
    }
    return point;
  });
}

// The previous window has the same number of days, so position matches position.
function previousDay(window: Window, index: number) {
  const day = new Date(window.from);
  day.setDate(day.getDate() - window.days.length + index);
  const y = day.getFullYear();
  const m = String(day.getMonth() + 1).padStart(2, "0");
  const d = String(day.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

function BarTooltip({
  active,
  payload,
  label,
  name,
  formatValue,
  formatBucket,
}: {
  active?: boolean;
  payload?: { payload: TrendPoint }[];
  label?: string;
  name: string;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point || !label) return null;
  return (
    <div className="min-w-44 rounded-lg border bg-popover px-3 py-2 text-sm text-popover-foreground shadow-md">
      <div className="mb-1.5 font-semibold">{formatBucket(label, "long")}</div>
      <div className="flex items-center gap-2">
        <span aria-hidden className="size-2 rounded-sm bg-chart-blue" />
        <span className="flex-1">{name}</span>
        <span className="font-mono font-semibold tabular-nums">
          {point.current === null ? "—" : formatValue(point.current)}
        </span>
      </div>
    </div>
  );
}

function BarsChart({
  data,
  label,
  height,
  formatValue,
  formatBucket,
}: {
  data: TrendPoint[];
  label: string;
  height: number;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
}) {
  return (
    <figure aria-label={label} className="m-0">
      <ResponsiveContainer width="100%" height={height}>
        <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
          <XAxis
            dataKey="day"
            tickFormatter={(day: string) => formatBucket(day, "short")}
            tickLine={false}
            axisLine={false}
            minTickGap={24}
            tick={CHART_TICK}
          />
          <YAxis
            width={52}
            tickLine={false}
            axisLine={false}
            tick={CHART_TICK}
            tickFormatter={(value: number) => formatValue(value)}
          />
          <Tooltip
            isAnimationActive={false}
            cursor={{ fill: "var(--muted)", opacity: 0.6 }}
            content={
              <BarTooltip name={label} formatValue={formatValue} formatBucket={formatBucket} />
            }
          />
          <Bar
            dataKey="current"
            fill="var(--chart-1)"
            radius={[2, 2, 0, 0]}
            isAnimationActive={false}
          />
        </BarChart>
      </ResponsiveContainer>
    </figure>
  );
}

function TrendBody({
  panel,
  windows,
  currency,
  height,
}: {
  panel: TrendPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  height: number;
}) {
  const metric = measureMetric(panel.measure);
  const comparing = panel.step === "day" && panel.chart === "line" && windows !== null;
  const current = useSeries(metric, windows?.current, panel.step, panel.printer_id);
  const previous = useSeries(metric, windows?.previous, panel.step, panel.printer_id, comparing);
  const format = (value: number) => formatMeasure(panel.measure, value, currency);
  const formatBucket = bucketFormatter(panel.step);
  const label = panelTitle(panel);
  return (
    <Status query={current} height={height}>
      {(rows) => {
        if (!rows.length) return <Empty />;
        const prior =
          comparing && previous.data && "rows" in previous.data ? previous.data.rows : null;
        const data = points(rows, panel.measure, panel.step, windows?.current, prior);
        return panel.chart === "bars" ? (
          <BarsChart
            data={data}
            label={label}
            height={height}
            formatValue={format}
            formatBucket={formatBucket}
          />
        ) : (
          <TrendChart
            points={data}
            label={label}
            comparing={prior !== null}
            seriesLabel={label}
            formatValue={format}
            formatBucket={formatBucket}
            domain={panel.measure === "success_rate" ? [0, 1] : undefined}
            allowDecimals={
              panel.measure !== "completed_prints" && panel.measure !== "failed_prints"
            }
            height={height}
          />
        );
      }}
    </Status>
  );
}

function ChangeLine({ change, measure }: { change: Change | null; measure: DashboardMeasure }) {
  if (!change)
    return (
      <span className="text-xs text-muted-foreground">{uiText("dashboards.noComparison")}</span>
    );
  const sign = change.amount > 0 ? "+" : change.amount < 0 ? "−" : "";
  const amount = formatNumber(Math.abs(change.amount), { maximumFractionDigits: 1 });
  const shown = change.unit === "points" ? `${sign}${amount} pp` : `${sign}${amount}%`;
  const verdict =
    change.trend === "flat" || UP_IS[measure] === "neutral"
      ? "neutral"
      : (change.trend === "up") === (UP_IS[measure] === "good")
        ? "good"
        : "bad";
  return (
    <span className="text-xs text-muted-foreground">
      <span
        className={cn(
          "font-mono tabular-nums",
          verdict === "good" && "text-success",
          verdict === "bad" && "text-destructive",
        )}
      >
        {shown}
      </span>{" "}
      {uiText("dashboards.vsPrevious")}
    </span>
  );
}

function FigureBody({
  panel,
  windows,
  currency,
}: {
  panel: FigurePanel;
  windows: OverviewWindows | null;
  currency: string | null;
}) {
  const metric = measureMetric(panel.measure);
  const current = useSeries(metric, windows?.current, "month", panel.printer_id);
  const previous = useSeries(
    metric,
    windows?.previous,
    "month",
    panel.printer_id,
    windows !== null,
  );
  return (
    <Status query={current} height={56}>
      {(rows) => {
        const value = measureValue(rows, panel.measure);
        const prior =
          previous.data && "rows" in previous.data
            ? measureValue(previous.data.rows, panel.measure)
            : null;
        const change =
          panel.measure === "success_rate"
            ? pointChange(value, prior)
            : relativeChange(value, prior);
        return (
          <div className="flex flex-col gap-1 py-1">
            <span className="font-mono text-2xl font-semibold tabular-nums">
              {value === null ? "—" : formatMeasure(panel.measure, value, currency)}
            </span>
            <ChangeLine change={windows ? change : null} measure={panel.measure} />
          </div>
        );
      }}
    </Status>
  );
}

interface BarRow {
  key: string;
  label: string;
  value: number;
  shown: string;
}

function BarList({
  rows,
  label,
  max,
  limit,
}: {
  rows: BarRow[];
  label: string;
  max?: number;
  limit: number;
}) {
  const shown = rows.filter((row) => row.value > 0).slice(0, limit);
  if (!shown.length) return <Empty />;
  const scale = max ?? Math.max(...shown.map((row) => row.value));
  return (
    <ol aria-label={label} className="flex flex-col gap-2.5 py-1">
      {shown.map((row) => (
        <li
          key={row.key}
          className="grid grid-cols-[minmax(0,7rem)_minmax(0,1fr)_auto] items-center gap-3 text-sm"
        >
          <span className="truncate" title={row.label}>
            {row.label}
          </span>
          <span aria-hidden className="h-1.5 rounded-full bg-muted">
            <span
              className="block h-full rounded-full bg-chart-blue"
              style={{ width: `${Math.max(2, (row.value / scale) * 100)}%` }}
            />
          </span>
          <span className="font-mono text-xs tabular-nums text-muted-foreground">{row.shown}</span>
        </li>
      ))}
    </ol>
  );
}

function PrinterBody({
  panel,
  windows,
  currency,
  limit,
}: {
  panel: PrinterPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  limit: number;
}) {
  const query = useSeries("monthly_printer_totals", windows?.current, "month", null);
  return (
    <Status query={query} height={96}>
      {(rows) => (
        <BarList
          label={panelTitle(panel)}
          limit={limit}
          max={panel.measure === "success_rate" ? 1 : undefined}
          rows={printerValues(rows, panel.measure).map((printer) => ({
            key: String(printer.id),
            label: printer.name || uiText("dashboards.unknownPrinter"),
            value: printer.value ?? 0,
            shown:
              printer.value === null ? "—" : formatMeasure(panel.measure, printer.value, currency),
          }))}
        />
      )}
    </Status>
  );
}

function measured(row: MetricReportRow, name: string) {
  const value = row.values[name];
  return value && "value" in value ? (value.value ?? 0) : 0;
}

function CausesBody({
  panel,
  windows,
  limit,
}: {
  panel: DashboardPanel & { kind: "failure_causes" };
  windows: OverviewWindows | null;
  limit: number;
}) {
  const query = useReport("failures_by_category", windows?.current, panel.printer_id);
  return (
    <Status query={query} height={96}>
      {(rows) => (
        <BarList
          label={panelTitle(panel)}
          limit={limit}
          rows={rows
            .map((row) => {
              const category = String(row.keys.failure_category ?? "unknown");
              const count = measured(row, "failed");
              return {
                key: category,
                label: failureCategoryLabel(category) ?? category,
                value: count,
                shown: formatNumber(count),
              };
            })
            .sort((left, right) => right.value - left.value)}
        />
      )}
    </Status>
  );
}

function MaterialsBody({
  panel,
  windows,
  limit,
}: {
  panel: DashboardPanel & { kind: "materials" };
  windows: OverviewWindows | null;
  limit: number;
}) {
  const query = useReport("material_consumption", windows?.current, panel.printer_id);
  return (
    <Status query={query} height={96}>
      {(rows) => (
        <BarList
          label={panelTitle(panel)}
          limit={limit}
          rows={rows
            .map((row) => {
              const type = row.keys.material_type;
              const brand = row.keys.material_brand;
              const name = type ? String(type) : uiText("dashboards.unknownMaterial");
              const kg = measured(row, "filament_kg");
              return {
                key: `${type ?? ""}|${brand ?? ""}`,
                label: brand ? `${name} · ${brand}` : name,
                value: kg,
                shown: formatMeasure("filament_kg", kg, null),
              };
            })
            .sort((left, right) => right.value - left.value)}
        />
      )}
    </Status>
  );
}

/**
 * What a panel shows, read from the statistics catalog for the period. A
 * preview is the same reading drawn smaller.
 */
export function DashboardPanelBody({
  panel,
  windows,
  currency,
  preview = false,
}: {
  panel: DashboardPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  preview?: boolean;
}) {
  const height = preview ? 96 : 200;
  const limit = preview ? 3 : 8;
  switch (panel.kind) {
    case "trend":
      return <TrendBody panel={panel} windows={windows} currency={currency} height={height} />;
    case "figure":
      return <FigureBody panel={panel} windows={windows} currency={currency} />;
    case "by_printer":
      return <PrinterBody panel={panel} windows={windows} currency={currency} limit={limit} />;
    case "failure_causes":
      return <CausesBody panel={panel} windows={windows} limit={limit} />;
    case "materials":
      return <MaterialsBody panel={panel} windows={windows} limit={limit} />;
  }
}
