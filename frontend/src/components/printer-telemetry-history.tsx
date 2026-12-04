import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceArea,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { inputClasses } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { getTelemetrySeries, TELEMETRY_STEPS, type TelemetrySeries } from "@/lib/api/analytics";
import { currentLocale, knownUiText, uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";

const PRESETS = [
  ["15m", 15 * 60_000],
  ["1h", 60 * 60_000],
  ["6h", 6 * 60 * 60_000],
  ["24h", 24 * 60 * 60_000],
  ["7d", 7 * 24 * 60 * 60_000],
  ["30d", 30 * 24 * 60 * 60_000],
  ["90d", 90 * 24 * 60 * 60_000],
] as const;
const SERIES = ["nozzle", "bed", "chamber", "fan"] as const;
const SENSOR_STYLE = [
  { key: "nozzle", labelKey: "Hotend", stroke: "var(--chart-1)", dash: undefined },
  { key: "bed", labelKey: "Bed", stroke: "var(--chart-2)", dash: "5 2" },
  { key: "chamber", labelKey: "Chamber", stroke: "var(--chart-3)", dash: "2 2" },
] as const;
const GAP_LABEL = {
  offline: "Offline",
  no_data: "No data",
  retention: "Data removed by retention",
} as const;

function formatValue(value: number | null | undefined) {
  return value == null
    ? "—"
    : new Intl.NumberFormat(currentLocale(), { maximumFractionDigits: 1 }).format(value);
}

function band(min: number | null | undefined, max: number | null | undefined) {
  return min == null || max == null ? null : [min, max];
}

function TelemetryGraphs({
  data,
  zoom,
}: {
  data: TelemetrySeries;
  zoom: (from: number, to: number) => void;
}) {
  const syncId = useId();
  const tableId = useId();
  const [tableOpen, setTableOpen] = useState(false);
  const [selection, setSelection] = useState<{ start: number; end: number } | null>(null);
  const from = Date.parse(data.from);
  const to = Date.parse(data.to);
  // Subpixel spans still affect coverage. Drawing thousands of invisible
  // rectangles would make long histories expensive without revealing more.
  const minimumVisibleSpan = (to - from) / 1000;
  const visibleGaps = data.gaps.filter(
    (gap) => Date.parse(gap.to) - Date.parse(gap.from) >= minimumVisibleSpan,
  );
  const visibleStates = data.state.filter(
    (interval) =>
      Date.parse(interval.ends_at) - Date.parse(interval.starts_at) >= minimumVisibleSpan,
  );
  const timeOptions: Intl.DateTimeFormatOptions = {
    timeZone: data.tz,
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  };
  if (data.step.endsWith("s")) timeOptions.second = "2-digit";
  const formatTime = new Intl.DateTimeFormat(currentLocale(), timeOptions);
  const points = data.t.map((time, index) => {
    const nozzle = data.series.nozzle;
    const bed = data.series.bed;
    const chamber = data.series.chamber;
    const at = Math.max(from, Date.parse(time));
    return {
      at,
      end: data.t[index + 1] ? Date.parse(data.t[index + 1]) : to,
      coverage: data.coverage[index],
      nozzle: nozzle?.avg[index],
      bed: bed?.avg[index],
      chamber: chamber?.avg[index],
      nozzleBand: band(nozzle?.min[index], nozzle?.max[index]),
      bedBand: band(bed?.min[index], bed?.max[index]),
      chamberBand: band(chamber?.min[index], chamber?.max[index]),
      fan: data.series.fan?.last[index],
    };
  });

  function chart(temperature: boolean) {
    return (
      <div className="min-w-0">
        <ResponsiveContainer width="100%" height={208}>
          <ComposedChart
            data={points}
            syncId={syncId}
            onMouseDown={(event) => {
              if (event?.activeLabel === undefined) return;
              const start = Number(event.activeLabel);
              if (Number.isFinite(start)) setSelection({ start, end: start });
            }}
            onMouseMove={(event) => {
              if (event?.activeLabel === undefined) return;
              const end = Number(event.activeLabel);
              if (Number.isFinite(end)) setSelection((prior) => prior && { ...prior, end });
            }}
            onMouseUp={() => {
              if (selection && selection.start !== selection.end) {
                zoom(
                  Math.min(selection.start, selection.end),
                  Math.max(selection.start, selection.end),
                );
              }
              setSelection(null);
            }}
          >
            <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
            <XAxis
              dataKey="at"
              type="number"
              domain={[from, to]}
              tickFormatter={(value: number) => formatTime.format(value)}
              minTickGap={32}
            />
            <YAxis
              unit={temperature ? " °C" : "%"}
              domain={temperature ? ["auto", "auto"] : [0, 100]}
            />
            <Tooltip
              isAnimationActive={false}
              labelFormatter={(value) => {
                const point = points.find((candidate) => candidate.at === Number(value));
                if (!point) return "";
                return `${formatTime.format(point.at)} – ${formatTime.format(point.end)} · ${point.coverage.received}/${point.coverage.expected}`;
              }}
            />
            {visibleGaps.map((gap) => (
              <ReferenceArea
                key={gap.from}
                x1={Date.parse(gap.from)}
                x2={Date.parse(gap.to)}
                fill="var(--muted-foreground)"
                fillOpacity={gap.reason === "offline" ? 0.18 : 0.08}
                strokeOpacity={0}
              />
            ))}
            {temperature ? (
              SENSOR_STYLE.flatMap(({ key, labelKey, stroke, dash }) => [
                <Area
                  key={`${key}-band`}
                  type="linear"
                  dataKey={`${key}Band`}
                  name={uiText(labelKey)}
                  fill={stroke}
                  fillOpacity={0.12}
                  stroke="none"
                  isAnimationActive={false}
                  connectNulls={false}
                />,
                <Line
                  key={key}
                  type="linear"
                  dataKey={key}
                  name={uiText(labelKey)}
                  stroke={stroke}
                  strokeDasharray={dash}
                  strokeWidth={2}
                  dot={false}
                  isAnimationActive={false}
                  connectNulls={false}
                />,
              ])
            ) : (
              <Line
                dataKey="fan"
                name={uiText("Fan")}
                stroke="var(--chart-4)"
                strokeWidth={2}
                dot={false}
                isAnimationActive={false}
                connectNulls={false}
              />
            )}
            {data.partial_last && points.at(-1) && (
              <ReferenceArea
                x1={points.at(-1)?.at}
                x2={to}
                fill="var(--card)"
                fillOpacity={0.45}
                strokeOpacity={0}
              />
            )}
            {selection && (
              <ReferenceArea
                x1={selection.start}
                x2={selection.end}
                fill="var(--primary)"
                fillOpacity={0.2}
                strokeOpacity={0}
              />
            )}
          </ComposedChart>
        </ResponsiveContainer>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <figure aria-label={uiText("Printer state")}>
        <figcaption className="mb-1 text-xs text-muted-foreground">
          {uiText("Printer state")}
        </figcaption>
        <div className="relative h-4 overflow-hidden rounded border border-border">
          {visibleStates.map((interval) => {
            const start = Date.parse(interval.starts_at);
            const end = Date.parse(interval.ends_at);
            const label = `${knownUiText(interval.state ?? "No data")} · ${formatTime.format(start)} – ${formatTime.format(end)}`;
            const color =
              interval.state === "printing"
                ? "bg-chart-blue"
                : interval.state === "paused"
                  ? "bg-chart-violet"
                  : interval.state === "idle"
                    ? "bg-chart-cyan"
                    : interval.state === "offline"
                      ? "bg-muted-foreground"
                      : "bg-muted";
            return (
              <span
                key={interval.starts_at}
                className={`absolute inset-y-0 ${color}`}
                title={label}
                style={{
                  left: `${(100 * (start - from)) / (to - from)}%`,
                  width: `${(100 * (end - start)) / (to - from)}%`,
                }}
              >
                <span className="sr-only">{label}</span>
              </span>
            );
          })}
        </div>
      </figure>
      <figure aria-label={uiText("Temperatures")}>
        <figcaption className="flex flex-wrap gap-3 text-xs text-muted-foreground">
          {SENSOR_STYLE.map(({ key, labelKey, stroke, dash }) => (
            <span key={key} className="inline-flex items-center gap-1">
              <svg width="16" height="8" aria-hidden="true">
                <line
                  x1="0"
                  x2="16"
                  y1="4"
                  y2="4"
                  stroke={stroke}
                  strokeWidth="2"
                  strokeDasharray={dash}
                />
              </svg>
              {uiText(labelKey)}
            </span>
          ))}
        </figcaption>
        {chart(true)}
      </figure>
      <figure aria-label={uiText("Fan")}>
        <figcaption className="text-xs text-muted-foreground">{uiText("Fan")} (%)</figcaption>
        {chart(false)}
      </figure>
      {data.gaps.length > 0 && (
        <p className="text-xs text-muted-foreground">
          {[...new Set(data.gaps.map(({ reason }) => reason))]
            .map((reason) => uiText(GAP_LABEL[reason]))
            .join(" · ")}
        </p>
      )}
      <div className="rounded border border-border p-3">
        <Button
          variant="ghost"
          size="sm"
          aria-expanded={tableOpen}
          aria-controls={tableId}
          onClick={() => setTableOpen((open) => !open)}
        >
          {uiText("View data table")}
        </Button>
        <div id={tableId} hidden={!tableOpen} className="max-h-80 overflow-auto">
          <table
            className="w-full text-start text-xs tabular-nums"
            aria-label={uiText("Telemetry data")}
          >
            <thead>
              <tr className="text-start text-muted-foreground">
                <th scope="col" className="p-2 text-start">
                  {uiText("Time")}
                </th>
                {SENSOR_STYLE.map(({ key, labelKey }) => (
                  <th key={key} scope="col" className="p-2 text-start">
                    {uiText("telemetry.temperatureColumn", { sensor: uiText(labelKey) })}
                  </th>
                ))}
                <th scope="col" className="p-2 text-start">
                  {uiText("Fan")} (%)
                </th>
                <th scope="col" className="p-2 text-start">
                  {uiText("Coverage")}
                </th>
              </tr>
            </thead>
            <tbody>
              {points.map((point) => (
                <tr key={point.at} className="border-t border-border">
                  <th scope="row" className="p-2 text-start font-normal">
                    {formatTime.format(point.at)} – {formatTime.format(point.end)}
                  </th>
                  <td className="p-2">{formatValue(point.nozzle)}</td>
                  <td className="p-2">{formatValue(point.bed)}</td>
                  <td className="p-2">{formatValue(point.chamber)}</td>
                  <td className="p-2">{formatValue(point.fan)}</td>
                  <td className="p-2">
                    {point.coverage.received}/{point.coverage.expected}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

export function PrinterTelemetryHistory({ printerId }: { printerId: number }) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const viewId = useId();
  const preset = PRESETS.find(([value]) => value === params.get("range")) ?? PRESETS[0];
  const step = TELEMETRY_STEPS.find((value) => value === params.get("step")) ?? "auto";
  const candidateJob = Number(params.get("job"));
  const jobId = Number.isSafeInteger(candidateJob) && candidateJob > 0 ? candidateJob : null;
  const explicitStart = params.get("from");
  const explicitEnd = params.get("to");
  const custom = Boolean(
    explicitStart && explicitEnd && Date.parse(explicitStart) < Date.parse(explicitEnd),
  );
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const query = useQuery({
    queryKey: [
      "printer-telemetry-series",
      printerId,
      jobId,
      preset[0],
      step,
      explicitStart,
      explicitEnd,
      timezone,
    ],
    queryFn: ({ signal }) => {
      if (jobId !== null && !custom) {
        return getTelemetrySeries({ printerId, jobId }, SERIES, step, timezone, { signal });
      }
      const now = Date.now();
      return getTelemetrySeries(
        {
          printerId,
          from: custom && explicitStart ? explicitStart : new Date(now - preset[1]).toISOString(),
          to: custom && explicitEnd ? explicitEnd : new Date(now).toISOString(),
        },
        SERIES,
        step,
        timezone,
        { signal },
      );
    },
    placeholderData: keepPreviousData,
    staleTime: 30_000,
  });

  function updateParams(update: (next: URLSearchParams) => void) {
    const next = new URLSearchParams(params);
    update(next);
    router.push(`${pathname}?${next.toString()}`, { resetScroll: false });
  }

  function resetZoom(next: URLSearchParams) {
    next.delete("from");
    next.delete("to");
  }

  const data = query.data;
  return (
    <section aria-label={uiText("Telemetry")} className="printer-desk-section space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <label htmlFor={`${viewId}-range`} className="grid gap-1 text-xs font-medium">
          {uiText("Range")}
          <select
            id={`${viewId}-range`}
            className={inputClasses}
            value={custom ? "custom" : jobId !== null ? "job" : preset[0]}
            onChange={(event) =>
              updateParams((next) => {
                const selected = event.currentTarget.value;
                if (selected !== "job") {
                  next.set("range", selected);
                  next.delete("job");
                }
                resetZoom(next);
              })
            }
          >
            {custom && <option value="custom">{uiText("Custom")}</option>}
            {jobId !== null && <option value="job">{uiText("This print")}</option>}
            {PRESETS.map(([value]) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
        <label htmlFor={`${viewId}-step`} className="grid gap-1 text-xs font-medium">
          {uiText("Step")}
          <select
            id={`${viewId}-step`}
            className={inputClasses}
            value={step}
            onChange={(event) =>
              updateParams((next) => next.set("step", event.currentTarget.value))
            }
          >
            <option value="auto">{uiText("Auto")}</option>
            {TELEMETRY_STEPS.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </label>
        {custom && (
          <Button variant="outline" size="sm" onClick={() => updateParams(resetZoom)}>
            {uiText("Reset zoom")}
          </Button>
        )}
      </div>
      {query.isError && (
        <ErrorState
          message={query.error.message}
          onRetry={() => void query.refetch()}
          retryLabel={uiText("Retry")}
        />
      )}
      {query.isPending && <Skeleton className="h-52" />}
      {data && "status" in data && (
        <p className="text-sm text-muted-foreground">
          {uiText("Telemetry history is unavailable.")}
        </p>
      )}
      {data && "t" in data && (
        <div aria-busy={query.isFetching} className={query.isFetching ? "opacity-60" : undefined}>
          <TelemetryGraphs
            data={data}
            zoom={(from, to) =>
              updateParams((next) => {
                next.set("from", new Date(from).toISOString());
                next.set("to", new Date(to).toISOString());
                next.set("step", "auto");
              })
            }
          />
        </div>
      )}
    </section>
  );
}
