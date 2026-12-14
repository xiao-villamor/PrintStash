import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { TabBar } from "@/components/ui/tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { getFleetHistory, type FleetHistory, type FleetPeriod } from "@/lib/api/analytics";
import { Link } from "@/lib/link";
import {
  duration,
  type KnownState,
  stateSeconds,
  STATES,
} from "@/features/printers/state-timeline";
import { StateSegments, StateSwatch } from "@/features/printers/state-segments";
import { currentLocale, knownUiText, uiText } from "@/lib/locale";

type Row = FleetHistory["rows"][number];
const stateLabels = {
  printing: "Printing",
  paused: "Paused",
  idle: "Idle",
  offline: "Offline",
} as const satisfies Record<KnownState, string>;

function activityDuration(seconds: number) {
  return seconds > 0 && seconds < 60 ? `<${duration(60)}` : duration(seconds);
}

// Few enough columns to print each rate inside its cell.
const WIDE_COLUMNS = 12;

/** Busier hours are a deeper shade of the chart colour. */
function heat(rate: number) {
  return {
    backgroundColor: `color-mix(in srgb, var(--chart-1) ${Math.round(24 + rate * 28)}%, transparent)`,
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

function isFleetHistory(
  value: Awaited<ReturnType<typeof getFleetHistory>> | undefined,
): value is FleetHistory {
  return value !== undefined && "t" in value;
}

export function FleetAnalytics() {
  const [period, setPeriod] = useState<FleetPeriod>("24h");
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const query = useQuery({
    queryKey: ["fleet-analytics-history", period, tz],
    queryFn: ({ signal }) => getFleetHistory(period, tz, signal),
    placeholderData: keepPreviousData,
    staleTime: 30_000,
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
      value: activityDuration(printing),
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

function axis(data: FleetHistory, period: FleetPeriod, tz: string) {
  const from = Date.parse(data.starts_at);
  const to = Date.parse(data.ends_at);
  const columns = data.t.length;
  // Label about eight columns so the axis never runs into itself.
  const every = Math.max(1, Math.ceil(columns / 8));
  const time = new Intl.DateTimeFormat(
    currentLocale(),
    period === "24h"
      ? { timeZone: tz, hour: "2-digit", minute: "2-digit" }
      : { timeZone: tz, month: "short", day: "numeric" },
  );
  const ticks = data.t
    .map((instant, index) => ({
      index,
      label: time.format(new Date(instant)),
      at: (Date.parse(instant) - from) / (to - from),
    }))
    // The first bucket can start before the period; keep labels on the bar.
    .filter((tick) => tick.index % every === 0 && tick.at >= 0.05 && tick.at <= 0.95);
  return { from, to, ticks, time, every };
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
  const { from, to, ticks } = axis(data, period, tz);
  const moment = new Intl.DateTimeFormat(
    currentLocale(),
    period === "24h"
      ? { timeZone: tz, hour: "2-digit", minute: "2-digit" }
      : { timeZone: tz, weekday: "short", hour: "2-digit", minute: "2-digit" },
  );
  const rows = data.rows.map((row) => {
    const seconds = stateSeconds(row.state, from, to);
    // Unobserved time includes gaps before a printer first reported.
    const observed = STATES.reduce((sum, state) => sum + seconds[state], 0);
    const missing = Math.max(0, Math.round(to - from - observed * 1000) / 1000);
    return { row, seconds, missing };
  });
  const columns = [...STATES, null].filter(
    (state) => state !== "paused" || rows.some(({ seconds }) => seconds.paused > 0),
  );
  const range = new Intl.DateTimeFormat(currentLocale(), {
    timeZone: tz,
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
  });
  return (
    <StatsPanel title={uiText("fleet.activity")} status={range.formatRange(from, to)}>
      <div className="overflow-x-auto">
        <table
          className="w-full min-w-[78rem] table-fixed text-xs tabular-nums"
          aria-label={uiText("fleet.activity")}
        >
          <thead>
            <tr className="text-muted-foreground">
              <th scope="col" className="w-48 px-4 py-3 text-start font-medium">
                {uiText("Printer")}
              </th>
              <th scope="col" className="px-2 font-normal">
                <span className="sr-only">{uiText("Time")}</span>
                <div aria-hidden className="relative h-4">
                  {ticks.map((tick) => (
                    <span
                      key={tick.index}
                      className="absolute top-0 -translate-x-1/2 whitespace-nowrap"
                      style={{ left: `${100 * tick.at}%` }}
                    >
                      {tick.label}
                    </span>
                  ))}
                </div>
              </th>
              {columns.map((state) => (
                <th
                  key={state ?? "missing"}
                  scope="col"
                  className="w-28 px-2 last:pe-4 text-end font-medium"
                >
                  <span className="inline-flex items-center gap-1.5">
                    <StateSwatch state={state} />
                    {state ? uiText(stateLabels[state]) : uiText("No data")}
                  </span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map(({ row, seconds, missing }) => {
              const totals = columns.map((state) => ({
                state,
                label: state ? knownUiText(state) : uiText("No data"),
                value: state ? seconds[state] : missing,
              }));
              return (
                <tr key={row.printer_id} className="border-t border-border hover:bg-muted/30">
                  <th
                    scope="row"
                    className="px-4 py-3 text-start text-sm font-medium wrap-anywhere"
                  >
                    <Link
                      href={`/printers/${row.printer_id}?tab=telemetry`}
                      className="hover:underline"
                    >
                      {row.name}
                    </Link>
                  </th>
                  <td className="px-2">
                    <div
                      role="img"
                      aria-label={uiText("fleet.activityOf", {
                        name: row.name,
                        summary: totals
                          .filter((item) => item.value > 0)
                          .map((item) => `${item.label} ${activityDuration(item.value)}`)
                          .join(", "),
                      })}
                      className="relative h-6 overflow-hidden"
                    >
                      <span
                        aria-hidden
                        className="absolute inset-x-0 top-1/2 border-t border-dashed border-muted-foreground/40"
                      />
                      {ticks.map((tick) => (
                        <span
                          key={tick.index}
                          aria-hidden
                          className="absolute inset-y-0 w-px bg-border"
                          style={{ left: `${100 * tick.at}%` }}
                        />
                      ))}
                      <StateSegments
                        intervals={row.state}
                        from={from}
                        to={to}
                        describe={(start, end) =>
                          `${moment.format(start)}–${moment.format(end)} · ${activityDuration((end - start) / 1000)}`
                        }
                      />
                    </div>
                  </td>
                  {totals.map(({ state, value }) => (
                    <td
                      key={state ?? "missing"}
                      className={`px-2 last:pe-4 text-end ${value && state === "printing" ? "font-semibold" : "text-muted-foreground"}`}
                    >
                      {value ? activityDuration(value) : "—"}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </StatsPanel>
  );
}

function UtilizationHeatmap({
  data,
  period,
  tz,
}: {
  data: FleetHistory;
  period: FleetPeriod;
  tz: string;
}) {
  const { time, every } = axis(data, period, tz);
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
          className="p-0.5"
          title={uiText("fleet.utilizationCell", {
            time: time.format(new Date(data.t[index]!)),
            share: shown,
            printing: activityDuration(cell.printing_seconds),
          })}
        >
          <span
            className={`flex h-7 items-center justify-center rounded-sm tabular-nums ${cell.rate === null ? "text-muted-foreground" : cell.rate === 0 ? "bg-muted text-muted-foreground" : "font-medium"}`}
            style={cell.rate ? heat(cell.rate) : undefined}
          >
            {wide || cell.rate ? shown : <span className="sr-only">{shown}</span>}
          </span>
        </td>
      );
    });
  const total = (rate: number | null) => (
    <td className="px-3 text-end font-medium tabular-nums">{rate === null ? "—" : share(rate)}</td>
  );
  return (
    <StatsPanel
      title={uiText("fleet.utilization")}
      status={
        <span className="flex items-center gap-2">
          {uiText("fleet.lessBusy")}
          <span aria-hidden className="flex gap-0.5">
            {[0, 0.25, 0.5, 0.75, 1].map((rate) => (
              <span
                key={rate}
                className="size-3 rounded-sm bg-muted"
                style={rate ? heat(rate) : undefined}
              />
            ))}
          </span>
          {uiText("fleet.moreBusy")}
        </span>
      }
    >
      <div className="overflow-x-auto">
        <table
          className="w-full min-w-[78rem] table-fixed text-xs"
          aria-label={uiText("fleet.utilization")}
        >
          <thead>
            <tr className="text-muted-foreground">
              <th scope="col" className="w-48 px-4 py-2 text-start font-medium">
                {uiText("Printer")}
              </th>
              {data.t.map((instant, index) => {
                const label = time.format(new Date(instant));
                return (
                  <th
                    key={instant}
                    scope="col"
                    className="overflow-visible px-0 py-2 text-center font-normal whitespace-nowrap"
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
                <th scope="row" className="wrap-anywhere px-4 py-1.5 text-start font-medium">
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
                <th scope="row" className="wrap-anywhere px-4 py-1.5 text-start font-semibold">
                  {uiText("fleet.allPrinters")}
                </th>
                {cells(fleet)}
                {total(fleetRate)}
              </tr>
            </tfoot>
          )}
        </table>
      </div>
    </StatsPanel>
  );
}
