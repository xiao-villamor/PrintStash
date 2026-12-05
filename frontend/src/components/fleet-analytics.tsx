import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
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
};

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
          <Card>
            <CardHeader>
              <CardTitle>{uiText("fleet.utilization")}</CardTitle>
            </CardHeader>
            <CardContent className="overflow-auto">
              <table className="min-w-full text-xs" aria-label={uiText("fleet.utilization")}>
                <thead>
                  <tr>
                    <th scope="col" className="p-2 text-start">
                      {uiText("Printer")}
                    </th>
                    {data.t.map((instant) => (
                      <th key={instant} scope="col" className="p-2 text-start whitespace-nowrap">
                        {time.format(new Date(instant))}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.rows.map((row) => (
                    <tr key={row.printer_id} className="border-t border-border">
                      <th scope="row" className="p-2 text-start whitespace-nowrap">
                        <Link href={`/printers/${row.printer_id}?tab=telemetry`}>{row.name}</Link>
                      </th>
                      {row.utilization.map((cell, index) => (
                        <td
                          key={data.t[index]}
                          className="p-2 text-center whitespace-nowrap"
                          style={
                            cell.rate === null
                              ? undefined
                              : {
                                  backgroundColor: `color-mix(in srgb, var(--chart-1) ${Math.round(10 + cell.rate * 45)}%, transparent)`,
                                }
                          }
                          title={uiText("fleet.utilizationSeconds", {
                            printing: Math.round(cell.printing_seconds),
                            available: Math.round(cell.available_seconds),
                          })}
                        >
                          {cell.rate === null ? "—" : number.format(cell.rate)}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>{uiText("fleet.stateHistory")}</CardTitle>
            </CardHeader>
            <CardContent className="space-y-3">
              {data.rows.map((row) => (
                <div key={row.printer_id} className="grid gap-1">
                  <Link
                    href={`/printers/${row.printer_id}?tab=telemetry`}
                    className="w-fit text-xs"
                  >
                    {row.name}
                  </Link>
                  <div className="relative h-4 overflow-hidden rounded border border-border">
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
            </CardContent>
          </Card>
        </div>
      )}
    </section>
  );
}
