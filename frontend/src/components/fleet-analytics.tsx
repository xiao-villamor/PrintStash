import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { SummaryStrip, type SummaryItem } from "@/components/statistics/summary-strip";
import { TabBar } from "@/components/ui/tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { getFleetHistory, type FleetHistory, type FleetPeriod } from "@/lib/api/analytics";
import { Link } from "@/lib/link";
import { currentLocale, knownUiText, uiText } from "@/lib/locale";

type Row = FleetHistory["rows"][number];
type PrinterState = Row["state"][number]["state"];
type KnownState = NonNullable<PrinterState>;
// Printing is the one strong colour; paused is a status; idle and offline
// recede so a short print still stands out against a long idle day.
const STATE_COLOR = {
  printing: "bg-chart-blue",
  paused: "bg-chart-amber",
  idle: "bg-state-idle",
  offline: "bg-state-offline",
} satisfies Record<KnownState, string>;
const STATES = ["printing", "paused", "idle", "offline"] as const;
// Few enough columns to print each rate inside its cell.
const WIDE_COLUMNS = 12;

/** Busier hours are a deeper shade of the chart colour. */
function heat(rate: number) {
  return {
    backgroundColor: `color-mix(in srgb, var(--chart-1) ${Math.round(10 + rate * 70)}%, transparent)`,
  };
}

interface Segment {
  /** Start and width as fractions of the period. */
  left: number;
  width: number;
  state: PrinterState;
  startsAt: number;
  endsAt: number;
}

function timeline(intervals: Row["state"], from: number, to: number) {
  const segments: Segment[] = [];
  for (const interval of intervals) {
    const startsAt = Math.max(from, Date.parse(interval.starts_at));
    const endsAt = Math.min(to, Date.parse(interval.ends_at));
    if (endsAt <= startsAt) continue;
    const previous = segments.at(-1);
    if (previous && previous.endsAt === startsAt && previous.state === interval.state) {
      previous.endsAt = endsAt;
      previous.width = (endsAt - previous.startsAt) / (to - from);
    } else {
      segments.push({
        left: (startsAt - from) / (to - from),
        width: (endsAt - startsAt) / (to - from),
        state: interval.state,
        startsAt,
        endsAt,
      });
    }
  }
  // Prints and pauses draw last so a short one is never hidden by idle time.
  const rank = (state: PrinterState) => (state === "printing" || state === "paused" ? 1 : 0);
  return segments.sort((a, b) => rank(a.state) - rank(b.state));
}

/** Seconds spent in each printer state. */
interface StateSeconds {
  printing: number;
  idle: number;
  paused: number;
  offline: number;
}

function emptyStateSeconds(): StateSeconds {
  return { printing: 0, idle: 0, paused: 0, offline: 0 };
}

/** Seconds a printer spent in each state inside the period. */
function stateSeconds(intervals: Row["state"], from: number, to: number) {
  const seconds = emptyStateSeconds();
  for (const interval of intervals) {
    if (interval.state === null) continue;
    const start = Math.max(from, Date.parse(interval.starts_at));
    const end = Math.min(to, Date.parse(interval.ends_at));
    if (end > start) seconds[interval.state] += (end - start) / 1000;
  }
  return seconds;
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

/** "3 h 20 min" in the reader's language, down to whole minutes. */
function duration(seconds: number) {
  const locale = currentLocale();
  const minutes = Math.round(seconds / 60);
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const unit = (value: number, kind: "hour" | "minute") =>
    new Intl.NumberFormat(locale, { style: "unit", unit: kind, unitDisplay: "short" }).format(
      value,
    );
  if (hours >= 48) {
    const days = Math.floor(hours / 24);
    const leftover = hours % 24;
    const day = new Intl.NumberFormat(locale, {
      style: "unit",
      unit: "day",
      unitDisplay: "short",
    }).format(days);
    return leftover === 0 ? day : `${day} ${unit(leftover, "hour")}`;
  }
  if (hours === 0) return unit(rest, "minute");
  return rest === 0 ? unit(hours, "hour") : `${unit(hours, "hour")} ${unit(rest, "minute")}`;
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
      : { timeZone: tz, weekday: "short", day: "numeric" },
  );
  const ticks = data.t
    .map((instant, index) => ({
      index,
      label: time.format(new Date(instant)),
      at: (Date.parse(instant) - from) / (to - from),
    }))
    // The first bucket can start before the period; keep labels on the bar.
    .filter((tick) => tick.index % every === 0 && tick.at >= 0 && tick.at < 0.95);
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
  const fleet = emptyStateSeconds();
  const rows = data.rows.map((row) => {
    const seconds = stateSeconds(row.state, from, to);
    for (const state of STATES) fleet[state] += seconds[state];
    return { row, seconds, ...usage(row) };
  });
  return (
    <StatsPanel
      title={uiText("fleet.activity")}
      status={
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
          {STATES.map((state) => (
            <span key={state} className="flex items-center gap-1.5">
              <span
                aria-hidden
                className={`size-3 rounded-sm border border-border ${STATE_COLOR[state]}`}
              />
              {knownUiText(state)}
              <span className="font-mono tabular-nums">{duration(fleet[state])}</span>
            </span>
          ))}
          <span className="flex items-center gap-1.5">
            <span aria-hidden className="size-3 rounded-sm border border-border" />
            {uiText("No data")}
          </span>
        </span>
      }
    >
      <div className="grid grid-cols-[12rem_minmax(0,1fr)] gap-x-4 gap-y-3 px-4 py-3">
        <span aria-hidden />
        <div aria-hidden className="relative h-4 font-mono text-xs text-muted-foreground">
          {ticks.map((tick) => (
            <span
              key={tick.index}
              className="absolute top-0 whitespace-nowrap"
              style={{ left: `${100 * tick.at}%` }}
            >
              {tick.label}
            </span>
          ))}
        </div>
        {rows.map(({ row, seconds, printing, rate }) => (
          <div key={row.printer_id} className="contents">
            <div className="min-w-0">
              <Link
                href={`/printers/${row.printer_id}?tab=telemetry`}
                className="block truncate text-sm font-medium hover:underline"
              >
                {row.name}
              </Link>
              <p className="truncate text-xs text-muted-foreground">
                {rate !== null && printing > 0
                  ? uiText("fleet.printingShare", { share: share(rate), time: duration(printing) })
                  : STATES.filter((state) => seconds[state] > 0)
                      .sort((a, b) => seconds[b] - seconds[a])
                      .slice(0, 2)
                      .map((state) => `${knownUiText(state)} ${duration(seconds[state])}`)
                      .join(" · ") || uiText("No data")}
              </p>
            </div>
            <div
              role="img"
              aria-label={uiText("fleet.activityOf", {
                name: row.name,
                summary: STATES.filter((state) => seconds[state] > 0)
                  .map((state) => `${knownUiText(state)} ${duration(seconds[state])}`)
                  .join(", "),
              })}
              className="relative h-8 self-center overflow-hidden rounded-md border border-border"
            >
              {ticks.map((tick) => (
                <span
                  key={tick.index}
                  aria-hidden
                  className="absolute inset-y-0 w-px bg-border"
                  style={{ left: `${100 * tick.at}%` }}
                />
              ))}
              {timeline(row.state, from, to).map((item) => {
                const label = item.state === null ? uiText("No data") : knownUiText(item.state);
                const active = item.state === "printing" || item.state === "paused";
                return (
                  <span
                    key={`${item.state}-${item.startsAt}`}
                    title={`${label} · ${moment.format(item.startsAt)}–${moment.format(item.endsAt)} · ${duration((item.endsAt - item.startsAt) / 1000)}`}
                    className={`absolute ${active ? "inset-y-1 rounded-sm" : "inset-y-0"} ${item.state ? STATE_COLOR[item.state] : ""}`}
                    style={{
                      left: `${100 * item.left}%`,
                      // A print of a few minutes still shows on a week.
                      width: active ? `max(${100 * item.width}%, 3px)` : `${100 * item.width}%`,
                    }}
                  />
                );
              })}
            </div>
          </div>
        ))}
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
            printing: duration(cell.printing_seconds),
          })}
        >
          <span
            className={`flex h-7 items-center justify-center rounded-sm font-mono tabular-nums ${cell.rate === null ? "bg-muted/60" : ""}`}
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
      <table className="w-full table-fixed text-xs" aria-label={uiText("fleet.utilization")}>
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
