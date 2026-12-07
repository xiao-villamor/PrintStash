import { useQueries, useQuery } from "@tanstack/react-query";
import { useEffect, type ReactNode } from "react";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { TrendChart } from "@/components/statistics/trend-chart";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import {
  getBusinessSeries,
  getMetricReport,
  type BusinessMetric,
  type BusinessMetricRow,
  type MetricReportRow,
} from "@/lib/api/analytics";
import type { StatsPeriod } from "@/lib/api";
import { formatCurrency } from "@/lib/currency";
import { failureCategoryLabel } from "@/lib/failure-categories";
import {
  outcomeDays,
  overviewWindows,
  pointChange,
  printerSummaries,
  relativeChange,
  successRate,
  total,
  type PrinterSummary,
  type Window,
} from "@/lib/statistics-overview";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { currentLocale, uiText } from "@/lib/locale";

const SERIES = [
  "print_outcomes",
  "print_hours",
  "print_filament_kg",
  "print_cost",
] as const satisfies readonly BusinessMetric[];
const PRINTER_COLORS = [
  "bg-chart-blue",
  "bg-chart-cyan",
  "bg-chart-violet",
  "bg-chart-amber",
  "bg-chart-rose",
];

/** A catalog read answers with rows, or says the analytics projection is unavailable. */
function rowsOf<Row>(data: { rows: Row[] } | { status: "unavailable" } | undefined): Row[] | null {
  return data && "rows" in data ? data.rows : null;
}

function unavailable(data: { rows: unknown[] } | { status: "unavailable" } | undefined) {
  return data !== undefined && "status" in data;
}

function seriesFilters(window: Window) {
  return {
    step: "day" as const,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    weekStart: currentLocale() === "en" ? 6 : 0,
    from: window.from.toISOString(),
    to: window.to.toISOString(),
  };
}

function failedCount(row: MetricReportRow) {
  const value = row.values.failed;
  return value && "value" in value ? (value.value ?? 0) : 0;
}

function percent(rate: number | null) {
  return rate === null ? "—" : `${formatNumber(rate * 100, { maximumFractionDigits: 1 })}%`;
}

function Sparkline({ values, label }: { values: (number | null)[]; label: string }) {
  const points = values
    .map((value, index) =>
      value === null
        ? null
        : `${(index / Math.max(1, values.length - 1)) * 100},${22 - value * 20}`,
    )
    .filter((point) => point !== null)
    .join(" ");
  return (
    <svg
      viewBox="0 0 100 24"
      preserveAspectRatio="none"
      className="h-6 w-full"
      role="img"
      aria-label={label}
    >
      <polyline
        points={points}
        fill="none"
        stroke="var(--chart-1)"
        strokeWidth={1.5}
        vectorEffect="non-scaling-stroke"
      />
    </svg>
  );
}

function PrintersTable({
  printers,
  fleetRate,
  money,
}: {
  printers: PrinterSummary[];
  fleetRate: number | null;
  money: (value: number | null) => string;
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-muted-foreground">
            <th className="py-2.5 pl-4 pr-2 font-medium">{uiText("Printer")}</th>
            <th className="w-1/3 px-2 font-medium">{uiText("Success rate")}</th>
            <th className="px-2 text-right font-medium">{uiText("Finished")}</th>
            <th className="px-2 text-right font-medium">{uiText("Failed")}</th>
            <th className="px-2 text-right font-medium">{uiText("stats.filamentCostPerPrint")}</th>
            <th className="w-32 pl-2 pr-4 font-medium">{uiText("stats.dailySuccess")}</th>
          </tr>
        </thead>
        <tbody>
          {printers.map((printer) => (
            <tr key={String(printer.id)} className="border-t hover:bg-muted/50">
              <td className="py-3 pl-4 pr-2 font-semibold">
                {printer.id === null ? (
                  uiText("Unassigned")
                ) : (
                  <Link href={`/printers/${printer.id}`} className="hover:underline">
                    {printer.name}
                  </Link>
                )}
              </td>
              <td className="px-2">
                <div className="flex items-center gap-2.5">
                  <div className="relative h-1.5 flex-1 rounded-full bg-muted">
                    {printer.rate !== null && (
                      <div
                        className="h-1.5 rounded-full bg-chart-blue"
                        style={{ width: `${printer.rate * 100}%` }}
                      />
                    )}
                    {fleetRate !== null && (
                      <div
                        aria-hidden
                        className="absolute -top-1 h-3.5 w-0.5 bg-foreground/70"
                        style={{ left: `${fleetRate * 100}%` }}
                      />
                    )}
                  </div>
                  <span className="w-14 text-right font-mono font-semibold tabular-nums">
                    {percent(printer.rate)}
                  </span>
                </div>
              </td>
              <td className="px-2 text-right font-mono tabular-nums">
                {formatNumber(printer.completed + printer.failed)}
              </td>
              <td className="px-2 text-right font-mono tabular-nums">
                {formatNumber(printer.failed)}
              </td>
              <td className="px-2 text-right font-mono tabular-nums">
                {money(
                  printer.cost === null || !printer.completed
                    ? null
                    : printer.cost / printer.completed,
                )}
              </td>
              <td className="py-2 pl-2 pr-4">
                <Sparkline
                  values={printer.daily}
                  label={uiText("stats.dailySuccessOf", { name: printer.name })}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {fleetRate !== null && (
        <p className="border-t px-4 py-2 text-xs text-muted-foreground">
          {uiText("stats.fleetMark", { rate: percent(fleetRate) })}
        </p>
      )}
    </div>
  );
}

interface CauseSplit {
  printer: PrinterSummary;
  counts: Map<string, number>;
}

function FailureCauses({ rows, splits }: { rows: MetricReportRow[]; splits: CauseSplit[] }) {
  const causes = rows
    .map((row) => ({
      category: String(row.keys.failure_category ?? "unknown"),
      count: failedCount(row),
    }))
    .filter((cause) => cause.count > 0)
    .sort((left, right) => right.count - left.count);
  if (!causes.length)
    return <p className="px-4 py-6 text-sm text-muted-foreground">{uiText("stats.noFailures")}</p>;
  const largest = Math.max(...causes.map((cause) => cause.count));
  return (
    <div className="flex flex-col gap-3 px-4 py-3.5">
      {causes.map((cause) => (
        <div key={cause.category} className="flex flex-col gap-1.5">
          <div className="flex justify-between gap-2 text-sm">
            <span>{failureCategoryLabel(cause.category) ?? cause.category}</span>
            <span className="font-mono tabular-nums text-muted-foreground">
              {formatNumber(cause.count)}
            </span>
          </div>
          <div className="flex h-2 gap-0.5">
            {splits.length ? (
              splits.map(({ printer, counts }, index) => {
                const count = counts.get(cause.category) ?? 0;
                return count ? (
                  <div
                    key={String(printer.id)}
                    title={`${printer.name}: ${count}`}
                    className={`rounded-sm ${PRINTER_COLORS[index]}`}
                    style={{ width: `${(count / largest) * 100}%` }}
                  />
                ) : null;
              })
            ) : (
              <div
                className="rounded-sm bg-chart-blue"
                style={{ width: `${(cause.count / largest) * 100}%` }}
              />
            )}
          </div>
        </div>
      ))}
      {splits.length > 1 && (
        <div className="flex flex-wrap gap-x-3.5 gap-y-1 border-t pt-2.5 text-xs text-muted-foreground">
          {splits.map(({ printer }, index) => (
            <span key={String(printer.id)} className="flex items-center gap-1.5">
              <span aria-hidden className={`size-2.5 rounded-sm ${PRINTER_COLORS[index]}`} />
              {printer.name}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

function useOverview(period: StatsPeriod) {
  const windows = overviewWindows(period, new Date());
  const series = useQueries({
    queries: windows
      ? SERIES.flatMap((metric) =>
          [windows.current, windows.previous].map((window, index) => ({
            queryKey: ["statistics-overview", metric, period, index] as const,
            queryFn: ({ signal }: { signal: AbortSignal }) =>
              getBusinessSeries(metric, seriesFilters(window), signal),
            staleTime: 30_000,
          })),
        )
      : [],
  });
  const current = windows?.current;
  const printerTotals = useQuery({
    queryKey: ["statistics-overview", "monthly_printer_totals", period],
    queryFn: ({ signal }) =>
      current
        ? getBusinessSeries("monthly_printer_totals", seriesFilters(current), signal)
        : Promise.resolve(undefined),
    enabled: current !== undefined,
    staleTime: 30_000,
  });
  const causes = useQuery({
    queryKey: ["statistics-overview", "failure-causes", period],
    queryFn: ({ signal }) =>
      getMetricReport(
        "failures_by_category",
        { from: current?.from.toISOString(), to: current?.to.toISOString() },
        signal,
      ),
    enabled: current !== undefined,
    staleTime: 30_000,
  });
  const printers =
    current && rowsOf(printerTotals.data)
      ? printerSummaries(rowsOf(printerTotals.data) ?? [], current)
      : [];
  const failing = printers.filter((printer) => printer.id !== null && printer.failed > 0);
  // Splitting each cause by printer needs one read per printer; a large fleet
  // keeps the plain totals instead.
  const split = failing.length <= PRINTER_COLORS.length ? failing : [];
  const printerCauses = useQueries({
    queries: split.map((printer) => ({
      queryKey: ["statistics-overview", "failure-causes", period, printer.id] as const,
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        getMetricReport(
          "failures_by_category",
          {
            from: current?.from.toISOString(),
            to: current?.to.toISOString(),
            printer: String(printer.id),
          },
          signal,
        ),
      staleTime: 30_000,
    })),
  });
  return { windows, series, printerTotals, causes, printers, split, printerCauses };
}

/**
 * The Statistics overview read from the analytics catalog: the period against
 * the one before it, daily prints, why prints fail and how each printer does.
 * Without the analytics projection, or for all history, it renders `fallback`.
 */
export function StatisticsOverview({
  period,
  currency,
  fallback,
  onFallbackChange,
}: {
  period: StatsPeriod;
  currency: string | null;
  fallback: ReactNode;
  /** Told whether the legacy overview is showing, for controls that only apply to it. */
  onFallbackChange?: (showing: boolean) => void;
}) {
  const { windows, series, printerTotals, causes, printers, split, printerCauses } =
    useOverview(period);
  const reads = [...series, printerTotals, causes, ...printerCauses];
  const showingFallback = !windows || reads.some((read) => unavailable(read.data));
  useEffect(() => onFallbackChange?.(showingFallback), [onFallbackChange, showingFallback]);
  if (showingFallback) return fallback;
  if (reads.some((read) => read.isError))
    return (
      <ErrorState
        layout="block"
        message={uiText("Failed to load statistics.")}
        retryLabel={uiText("Retry")}
        onRetry={() => reads.forEach((read) => void read.refetch())}
      />
    );
  if (reads.some((read) => read.isPending))
    return (
      <div className="flex flex-col gap-4" aria-busy>
        <Skeleton className="h-16" />
        <Skeleton className="h-72" />
        <Skeleton className="h-56" />
      </div>
    );

  const { current, previous } = windows;
  const rows = (metric: number, before: boolean): BusinessMetricRow[] =>
    rowsOf(series[metric * 2 + (before ? 1 : 0)]?.data) ?? [];
  const daysNow = outcomeDays(rows(0, false), current);
  const daysBefore = outcomeDays(rows(0, true), previous);
  const completed = (days: typeof daysNow) => days.reduce((sum, day) => sum + day.completed, 0);
  const completedNow = completed(daysNow);
  const completedBefore = completed(daysBefore);
  const rateNow = successRate(daysNow);
  const hoursNow = total(rows(1, false), "print_hours");
  const kgNow = total(rows(2, false), "filament_kg");
  const costNow = total(rows(3, false), "total_cost");
  const costBefore = total(rows(3, true), "total_cost");
  const unitNow = costNow !== null && completedNow ? costNow / completedNow : null;
  const unitBefore = costBefore !== null && completedBefore ? costBefore / completedBefore : null;
  const money = (value: number | null) =>
    value === null
      ? "—"
      : currency
        ? formatCurrency(value, currency)
        : formatNumber(value, { maximumFractionDigits: 2 });
  const summary: SummaryItem[] = [
    {
      label: uiText("Completed prints"),
      value: formatNumber(completedNow),
      change: relativeChange(completedNow, completedBefore),
      better: "up",
    },
    {
      label: uiText("Success rate"),
      value: percent(rateNow),
      change: pointChange(rateNow, successRate(daysBefore)),
      better: "up",
    },
    {
      label: uiText("stats.machineTime"),
      value: hoursNow === null ? "—" : `${formatNumber(hoursNow, { maximumFractionDigits: 0 })} h`,
      change: relativeChange(hoursNow, total(rows(1, true), "print_hours")),
      better: "neither",
    },
    {
      label: uiText("Filament"),
      value: kgNow === null ? "—" : `${formatNumber(kgNow, { maximumFractionDigits: 2 })} kg`,
      change: relativeChange(kgNow, total(rows(2, true), "filament_kg")),
      better: "neither",
    },
    {
      label: uiText("stats.filamentCost"),
      value: money(costNow),
      change: relativeChange(costNow, costBefore),
      better: "down",
    },
    {
      label: uiText("stats.filamentCostPerPrint"),
      value: money(unitNow),
      change: relativeChange(unitNow, unitBefore),
      better: "down",
    },
  ];
  const splits: CauseSplit[] = split.map((printer, index) => ({
    printer,
    counts: new Map(
      (rowsOf(printerCauses[index]?.data) ?? []).map((row) => [
        String(row.keys.failure_category ?? "unknown"),
        failedCount(row),
      ]),
    ),
  }));
  const failed = daysNow.reduce((sum, day) => sum + day.failed, 0);

  return (
    <div className="flex flex-col gap-4">
      <SummaryStrip items={summary} />
      <div className="grid gap-4 lg:grid-cols-3">
        <StatsPanel
          className="lg:col-span-2"
          title={uiText("Completed prints")}
          status={uiText("stats.comparedDaily", { days: current.days.length })}
        >
          <div className="px-2 pb-3 pt-3">
            <TrendChart
              label={uiText("stats.completedPerDay")}
              comparing
              points={daysNow.map((day, index) => ({
                day: day.day,
                current: day.completed,
                previous: daysBefore[index]?.completed,
              }))}
            />
            <div className="flex flex-wrap gap-4 pl-10 text-xs text-muted-foreground">
              <span className="flex items-center gap-1.5">
                <span aria-hidden className="h-0.5 w-3 bg-chart-blue" />
                {uiText("stats.thisPeriod")} ·{" "}
                <span className="font-mono">{formatNumber(completedNow)}</span>
              </span>
              <span className="flex items-center gap-1.5">
                <span
                  aria-hidden
                  className="w-3 border-t-2 border-dashed border-muted-foreground"
                />
                {uiText("stats.previousPeriod")} ·{" "}
                <span className="font-mono">{formatNumber(completedBefore)}</span>
              </span>
            </div>
          </div>
        </StatsPanel>
        <StatsPanel
          title={uiText("stats.failureCauses")}
          status={
            <span className="font-mono">{uiText("stats.failedCount", { count: failed })}</span>
          }
        >
          <FailureCauses rows={rowsOf(causes.data) ?? []} splits={splits} />
        </StatsPanel>
      </div>
      <StatsPanel title={uiText("Printers")}>
        {printers.length ? (
          <PrintersTable printers={printers} fleetRate={rateNow} money={money} />
        ) : (
          <p className="px-4 py-6 text-sm text-muted-foreground">
            {uiText("stats.noFinishedPrints")}
          </p>
        )}
      </StatsPanel>
    </div>
  );
}
