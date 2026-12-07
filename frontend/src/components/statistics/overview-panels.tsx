/**
 * The overview's own panels: the period's figures against the period before,
 * every printer against the fleet, and failure causes split by printer. Each
 * reads the catalog with the panel's printer, collection and material.
 */
import { useState } from "react";

import { useReport, useSeries } from "@/components/statistics/catalog-queries";
import { PanelEmpty, PanelStatus } from "@/components/statistics/panel-status";
import { SortableHeader } from "@/components/statistics/sortable-header";
import { Sparkline } from "@/components/statistics/sparkline";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import type { BusinessMetricRow } from "@/lib/api/analytics";
import type { ListOrder } from "@/lib/api/dashboards";
import { causeSource, failingPrinters, failureCauses } from "@/lib/catalog-panels";
import { formatCurrency } from "@/lib/currency";
import type { PanelScope } from "@/lib/dashboard-scope";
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
import { nextSort, sortRows, type SortState } from "@/lib/table-sort";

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

type PrinterSort = "name" | "rate" | "finished" | "failed" | "unit";

function unitCost(printer: PrinterSummary) {
  return printer.cost === null || !printer.completed ? null : printer.cost / printer.completed;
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
  const [sort, setSort] = useState<SortState<PrinterSort>>({ key: "finished", direction: "desc" });
  const ordered = sortRows(
    printers,
    (printer) => {
      switch (sort.key) {
        case "name":
          return printer.name;
        case "rate":
          return printer.rate;
        case "finished":
          return printer.completed + printer.failed;
        case "failed":
          return printer.failed;
        case "unit":
          return unitCost(printer);
      }
    },
    sort.direction,
  );
  const header = (key: PrinterSort, label: string, className: string, align: "start" | "end") => (
    <SortableHeader
      label={label}
      active={sort.key === key}
      direction={sort.direction}
      align={align}
      className={className}
      onSort={() => setSort((current) => nextSort(current, key, key === "name" ? "asc" : "desc"))}
    />
  );
  return (
    <div className="-mx-4 overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-muted-foreground">
            {header("name", uiText("Printer"), "py-2.5 pl-4 pr-2", "start")}
            {header("rate", uiText("Success rate"), "w-1/3 px-2", "start")}
            {header("finished", uiText("Finished"), "px-2", "end")}
            {header("failed", uiText("Failed"), "px-2", "end")}
            {header("unit", uiText("stats.filamentCostPerPrint"), "px-2", "end")}
            <th className="w-32 pl-2 pr-4 font-medium">{uiText("stats.dailySuccess")}</th>
          </tr>
        </thead>
        <tbody>
          {ordered.map((printer) => (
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
              <td className="px-2 text-right font-mono tabular-nums">{money(unitCost(printer))}</td>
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

/**
 * Why prints failed, most common first. Across every printer each cause says
 * where it comes from: the printer most of it happened on, or how many
 * printers share it. One read covers any number of printers.
 */
export function FailureCausesByPrinter({
  label,
  windows,
  scope,
  limit,
  order,
}: {
  label: string;
  windows: OverviewWindows | null;
  scope: PanelScope;
  limit: number;
  order: ListOrder;
}) {
  const query = useReport("failures_by_printer", windows?.current, scope);
  return (
    <PanelStatus query={query} height={96}>
      {({ rows, labels }) => {
        const causes = failureCauses(rows, labels.printers);
        if (!causes.length)
          return <p className="py-6 text-sm text-muted-foreground">{uiText("stats.noFailures")}</p>;
        const largest = Math.max(...causes.map((cause) => cause.count));
        const shown = sortRows(
          causes,
          (cause) => (order.sort_by === "name" ? cause.label : cause.count),
          order.direction,
        ).slice(0, limit);
        const acrossPrinters = scope.printer === null && failingPrinters(rows) > 1;
        return (
          <ol aria-label={label} className="flex flex-col gap-3 py-1">
            {shown.map((cause) => (
              <li key={cause.category} className="flex flex-col gap-1">
                <div className="flex justify-between gap-2 text-sm">
                  <span>{cause.label}</span>
                  <span className="font-mono tabular-nums text-muted-foreground">
                    {formatNumber(cause.count)}
                  </span>
                </div>
                <div aria-hidden className="h-1.5 rounded-full bg-muted">
                  <div
                    className="h-full rounded-full bg-chart-blue"
                    style={{ width: `${(cause.count / largest) * 100}%` }}
                  />
                </div>
                {acrossPrinters && (
                  <span className="text-xs text-muted-foreground">{causeSource(cause)}</span>
                )}
              </li>
            ))}
          </ol>
        );
      }}
    </PanelStatus>
  );
}
