/**
 * The overview's own panels: the period's figures against the period before,
 * every printer against the fleet, and failure causes split by printer. Each
 * reads the catalog with the panel's printer, collection and material.
 */
import { useState } from "react";

import { useReport, useSeries } from "@/components/statistics/catalog-queries";
import { Held } from "@/components/statistics/held";
import { PanelEmpty, PanelStatus } from "@/components/statistics/panel-status";
import { SortableHeader } from "@/components/statistics/sortable-header";
import { Reading } from "@/components/statistics/figure";
import { DayStrip, FleetDeviation } from "@/components/statistics/fleet-marks";
import { daysPerMark } from "@/components/statistics/day-marks";
import { useRankGlide } from "@/components/statistics/use-rank-motion";
import { RankingList } from "@/components/statistics/ranking-list";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import type { BusinessMetricRow } from "@/lib/api/analytics";
import type { ListOrder } from "@/lib/api/dashboards";
import { causeSource, failingPrinters, failureCauses } from "@/lib/catalog-panels";
import { formatMoney } from "@/lib/currency";
import type { PanelScope } from "@/lib/dashboard-scope";
import { formatNumber } from "@/lib/format";
import { Link } from "@/lib/link";
import { uiText } from "@/lib/locale";
import {
  filamentCosts,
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
import { changeText } from "@/lib/statistics-readings";
import { nextSort, sortRows, type SortState } from "@/lib/table-sort";
import "./fleet-comparison.css";

function percent(rate: number | null) {
  return rate === null ? "—" : `${formatNumber(rate * 100, { maximumFractionDigits: 1 })}%`;
}

function moneyIn(currency: string | null) {
  return (value: number | null) => formatMoney(value, currency);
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

/**
 * One measurement per day of the window. A day without a row printed nothing,
 * which reads `empty`: zero hours, but an unknown cost.
 */
function daily(rows: BusinessMetricRow[], window: Window, name: string, empty: number | null) {
  const byDay = new Map(rows.map((row) => [row.keys.bucket, row]));
  return window.days.map((day) => {
    const value = byDay.get(day)?.values[name];
    return value && "value" in value ? value.value : empty;
  });
}

/** The period's headline figures, each against the period before. */
export function OverviewSummary({
  windows,
  scope,
  currency,
  compact = false,
}: {
  windows: OverviewWindows | null;
  scope: PanelScope;
  currency: string | null;
  /** A preview: the first two figures, without their sparklines. */
  compact?: boolean;
}) {
  const current = windows?.current;
  const previous = windows?.previous;
  const comparing = windows !== null;
  const reads = [
    useSeries("print_outcomes", current, "day", scope),
    useSeries("print_hours", current, "day", scope),
    useSeries("print_filament_kg", current, "day", scope),
    useSeries("print_cost", current, "day", scope),
  ];
  const before = [
    useSeries("print_outcomes", previous, "day", scope, comparing),
    useSeries("print_hours", previous, "day", scope, comparing),
    useSeries("print_filament_kg", previous, "day", scope, comparing),
    useSeries("print_cost", previous, "day", scope, comparing),
  ];
  const waiting = reads.some((read) => read.isPending) || before.some((read) => read.isLoading);
  const body = () => {
    if (reads.some((read) => read.isError))
      return (
        <ErrorState
          message={uiText("dashboards.panelFailed")}
          retryLabel={uiText("Retry")}
          onRetry={() => reads.forEach((read) => void read.refetch())}
        />
      );
    if (reads.some((read) => read.data && "status" in read.data))
      return (
        <p className="py-6 text-sm text-muted-foreground">{uiText("dashboards.unavailable")}</p>
      );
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
    const costNow = filamentCosts(cost ?? []);
    const costThen = filamentCosts(costBefore ?? []);
    const money = moneyIn(currency);
    const change = (now: number | null, then: number | null) =>
      comparing ? relativeChange(now, then) : null;
    const items: SummaryItem[] = [
      {
        label: uiText("Completed prints"),
        value: formatNumber(completedNow),
        change: change(completedNow, completedBefore),
        better: "up",
        series: daysNow.map((day) => day.completed),
      },
      {
        label: uiText("Success rate"),
        value: rateNow === null ? null : percent(rateNow),
        change: daysBefore ? pointChange(rateNow, successRate(daysBefore)) : null,
        better: "up",
        series: daysNow.map((day) =>
          day.completed + day.failed ? day.completed / (day.completed + day.failed) : null,
        ),
        seriesMax: 1,
      },
      {
        label: uiText("stats.machineTime"),
        value:
          hoursNow === null ? null : `${formatNumber(hoursNow, { maximumFractionDigits: 0 })} h`,
        change: change(hoursNow, comparing ? total(hoursBefore ?? [], "print_hours") : null),
        better: "neither",
        series: daily(hours ?? [], window, "print_hours", 0),
      },
      {
        label: uiText("Filament"),
        value: kgNow === null ? null : `${formatNumber(kgNow, { maximumFractionDigits: 2 })} kg`,
        change: change(kgNow, comparing ? total(filamentBefore ?? [], "filament_kg") : null),
        better: "neither",
        series: daily(filament ?? [], window, "filament_kg", 0),
      },
      {
        label: uiText("stats.filamentCost"),
        value: costNow.total === null ? null : money(costNow.total),
        change: change(costNow.total, costThen.total),
        better: "down",
        series: daily(cost ?? [], window, "total_cost", null),
      },
      {
        label: uiText("stats.filamentCostPerPrint"),
        value: costNow.perPrint === null ? null : money(costNow.perPrint),
        change: change(costNow.perPrint, costThen.perPrint),
        better: "down",
      },
    ];
    return compact ? (
      <SummaryStrip
        framed={false}
        columns={2}
        items={items.slice(0, 2).map((item) => ({ ...item, series: undefined }))}
      />
    ) : (
      <SummaryStrip items={items} framed={false} />
    );
  };
  return (
    <Held
      key={JSON.stringify(scope)}
      waiting={waiting}
      placeholder={<Skeleton className="h-16 w-full" />}
    >
      {body}
    </Held>
  );
}

type PrinterSort = "name" | "rate" | "finished" | "failed" | "unit";

const figure = "w-0 whitespace-nowrap px-3 text-right font-mono tabular-nums";

/**
 * Every printer against the fleet: its success rate with how far it sits from
 * the fleet's, the prints behind it, its filament cost per print, and the days
 * a print failed. The bars share one scale so a longer bar is a larger gap.
 */
function PrintersTable({
  printers,
  fleetRate,
  days,
  money,
}: {
  printers: PrinterSummary[];
  fleetRate: number | null;
  days: readonly string[];
  money: (value: number | null) => string;
}) {
  // Opens on the weakest printer: the table is read to find which one needs attention.
  const [sort, setSort] = useState<SortState<PrinterSort>>({ key: "rate", direction: "asc" });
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
          return printer.costPerPrint;
      }
    },
    sort.direction,
  );
  const fleetCompleted = printers.reduce((sum, printer) => sum + printer.completed, 0);
  const fleetFailed = printers.reduce((sum, printer) => sum + printer.failed, 0);
  const perMark = daysPerMark(days.length);
  const body = useRankGlide<HTMLTableSectionElement>();
  const deltaOf = (printer: PrinterSummary) =>
    printer.rate === null || fleetRate === null ? null : printer.rate - fleetRate;
  // The widest gap reaches the edge; at least five points, so a fleet of
  // near-equal printers does not stretch a rounding difference across the bar.
  const span = Math.max(0.05, ...printers.map((printer) => Math.abs(deltaOf(printer) ?? 0)));
  const comparison = fleetRate !== null && uiText("stats.vsFleet", { rate: percent(fleetRate) });
  const header = (key: PrinterSort, label: string, className: string, align: "start" | "end") => (
    <SortableHeader
      label={label}
      active={sort.key === key}
      direction={sort.direction}
      align={align}
      className={className}
      onSort={() =>
        setSort((current) =>
          nextSort(current, key, key === "name" || key === "rate" ? "asc" : "desc"),
        )
      }
    />
  );
  return (
    <div className="@container/comparison -mx-4 overflow-x-auto">
      <table className="fleet-comparison w-full text-sm">
        <thead>
          <tr className="text-left text-xs text-muted-foreground">
            {header("name", uiText("Printer"), "py-2.5 pl-4 pr-3", "start")}
            {header("rate", uiText("Success rate"), "w-0 whitespace-nowrap px-3", "end")}
            <th scope="col" className="min-w-40 px-3 font-medium">
              {comparison}
            </th>
            {header("finished", uiText("Finished"), "w-0 whitespace-nowrap px-3", "end")}
            {header("failed", uiText("Failed"), "w-0 whitespace-nowrap px-3", "end")}
            {header(
              "unit",
              uiText("stats.filamentCostPerPrint"),
              "w-0 whitespace-nowrap px-3",
              "end",
            )}
            <th scope="col" className="w-60 pl-3 pr-4 font-medium">
              {uiText("stats.failureDays")}
            </th>
          </tr>
        </thead>
        <tbody ref={body}>
          {ordered.map((printer) => {
            const delta = deltaOf(printer);
            return (
              <tr
                key={String(printer.id)}
                data-rank={String(printer.id)}
                className="border-t hover:bg-muted/50"
              >
                <th scope="row" className="py-3 pl-4 pr-3 text-left font-semibold">
                  {printer.id === null ? (
                    uiText("Unassigned")
                  ) : (
                    <Link href={`/printers/${printer.id}`} className="hover:underline">
                      {printer.name}
                    </Link>
                  )}
                </th>
                <td className={figure} data-label={uiText("Success rate")}>
                  {printer.rate === null ? (
                    "—"
                  ) : (
                    <Reading shown={percent(printer.rate)} size="sm" />
                  )}
                  {delta !== null && (
                    <span className="ms-2 text-xs text-muted-foreground">
                      {changeText({ amount: delta * 100, unit: "points", trend: "flat" })}
                    </span>
                  )}
                </td>
                <td className="comparison-scale px-3" data-label={comparison || undefined}>
                  <FleetDeviation delta={delta} span={span} />
                </td>
                <td className={figure} data-label={uiText("Finished")}>
                  {formatNumber(printer.completed + printer.failed)}
                </td>
                <td className={figure} data-label={uiText("Failed")}>
                  {formatNumber(printer.failed)}
                </td>
                <td className={figure} data-label={uiText("stats.filamentCostPerPrint")}>
                  {money(printer.costPerPrint)}
                </td>
                <td
                  className="comparison-days py-2 pl-3 pr-4"
                  data-label={uiText("stats.failureDays")}
                >
                  <DayStrip values={printer.daily} days={days} name={printer.name} />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {fleetRate !== null && (
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 border-t px-4 pt-2 text-xs text-muted-foreground">
          <span>
            {uiText("stats.fleetBasis", {
              completed: formatNumber(fleetCompleted),
              failed: formatNumber(fleetFailed),
            })}
          </span>
          {perMark > 1 && <span>{uiText("stats.daysPerMark", { count: perMark })}</span>}
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden className="size-2.5 rounded-xs bg-chart-5" />
            {uiText("stats.dayKeyFailed")}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden className="size-2.5 rounded-xs bg-chart-1-soft" />
            {uiText("stats.dayKeyClean")}
          </span>
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden className="size-2.5 rounded-xs bg-muted" />
            {uiText("stats.dayKeyNone")}
          </span>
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
  compact = false,
}: {
  windows: OverviewWindows | null;
  scope: PanelScope;
  currency: string | null;
  /** A preview: each printer's success rate as a ranked list, without the table. */
  compact?: boolean;
}) {
  const query = useSeries("monthly_printer_totals", windows?.current, "day", scope);
  return (
    <PanelStatus query={query} identity={JSON.stringify(scope)} height={160}>
      {({ rows }) => {
        const window = windowOf(windows, rows);
        const printers = printerSummaries(rows, window);
        if (!printers.length) return <PanelEmpty />;
        const decided = printers.reduce(
          (sum, printer) => sum + printer.completed + printer.failed,
          0,
        );
        const completed = printers.reduce((sum, printer) => sum + printer.completed, 0);
        if (compact)
          return (
            <RankingList
              label={uiText("Success rate")}
              scale={1}
              links={false}
              items={printers.slice(0, 3).map((printer) => ({
                key: String(printer.id),
                label: printer.id === null ? uiText("dashboards.noPrinter") : printer.name,
                unknown: printer.id === null,
                value: printer.rate,
                shown: percent(printer.rate),
              }))}
            />
          );
        return (
          <PrintersTable
            printers={printers}
            fleetRate={decided ? completed / decided : null}
            days={window.days}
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
    <PanelStatus query={query} identity={JSON.stringify(scope)} height={96}>
      {({ rows, labels }) => {
        const causes = failureCauses(rows, labels.printers);
        if (!causes.length)
          return <p className="py-6 text-sm text-muted-foreground">{uiText("stats.noFailures")}</p>;
        const shown = sortRows(
          causes,
          (cause) => (order.sort_by === "name" ? cause.label : cause.count),
          order.direction,
        ).slice(0, limit);
        const acrossPrinters = scope.printer === null && failingPrinters(rows) > 1;
        return (
          <RankingList
            label={label}
            scale={Math.max(...causes.map((cause) => cause.count))}
            items={shown.map((cause) => ({
              key: cause.category,
              label: cause.label,
              value: cause.count,
              shown: formatNumber(cause.count),
              unknown: cause.category === "unknown",
              note: acrossPrinters ? causeSource(cause) : null,
            }))}
          />
        );
      }}
    </PanelStatus>
  );
}
