import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import { useId, useRef, useState } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ReferenceArea,
  ReferenceLine,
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
import { mergeTelemetryDelta, STEP_MS, telemetryCursor } from "@/features/printers/telemetry-delta";
import { supportsTelemetryStep } from "@/features/printers/telemetry-options";
import { useTelemetryRefresh } from "@/features/printers/telemetry-refresh";
import { parseApiInstant } from "@/lib/format";
import { Link } from "@/lib/link";
import type { PrintJobRead } from "@/types";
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
const SERIES = ["nozzle", "bed", "chamber", "nozzle_target", "bed_target", "fan"] as const;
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
  jobs,
}: {
  data: TelemetrySeries;
  jobs: readonly PrintJobRead[];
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
  const markers = data.job
    ? []
    : jobs.flatMap((job) => {
        const start = parseApiInstant(job.started_at)?.getTime() ?? null;
        const end = parseApiInstant(job.finished_at)?.getTime() ?? null;
        const started = start !== null && start >= from && start < to ? start : null;
        const finished = end !== null && end >= from && end < to ? end : null;
        return started !== null || finished !== null ? [{ job, started, finished }] : [];
      });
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
      nozzleTarget: data.series.nozzle_target?.last[index],
      bedTarget: data.series.bed_target?.last[index],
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
            {temperature && (
              <>
                <Line
                  type="stepAfter"
                  dataKey="nozzleTarget"
                  name={uiText("Hotend target")}
                  stroke="var(--chart-1)"
                  strokeDasharray="2 4"
                  dot={false}
                  isAnimationActive={false}
                  connectNulls={false}
                />
                <Line
                  type="stepAfter"
                  dataKey="bedTarget"
                  name={uiText("Bed target")}
                  stroke="var(--chart-2)"
                  strokeDasharray="2 4"
                  dot={false}
                  isAnimationActive={false}
                  connectNulls={false}
                />
              </>
            )}
            {temperature &&
              markers.flatMap(({ job, started, finished }) => [
                started === null ? null : (
                  <ReferenceLine
                    key={`${job.id}-start`}
                    x={started}
                    stroke="var(--muted-foreground)"
                  />
                ),
                finished === null ? null : (
                  <ReferenceLine
                    key={`${job.id}-end`}
                    x={finished}
                    stroke="var(--muted-foreground)"
                    strokeDasharray="3 3"
                  />
                ),
              ])}
            {data.job && (
              <>
                <ReferenceLine
                  x={Date.parse(data.job.started_at)}
                  label={uiText("Started")}
                  stroke="var(--muted-foreground)"
                />
                {data.job.finished_at && (
                  <ReferenceLine
                    x={Date.parse(data.job.finished_at)}
                    label={uiText("Finished")}
                    stroke="var(--muted-foreground)"
                  />
                )}
              </>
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
      {data.job?.summary && (
        <dl className="grid gap-3 rounded border border-border p-3 sm:grid-cols-4">
          <div>
            <dt className="text-xs text-muted-foreground">{uiText("telemetry.samples")}</dt>
            <dd>{data.job.summary.samples}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">{uiText("telemetry.missedSamples")}</dt>
            <dd>{data.job.summary.missed_samples}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">{uiText("telemetry.nozzlePeak")}</dt>
            <dd>{formatValue(data.job.summary.nozzle_peak_c)}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">{uiText("telemetry.bedPeak")}</dt>
            <dd>{formatValue(data.job.summary.bed_peak_c)}</dd>
          </div>
        </dl>
      )}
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
          {data.series.nozzle_target?.n.some((count) => count > 0) && (
            <span>{uiText("Hotend target")}</span>
          )}
          {data.series.bed_target?.n.some((count) => count > 0) && (
            <span>{uiText("Bed target")}</span>
          )}
        </figcaption>
        {chart(true)}
      </figure>
      {markers.length > 0 && (
        <ul className="flex flex-wrap gap-3 text-xs">
          {markers.map(({ job, started, finished }) => (
            <li key={job.id}>
              <Link href={`/printers/${job.printer_id}?tab=telemetry&job=${job.id}`}>
                {uiText("Run #{value1}", { value1: String(job.id) })}
                {started !== null && ` · ${uiText("Started")} ${formatTime.format(started)}`}
                {finished !== null && ` · ${uiText("Finished")} ${formatTime.format(finished)}`}
              </Link>
            </li>
          ))}
        </ul>
      )}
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
                  {uiText("telemetry.temperatureColumn", { sensor: uiText("Hotend target") })}
                </th>
                <th scope="col" className="p-2 text-start">
                  {uiText("telemetry.temperatureColumn", { sensor: uiText("Bed target") })}
                </th>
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
                  <td className="p-2">{formatValue(point.nozzleTarget)}</td>
                  <td className="p-2">{formatValue(point.bedTarget)}</td>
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

export function PrinterTelemetryHistory({
  printerId,
  jobs = [],
}: {
  printerId: number;
  jobs?: readonly PrintJobRead[];
}) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();
  const viewId = useId();
  const preset = PRESETS.find(([value]) => value === params.get("range")) ?? PRESETS[0];
  const step = TELEMETRY_STEPS.find((value) => value === params.get("step")) ?? "auto";
  const candidateJob = Number(params.get("job"));
  const jobId = Number.isSafeInteger(candidateJob) && candidateJob > 0 ? candidateJob : null;
  const activeJob = jobs.find(
    (job) =>
      job.started_at &&
      (job.state === "started" || job.state === "printing" || job.state === "paused"),
  );
  const selectableJob = jobId ?? activeJob?.id;
  const explicitStart = params.get("from");
  const explicitEnd = params.get("to");
  const custom = Boolean(
    explicitStart && explicitEnd && Date.parse(explicitStart) < Date.parse(explicitEnd),
  );
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const queryClient = useQueryClient();
  const reset = useRef(false);
  const shortRange = preset[1] <= 3_600_000;
  const queryKey = [
    "printer-telemetry-series",
    printerId,
    jobId,
    preset[0],
    step,
    explicitStart,
    explicitEnd,
    timezone,
  ] as const;
  const query = useQuery({
    queryKey,
    queryFn: async ({ signal }) => {
      const cached =
        queryClient.getQueryData<Awaited<ReturnType<typeof getTelemetrySeries>>>(queryKey);
      const old = cached && "t" in cached ? cached : undefined;
      const cursor =
        !reset.current && !custom && shortRange && old ? telemetryCursor(old) : undefined;
      reset.current = false;
      const now = Date.now();
      // Advance the left edge in full UTC minutes. Each supported step in a
      // short range divides one minute, so cached leading buckets remain exact.
      const start = shortRange ? Math.floor(now / 60_000) * 60_000 - preset[1] : now - preset[1];
      const range =
        jobId !== null && !custom
          ? { printerId, jobId }
          : {
              printerId,
              from: custom && explicitStart ? explicitStart : new Date(start).toISOString(),
              to: custom && explicitEnd ? explicitEnd : new Date(now).toISOString(),
            };
      const next = await getTelemetrySeries(range, SERIES, step, timezone, { signal, cursor });
      return old && cursor && "t" in next ? mergeTelemetryDelta(old, next) : next;
    },
    placeholderData: keepPreviousData,
    staleTime: 30_000,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: false,
  });
  const currentStep = query.data && "t" in query.data ? query.data.step : undefined;
  useTelemetryRefresh(
    printerId,
    !custom && !(query.data && "t" in query.data && query.data.job?.finished_at),
    currentStep ? STEP_MS[currentStep] : 5_000,
    () => void query.refetch({ cancelRefetch: false }),
    () => {
      reset.current = true;
    },
  );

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
  const options = TELEMETRY_STEPS.filter(
    (candidate) =>
      candidate === step ||
      (data &&
        "t" in data &&
        supportsTelemetryStep(candidate, Date.parse(data.from), Date.parse(data.to))),
  );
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
                if (selected === "job" && selectableJob !== undefined) {
                  next.set("job", String(selectableJob));
                } else {
                  next.set("range", selected);
                  next.delete("job");
                }
                next.delete("step");
                resetZoom(next);
              })
            }
          >
            {custom && <option value="custom">{uiText("Custom")}</option>}
            {selectableJob !== undefined && <option value="job">{uiText("This print")}</option>}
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
            {options.map((value) => (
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
            jobs={jobs}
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
