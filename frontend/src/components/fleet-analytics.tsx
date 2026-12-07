import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { StatsPanel } from "@/components/statistics/stats-panel";
import { TabBar } from "@/components/ui/tabs";
import { Skeleton } from "@/components/ui/skeleton";
import { getFleetHistory, type FleetHistory, type FleetPeriod } from "@/lib/api/analytics";
import { Link } from "@/lib/link";
import { currentLocale, knownUiText, uiText } from "@/lib/locale";

const SPAN_CELLS = 480;
type PrinterState = FleetHistory["rows"][number]["state"][number]["state"];
const STATE_COLOR = {
  printing: "bg-chart-blue",
  idle: "bg-chart-cyan",
  paused: "bg-chart-violet",
  offline: "bg-muted-foreground",
} satisfies Record<NonNullable<PrinterState>, string>;
const STATES = ["printing", "idle", "paused", "offline"] as const;
// Few enough columns to print each rate inside its cell.
const WIDE_COLUMNS = 12;

/** Busier hours are a deeper shade of the chart colour. */
function heat(rate: number) {
  return {
    backgroundColor: `color-mix(in srgb, var(--chart-1) ${Math.round(10 + rate * 70)}%, transparent)`,
  };
}

function timeline(intervals: FleetHistory["rows"][number]["state"], from: number, to: number) {
  const segments: { left: number; right: number; state: PrinterState }[] = [];
  for (const interval of intervals) {
    const left = Math.round((SPAN_CELLS * (Date.parse(interval.starts_at) - from)) / (to - from));
    const right = Math.round((SPAN_CELLS * (Date.parse(interval.ends_at) - from)) / (to - from));
    if (left === right) continue;
    const previous = segments.at(-1);
    if (previous?.right === left && previous.state === interval.state) previous.right = right;
    else segments.push({ left, right, state: interval.state });
  }
  return segments;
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
  const number = new Intl.NumberFormat(currentLocale(), {
    style: "percent",
    maximumFractionDigits: 0,
  });
  const columns = data?.t.length ?? 0;
  const wide = columns <= WIDE_COLUMNS;
  // Label about eight columns so the header never runs into itself.
  const labelEvery = Math.max(1, Math.ceil(columns / 8));
  const time = new Intl.DateTimeFormat(
    currentLocale(),
    period === "24h"
      ? { timeZone: tz, hour: "2-digit", minute: "2-digit" }
      : { timeZone: tz, weekday: "short", day: "numeric" },
  );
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
                  <th scope="col" className="w-40 px-4 py-2 text-start font-medium">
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
                        {index % labelEvery === 0 ? (
                          label
                        ) : (
                          <span className="sr-only">{label}</span>
                        )}
                      </th>
                    );
                  })}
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
                    {row.utilization.map((cell, index) => {
                      const shown = cell.rate === null ? "—" : number.format(cell.rate);
                      return (
                        <td
                          key={data.t[index]}
                          className="p-0.5"
                          title={uiText("fleet.utilizationSeconds", {
                            printing: Math.round(cell.printing_seconds),
                            available: Math.round(cell.available_seconds),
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
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </StatsPanel>
          <StatsPanel
            title={uiText("fleet.stateHistory")}
            status={
              <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
                {STATES.map((state) => (
                  <span key={state} className="flex items-center gap-1.5">
                    <span aria-hidden className={`size-2.5 rounded-sm ${STATE_COLOR[state]}`} />
                    {knownUiText(state)}
                  </span>
                ))}
                <span className="flex items-center gap-1.5">
                  <span aria-hidden className="size-2.5 rounded-sm bg-muted" />
                  {uiText("No data")}
                </span>
              </span>
            }
          >
            <div className="flex flex-col gap-3 px-4 py-3">
              {data.rows.map((row) => (
                <div
                  key={row.printer_id}
                  className="grid grid-cols-[10rem_minmax(0,1fr)] items-center gap-3"
                >
                  <Link
                    href={`/printers/${row.printer_id}?tab=telemetry`}
                    className="truncate text-xs font-medium hover:underline"
                  >
                    {row.name}
                  </Link>
                  <div className="relative h-4 overflow-hidden rounded border border-border bg-muted">
                    {timeline(row.state, Date.parse(data.starts_at), Date.parse(data.ends_at)).map(
                      (item) => {
                        const label =
                          item.state === null ? uiText("No data") : knownUiText(item.state);
                        return (
                          <span
                            key={item.left}
                            title={label}
                            className={`absolute inset-y-0 ${item.state ? STATE_COLOR[item.state] : "bg-muted"}`}
                            style={{
                              left: `${(100 * item.left) / SPAN_CELLS}%`,
                              width: `${(100 * (item.right - item.left)) / SPAN_CELLS}%`,
                            }}
                          >
                            <span className="sr-only">{label}</span>
                          </span>
                        );
                      },
                    )}
                  </div>
                </div>
              ))}
            </div>
          </StatsPanel>
        </div>
      )}
    </section>
  );
}
