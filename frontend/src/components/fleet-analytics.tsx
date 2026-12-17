import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { TabBar } from "@/components/ui/tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { type FleetHistory, type FleetPeriod } from "@/lib/api/analytics";
import { fleetHistoryOptions, isFleetHistory } from "@/lib/queries/fleet-history";
import { Link } from "@/lib/link";
import { cn } from "@/lib/utils";
import { duration, stateSeconds } from "@/features/printers/state-timeline";
import { StateSegments, StateLegend } from "@/features/printers/state-segments";
import { currentLocale, uiText } from "@/lib/locale";

type Row = FleetHistory["rows"][number];
// Few enough columns to print each rate inside its cell.
const WIDE_COLUMNS = 12;

/** Busier hours are a deeper shade of the chart colour. */
function heat(rate: number) {
  return {
    backgroundColor: `color-mix(in srgb, var(--chart-1) ${Math.round(10 + rate * 70)}%, transparent)`,
  };
}

function usage(row: Row) {
  let printing = 0;
  let available = 0;
  for (const cell of row.utilization) {
    printing += cell.printing_seconds;
    available += cell.available_seconds;
  }
  return { printing, available, rate: available > 0 ? printing / available : null };
}

/** A share as a whole percent, keeping a sliver of use visible as "<1%". */
function share(rate: number) {
  const percent = new Intl.NumberFormat(currentLocale(), {
    style: "percent",
    maximumFractionDigits: 0,
  });
  return rate > 0 && rate < 0.005 ? `<${percent.format(0.01)}` : percent.format(rate);
}

export function FleetAnalytics() {
  const [period, setPeriod] = useState<FleetPeriod>("24h");
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const query = useQuery({
    ...fleetHistoryOptions(period, tz),
    placeholderData: keepPreviousData,
  });
  const result = query.data;
  const data = isFleetHistory(result) ? result : undefined;
  return (
    <section aria-label={uiText("fleet.analytics")} className="space-y-4">
      <TabBar
        variant="framed"
        tabs={[
          { key: "24h", label: uiText("fleet.last24Hours") },
          { key: "7d", label: uiText("7 days") },
        ]}
        active={period}
        onChange={setPeriod}
        className="w-fit"
      />
      {query.isPending && <Skeleton className="h-52" />}
      {(query.isError || (result && "status" in result)) && (
        <p className="text-sm text-muted-foreground">{uiText("stats.seriesUnavailable")}</p>
      )}
      {data && (
        <div className={query.isFetching ? "space-y-4 opacity-60" : "space-y-4"}>
          <FleetSummary data={data} />
          <PrinterActivity data={data} period={period} tz={tz} />
          <UtilizationHeatmap data={data} period={period} tz={tz} />
        </div>
      )}
    </section>
  );
}

function FleetSummary({ data }: { data: FleetHistory }) {
  const from = Date.parse(data.starts_at);
  const to = Date.parse(data.ends_at);
  const rows = data.rows.map((row) => ({ row, ...usage(row) }));
  const printing = rows.reduce((sum, item) => sum + item.printing, 0);
  const available = rows.reduce((sum, item) => sum + item.available, 0);
  const offline = data.rows.reduce(
    (sum, row) => sum + stateSeconds(row.state, from, to).offline,
    0,
  );
  const span = (data.rows.length * (to - from)) / 1000;
  const busiest = rows
    .filter((item) => item.rate !== null && item.printing > 0)
    .sort((a, b) => (b.rate ?? 0) - (a.rate ?? 0))[0];
  const items: SummaryItem[] = [
    {
      label: uiText("fleet.summaryUtilization"),
      value: available > 0 ? share(printing / available) : "—",
      change: null,
      better: "neither",
    },
    {
      label: uiText("fleet.summaryPrinting"),
      value: duration(printing),
      change: null,
      better: "neither",
    },
    {
      label: busiest
        ? uiText("fleet.summaryBusiestOf", { name: busiest.row.name })
        : uiText("fleet.summaryBusiest"),
      value: busiest ? share(busiest.rate ?? 0) : "—",
      change: null,
      better: "neither",
    },
    {
      label: uiText("fleet.summaryOffline"),
      value: span > 0 ? share(offline / span) : "—",
      change: null,
      better: "neither",
    },
  ];
  return <SummaryStrip items={items} />;
}

function PrinterActivity({
  data,
  period,
  tz,
}: {
  data: FleetHistory;
  period: FleetPeriod;
  tz: string;
}) {
  const from = Date.parse(data.starts_at);
  const to = Date.parse(data.ends_at);
  const day = period === "24h";
  const label = new Intl.DateTimeFormat(
    currentLocale(),
    day
      ? { timeZone: tz, hour: "numeric", minute: "2-digit" }
      : { timeZone: tz, weekday: "short", month: "short", day: "numeric" },
  );
  // Use local bucket boundaries so midnight stays aligned through DST.
  const ticks = data.t
    .map((instant) => Date.parse(instant))
    .filter((at) => {
      const position = (at - from) / (to - from);
      return position > 0.09 && position < 0.91 && (!day || new Date(at).getHours() % 3 === 0);
    });
  const ends = new Intl.DateTimeFormat(currentLocale(), {
    timeZone: tz,
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
  return (
    <StatsPanel title={uiText("fleet.activity")} status={<StateLegend />}>
      <div className="grid grid-cols-[10rem_minmax(0,1fr)] items-center gap-x-4 gap-y-3 px-4 py-4">
        <span aria-hidden />
        <div
          aria-hidden
          className="@container relative flex justify-between text-xs whitespace-nowrap text-muted-foreground tabular-nums"
        >
          <span>{ends.format(from)}</span>
          {ticks.map((at) => (
            <span
              key={at}
              className={`absolute hidden -translate-x-1/2 ${Math.min(at - from, to - at) / (to - from) < 0.18 ? "@min-[88rem]:block" : "@min-[50rem]:block"}`}
              style={{ left: `${(100 * (at - from)) / (to - from)}%` }}
            >
              {label.format(at)}
            </span>
          ))}
          <span>{ends.format(to)}</span>
        </div>
        {data.rows.map((row) => (
          <div className="contents" key={row.printer_id}>
            <Link
              href={`/printers/${row.printer_id}?tab=telemetry`}
              className="text-sm font-medium wrap-anywhere hover:underline"
            >
              {row.name}
            </Link>
            <StateSegments
              name={row.name}
              intervals={row.state}
              from={from}
              to={to}
              ticks={ticks}
              tz={tz}
            />
          </div>
        ))}
      </div>
    </StatsPanel>
  );
}

/** Printing share of each printer's available time, per hour or per day. Home shows it too. */
export function UtilizationHeatmap({
  data,
  period,
  tz,
  fill = false,
}: {
  data: FleetHistory;
  period: FleetPeriod;
  tz: string;
  /** Fill a fixed-height box: the rows share its height instead of leaving it empty below. */
  fill?: boolean;
}) {
  const columns = data.t.length;
  // Label about eight columns so the axis never runs into itself.
  const every = Math.max(1, Math.ceil(columns / 8));
  const time = new Intl.DateTimeFormat(
    currentLocale(),
    period === "24h"
      ? { timeZone: tz, hour: "2-digit", minute: "2-digit" }
      : { timeZone: tz, weekday: "short", day: "numeric" },
  );

  const wide = data.t.length <= WIDE_COLUMNS;
  const fleet = data.t.map((_, index) => {
    let printing = 0;
    let available = 0;
    for (const row of data.rows) {
      printing += row.utilization[index]?.printing_seconds ?? 0;
      available += row.utilization[index]?.available_seconds ?? 0;
    }
    return {
      printing_seconds: printing,
      available_seconds: available,
      rate: available > 0 ? printing / available : null,
    };
  });
  const fleetPrinting = fleet.reduce((sum, cell) => sum + cell.printing_seconds, 0);
  const fleetAvailable = fleet.reduce((sum, cell) => sum + cell.available_seconds, 0);
  const fleetRate = fleetAvailable > 0 ? fleetPrinting / fleetAvailable : null;
  const cells = (row: Row["utilization"]) =>
    row.map((cell, index) => {
      const shown = cell.rate === null ? "—" : share(cell.rate);
      return (
        <td
          key={data.t[index]}
          // A one-pixel cell height lets the chip take the whole row when the rows stretch.
          className={fill ? "h-px p-0.5" : "p-0.5"}
          title={uiText("fleet.utilizationCell", {
            time: time.format(new Date(data.t[index]!)),
            share: shown,
            printing: duration(cell.printing_seconds),
          })}
        >
          <span
            className={cn(
              "flex items-center justify-center rounded-sm font-mono tabular-nums",
              fill ? "h-full min-h-7" : "h-7",
              cell.rate === null && "bg-muted/60",
            )}
            style={cell.rate === null ? undefined : heat(cell.rate)}
          >
            {wide ? shown : <span className="sr-only">{shown}</span>}
          </span>
        </td>
      );
    });
  const total = (rate: number | null) => (
    <td className="px-3 text-end font-mono font-medium tabular-nums">
      {rate === null ? "—" : share(rate)}
    </td>
  );
  return (
    <StatsPanel
      title={uiText("fleet.utilization")}
      className={fill ? "flex h-full flex-col" : undefined}
      status={
        <span className="flex items-center gap-2">
          {uiText("fleet.lessBusy")}
          <span aria-hidden className="flex gap-0.5">
            {[0, 0.25, 0.5, 0.75, 1].map((rate) => (
              <span key={rate} className="size-3 rounded-sm" style={heat(rate)} />
            ))}
          </span>
          {uiText("fleet.moreBusy")}
        </span>
      }
    >
      <table
        className={cn("w-full table-fixed text-xs", fill && "min-h-0 flex-1")}
        aria-label={uiText("fleet.utilization")}
      >
        <thead>
          <tr className={cn("text-muted-foreground", fill && "h-9")}>
            <th scope="col" className="w-48 px-4 py-2 text-start font-medium">
              {uiText("Printer")}
            </th>
            {data.t.map((instant, index) => {
              const label = time.format(new Date(instant));
              return (
                <th
                  key={instant}
                  scope="col"
                  className="overflow-visible px-0 py-2 text-start font-mono font-normal whitespace-nowrap"
                >
                  {index % every === 0 ? label : <span className="sr-only">{label}</span>}
                </th>
              );
            })}
            <th scope="col" className="w-20 px-3 py-2 text-end font-medium">
              {uiText("fleet.periodTotal")}
            </th>
          </tr>
        </thead>
        <tbody>
          {data.rows.map((row) => (
            <tr key={row.printer_id} className="border-t border-border">
              <th scope="row" className="truncate px-4 py-1.5 text-start font-medium">
                <Link
                  href={`/printers/${row.printer_id}?tab=telemetry`}
                  className="hover:underline"
                >
                  {row.name}
                </Link>
              </th>
              {cells(row.utilization)}
              {total(usage(row).rate)}
            </tr>
          ))}
        </tbody>
        {data.rows.length > 1 && (
          <tfoot>
            <tr className="border-t-2 border-border">
              <th scope="row" className="truncate px-4 py-1.5 text-start font-semibold">
                {uiText("fleet.allPrinters")}
              </th>
              {cells(fleet)}
              {total(fleetRate)}
            </tr>
          </tfoot>
        )}
      </table>
    </StatsPanel>
  );
}
