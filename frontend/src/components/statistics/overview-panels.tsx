/**
 * The overview's own panels: the period's figures against the period before,
 * every printer against the fleet, and failure causes split by printer. Each
 * reads the catalog with the panel's printer, collection and material.
 */
import { useQueries } from "@tanstack/react-query";

import { useReport, useSeries } from "@/components/statistics/catalog-queries";
import { PanelEmpty, PanelStatus } from "@/components/statistics/panel-status";
import { Sparkline } from "@/components/statistics/sparkline";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import { getMetricReport, type BusinessMetricRow, type MetricReportRow } from "@/lib/api/analytics";
import { formatCurrency } from "@/lib/currency";
import { scopeFilters, type PanelScope } from "@/lib/dashboard-scope";
import { failureCategoryLabel } from "@/lib/failure-categories";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import {
  outcomeDays,
  pointChange,
  printerSummaries,
  relativeChange,
  successRate,
  total,
  type OverviewWindows,
  type PrinterSummary,
  type Window,
} from "@/lib/statistics-overview";

const PRINTER_COLORS = [
  "bg-chart-blue",
  "bg-chart-cyan",
  "bg-chart-violet",
  "bg-chart-amber",
  "bg-chart-rose",
];

function percent(rate: number | null) {
  return rate === null ? "—" : `${formatNumber(rate * 100, { maximumFractionDigits: 1 })}%`;
}

function moneyIn(currency: string | null) {
  return (value: number | null) =>
    value === null
      ? "—"
      : currency
        ? formatCurrency(value, currency)
        : formatNumber(value, { maximumFractionDigits: 2 });
}

function rowsOf<Row>(data: { rows: Row[] } | { status: "unavailable" } | undefined): Row[] {
  return data && "rows" in data ? data.rows : [];
}

/** All history has no window; its days are the ones the catalog returned. */
function windowOf(windows: OverviewWindows | null, rows: BusinessMetricRow[]): Window {
  if (windows) return windows.current;
  const days = [...new Set(rows.map((row) => row.keys.bucket))].sort((a, b) => a.localeCompare(b));
  const first = new Date(`${days[0] ?? "1970-01-01"}T00:00:00`);
  return { from: first, to: new Date(), days };
}

/** The period's headline figures, each against the period before. */
export function OverviewSummary({
  windows,
  scope,
  currency,
}: {
  windows: OverviewWindows | null;
  scope: PanelScope;
  currency: string | null;
}) {
  const current = windows?.current;
  const previous = windows?.previous;
  const comparing = windows !== null;
  const reads = [
    useSeries("print_outcomes", current, "day", scope),
    useSeries("print_hours", current, "month", scope),
    useSeries("print_filament_kg", current, "month", scope),
    useSeries("print_cost", current, "month", scope),
  ];
  const before = [
    useSeries("print_outcomes", previous, "day", scope, comparing),
    useSeries("print_hours", previous, "month", scope, comparing),
    useSeries("print_filament_kg", previous, "month", scope, comparing),
    useSeries("print_cost", previous, "month", scope, comparing),
  ];
  if (reads.some((read) => read.isPending)) return <Skeleton className="h-16 w-full" />;
  const failedRead = reads.find((read) => read.isError);
  if (failedRead)
    return (
      <ErrorState
        message={uiText("dashboards.panelFailed")}
        retryLabel={uiText("Retry")}
        onRetry={() => reads.forEach((read) => void read.refetch())}
      />
    );
  if (reads.some((read) => read.data && "status" in read.data))
    return <p className="py-6 text-sm text-muted-foreground">{uiText("dashboards.unavailable")}</p>;
  const [outcomes, hours, filament, cost] = reads.map((read) => rowsOf(read.data));
  const [outcomesBefore, hoursBefore, filamentBefore, costBefore] = before.map((read) =>
    rowsOf(read.data),
  );
  const window = windowOf(windows, outcomes ?? []);
  const daysNow = outcomeDays(outcomes ?? [], window);
  const daysBefore = previous ? outcomeDays(outcomesBefore ?? [], previous) : null;
  const completed = (days: typeof daysNow) => days.reduce((sum, day) => sum + day.completed, 0);
  const completedNow = completed(daysNow);
  const completedBefore = daysBefore ? completed(daysBefore) : null;
  const rateNow = successRate(daysNow);
  const hoursNow = total(hours ?? [], "print_hours");
  const kgNow = total(filament ?? [], "filament_kg");
  const costNow = total(cost ?? [], "total_cost");
  const costThen = comparing ? total(costBefore ?? [], "total_cost") : null;
  const unitNow = costNow !== null && completedNow ? costNow / completedNow : null;
  const unitThen = costThen !== null && completedBefore ? costThen / completedBefore : null;
  const money = moneyIn(currency);
  const change = (now: number | null, then: number | null) =>
    comparing ? relativeChange(now, then) : null;
  const items: SummaryItem[] = [
    {
      label: uiText("Completed prints"),
      value: formatNumber(completedNow),
      change: change(completedNow, completedBefore),
      better: "up",
    },
    {
      label: uiText("Success rate"),
      value: percent(rateNow),
      change: daysBefore ? pointChange(rateNow, successRate(daysBefore)) : null,
      better: "up",
    },
    {
      label: uiText("stats.machineTime"),
      value: hoursNow === null ? "—" : `${formatNumber(hoursNow, { maximumFractionDigits: 0 })} h`,
      change: change(hoursNow, comparing ? total(hoursBefore ?? [], "print_hours") : null),
      better: "neither",
    },
    {
      label: uiText("Filament"),
      value: kgNow === null ? "—" : `${formatNumber(kgNow, { maximumFractionDigits: 2 })} kg`,
      change: change(kgNow, comparing ? total(filamentBefore ?? [], "filament_kg") : null),
      better: "neither",
    },
    {
      label: uiText("stats.filamentCost"),
      value: money(costNow),
      change: change(costNow, costThen),
      better: "down",
    },
    {
      label: uiText("stats.filamentCostPerPrint"),
      value: money(unitNow),
      change: change(unitNow, unitThen),
      better: "down",
    },
  ];
  return <SummaryStrip items={items} />;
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
    <div className="-mx-4 overflow-x-auto">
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
        <p className="border-t px-4 pt-2 text-xs text-muted-foreground">
          {uiText("stats.fleetMark", { rate: percent(fleetRate) })}
        </p>
      )}
    </div>
  );
}

/** Every printer's success rate against the fleet's, with its daily rate. */
export function PrintersAgainstFleet({
  windows,
  scope,
  currency,
}: {
  windows: OverviewWindows | null;
  scope: PanelScope;
  currency: string | null;
}) {
  const query = useSeries("monthly_printer_totals", windows?.current, "day", scope);
  return (
    <PanelStatus query={query} height={160}>
      {({ rows }) => {
        const window = windowOf(windows, rows);
        const printers = printerSummaries(rows, window);
        if (!printers.length) return <PanelEmpty />;
        const decided = printers.reduce(
          (sum, printer) => sum + printer.completed + printer.failed,
          0,
        );
        const completed = printers.reduce((sum, printer) => sum + printer.completed, 0);
        return (
          <PrintersTable
            printers={printers}
            fleetRate={decided ? completed / decided : null}
            money={moneyIn(currency)}
          />
        );
      }}
    </PanelStatus>
  );
}

function failedCount(row: MetricReportRow) {
  const value = row.values.failed;
  return value && "value" in value ? (value.value ?? 0) : 0;
}

interface CauseSplit {
  printer: PrinterSummary;
  counts: Map<string, number>;
}

function FailureCauses({
  rows,
  splits,
  label,
  limit,
}: {
  rows: MetricReportRow[];
  splits: CauseSplit[];
  label: string;
  limit: number;
}) {
  const causes = rows
    .map((row) => ({
      category: String(row.keys.failure_category ?? "unknown"),
      count: failedCount(row),
    }))
    .filter((cause) => cause.count > 0)
    .sort((left, right) => right.count - left.count)
    .slice(0, limit);
  if (!causes.length)
    return <p className="py-6 text-sm text-muted-foreground">{uiText("stats.noFailures")}</p>;
  const largest = Math.max(...causes.map((cause) => cause.count));
  return (
    <div className="flex flex-col gap-3 py-1">
      <ol aria-label={label} className="flex flex-col gap-3">
        {causes.map((cause) => (
          <li key={cause.category} className="flex flex-col gap-1.5">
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
          </li>
        ))}
      </ol>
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

/**
 * Why prints failed, most common first. Across every printer each cause is
 * split by the printers that failed with it, while there are few enough of them
 * to tell apart by colour.
 */
export function SplitFailureCauses({
  label,
  windows,
  scope,
  limit,
}: {
  label: string;
  windows: OverviewWindows | null;
  scope: PanelScope;
  limit: number;
}) {
  const window = windows?.current;
  const causes = useReport("failures_by_category", window, scope);
  const totals = useSeries("monthly_printer_totals", window, "day", scope, scope.printer === null);
  const totalRows = rowsOf(totals.data);
  const failing =
    scope.printer === null
      ? printerSummaries(totalRows, windowOf(windows, totalRows)).filter(
          (printer) => printer.id !== null && printer.failed > 0,
        )
      : [];
  const split = failing.length <= PRINTER_COLORS.length ? failing : [];
  const filters = {
    from: window?.from.toISOString(),
    to: window?.to.toISOString(),
    ...scopeFilters(scope),
  };
  const perPrinter = useQueries({
    queries: split.map((printer) => {
      const narrowed = { ...filters, printer: String(printer.id) };
      return {
        queryKey: ["dashboard-report", "failures_by_category", narrowed] as const,
        queryFn: ({ signal }: { signal: AbortSignal }) =>
          getMetricReport("failures_by_category", narrowed, signal),
        staleTime: 30_000,
      };
    }),
  });
  return (
    <PanelStatus query={causes} height={96}>
      {({ rows }) => (
        <FailureCauses
          rows={rows}
          label={label}
          limit={limit}
          splits={split.map((printer, index) => ({
            printer,
            counts: new Map(
              rowsOf(perPrinter[index]?.data).map((row) => [
                String(row.keys.failure_category ?? "unknown"),
                failedCount(row),
              ]),
            ),
          }))}
        />
      )}
    </PanelStatus>
  );
}
