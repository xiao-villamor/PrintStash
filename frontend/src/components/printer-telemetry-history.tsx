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
import { Skeleton } from "@/components/ui/skeleton";
import { getTelemetrySeries, TELEMETRY_STEPS, type TelemetrySeries } from "@/lib/api/analytics";
import {
  mergeTelemetryDelta,
  STEP_MS,
  supportsTelemetryStep,
  telemetryCursor,
  niceTimeTicks,
  temperatureTicks,
  useTelemetryRefresh,
} from "@/features/printers/telemetry";
import { ChartFill, ChartTooltipCard, ChartTooltipRow, SeriesKey } from "@/components/ui/chart";
import { RangeSegments } from "@/components/ui/range-segments";
import {
  activeDot,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_MARGIN,
  CHART_STROKE_WIDTH,
  CHART_TICK,
  chartId,
  niceTicks,
} from "@/lib/chart-style";
import { userMessage } from "@/lib/errors";
import { formatDuration, parseApiInstant } from "@/lib/format";
import { Link } from "@/lib/link";
import {
  duration,
  stateSeconds,
  STATES,
  type PrinterState,
} from "@/features/printers/state-timeline";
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
const SERIES = ["nozzle", "bed", "chamber", "nozzle_target", "bed_target", "fan", "speed"] as const;
const SENSOR_STYLE = [
  {
    key: "nozzle",
    target: "nozzleTarget",
    labelKey: "Hotend",
    targetLabelKey: "Hotend target",
    stroke: "var(--chart-5)",
  },
  {
    key: "bed",
    target: "bedTarget",
    labelKey: "Bed",
    targetLabelKey: "Bed target",
    stroke: "var(--chart-1)",
  },
  {
    key: "chamber",
    target: null,
    labelKey: "Chamber",
    targetLabelKey: null,
    stroke: "var(--chart-3)",
  },
] as const;
const PERCENTAGE_STYLE = [
  { key: "fan", labelKey: "Fan", stroke: "var(--chart-4)" },
  { key: "speed", labelKey: "Print speed override", stroke: "var(--chart-2)" },
] as const;
// Prints and pauses shade the plot behind the readings they produced; idle
// time stays clear, so the eye goes to when the printer worked.
const STATE_SHADE = {
  printing: { fill: "var(--chart-1)", opacity: 0.14 },
  paused: { fill: "var(--chart-2)", opacity: 0.16 },
} as const;
const STATE_PRIORITY = ["printing", "paused", "idle", "offline"] as const;
// Gaps are a faint wash so a missing hour reads as absence, not as a value.
const GAP_OPACITY = { offline: 0.08, other: 0.04 } as const;
const TARGET_DASH = "4 4";
const CHART_HEIGHT = 220;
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

type Point = {
  at: number;
  /** The busiest state seen in the bucket, so a short print still names it. */
  state: PrinterState;
  end: number;
  coverage: TelemetrySeries["coverage"][number];
  nozzle: number | null | undefined;
  bed: number | null | undefined;
  chamber: number | null | undefined;
  nozzleBand: number[] | null;
  bedBand: number[] | null;
  chamberBand: number[] | null;
  fan: number | null | undefined;
  speed: number | null | undefined;
  nozzleTarget: number | null | undefined;
  bedTarget: number | null | undefined;
};

/** One bucket in the app's popover: each reading beside its colour and target. */
export function TelemetryTooltip({
  active,
  label,
  points,
  temperature,
  formatTime,
}: {
  active?: boolean;
  label?: string | number;
  points: readonly Point[];
  temperature: boolean;
  formatTime: Intl.DateTimeFormat;
}) {
  const point = active ? points.find((candidate) => candidate.at === Number(label)) : undefined;
  if (!point) return null;
  const rows = temperature
    ? SENSOR_STYLE.flatMap(({ key, target, labelKey, stroke }) => {
        const value = point[key];
        if (value == null) return [];
        const range = point[`${key}Band`];
        const spread = range && range[1] - range[0] >= 0.1 ? range : null;
        const goal = target ? point[target] : null;
        return [
          {
            key,
            stroke,
            name: uiText(labelKey),
            value: `${formatValue(value)} °C`,
            detail: [
              spread ? `${formatValue(spread[0])}–${formatValue(spread[1])}` : null,
              goal != null ? `${uiText("telemetry.target")} ${formatValue(goal)} °C` : null,
            ]
              .filter(Boolean)
              .join(" · "),
          },
        ];
      })
    : PERCENTAGE_STYLE.flatMap(({ key, labelKey, stroke }) => {
        const value = point[key];
        return value == null
          ? []
          : [
              {
                key,
                stroke,
                name: uiText(labelKey),
                value: `${formatValue(value)}%`,
                detail: "",
              },
            ];
      });
  return (
    <ChartTooltipCard title={formatTime.formatRange(point.at, point.end)}>
      <p className="-mt-1 mb-1.5 text-xs text-muted-foreground">
        {point.state ? knownUiText(point.state) : uiText("No data")} · {uiText("Coverage")}{" "}
        {point.coverage.received}/{point.coverage.expected}
      </p>
      {rows.length === 0 ? (
        <p className="text-muted-foreground">{uiText("No data")}</p>
      ) : (
        <div className="space-y-1">
          {rows.map((row) => (
            <div key={row.key}>
              <ChartTooltipRow color={row.stroke} label={row.name} value={row.value} />
              {row.detail && (
                <p className="ps-5 text-xs tabular-nums text-muted-foreground">{row.detail}</p>
              )}
            </div>
          ))}
        </div>
      )}
    </ChartTooltipCard>
  );
}

/** A legend entry that also reads the series' latest value, as metrics dashboards do. */
function LegendReading({
  stroke,
  label,
  value,
  dashed = false,
}: {
  stroke: string;
  label: string;
  value: string | null;
  dashed?: boolean;
}) {
  return (
    <span className="inline-flex items-center gap-1.5">
      <SeriesKey color={stroke} dashed={dashed} />
      <span className="text-muted-foreground">{label}</span>
      {value && <span className="font-medium tabular-nums text-foreground">{value}</span>}
    </span>
  );
}

function telemetryPoints(data: TelemetrySeries, from: number, to: number): Point[] {
  return data.t.map((time, index) => {
    const nozzle = data.series.nozzle;
    const bed = data.series.bed;
    const chamber = data.series.chamber;
    const at = Math.max(from, Date.parse(time));
    const end = data.t[index + 1] ? Date.parse(data.t[index + 1]) : to;
    const seen = new Set(
      data.state
        .filter(
          (interval) => Date.parse(interval.starts_at) < end && Date.parse(interval.ends_at) > at,
        )
        .map((interval) => interval.state),
    );
    return {
      at,
      end,
      state: STATE_PRIORITY.find((state) => seen.has(state)) ?? null,
      coverage: data.coverage[index],
      nozzle: nozzle?.avg[index],
      bed: bed?.avg[index],
      chamber: chamber?.avg[index],
      nozzleBand: band(nozzle?.min[index], nozzle?.max[index]),
      bedBand: band(bed?.min[index], bed?.max[index]),
      chamberBand: band(chamber?.min[index], chamber?.max[index]),
      fan: data.series.fan?.last[index],
      speed: data.series.speed?.last[index],
      nozzleTarget: data.series.nozzle_target?.last[index],
      bedTarget: data.series.bed_target?.last[index],
    };
  });
}

function percentageTraces(
  series: ReadonlyArray<(typeof PERCENTAGE_STYLE)[number]>,
  fanFillId: string,
) {
  return series.map(({ key, labelKey, stroke }) => {
    const props = {
      dataKey: key,
      name: uiText(labelKey),
      className: "chart-draw",
      stroke,
      strokeWidth: CHART_STROKE_WIDTH,
      dot: false,
      activeDot: activeDot(stroke),
      isAnimationActive: false,
      connectNulls: false,
    } as const;
    return key === "fan" ? (
      <Area key={key} type="linear" fill={`url(#${fanFillId})`} {...props} />
    ) : (
      <Line key={key} type="stepAfter" {...props} />
    );
  });
}

function shownWindow({ job, state }: TelemetrySeries, from: number, to: number) {
  const shownFrom = job ? Math.max(from, Date.parse(job.started_at)) : from;
  const shownTo = job?.finished_at ? Math.min(to, Date.parse(job.finished_at)) : to;
  const shownStates = state.flatMap((interval) => {
    const start = Math.max(shownFrom, Date.parse(interval.starts_at));
    const end = Math.min(shownTo, Date.parse(interval.ends_at));
    return end > start
      ? [
          {
            ...interval,
            starts_at: new Date(start).toISOString(),
            ends_at: new Date(end).toISOString(),
          },
        ]
      : [];
  });
  return { shownFrom, shownTo, shownStates };
}

type PrintSummaryRead = NonNullable<NonNullable<TelemetrySeries["job"]>["summary"]>;

function PrintSummary({ summary }: { summary: PrintSummaryRead }) {
  return (
    <dl className="grid gap-3 rounded-md border border-border p-3 sm:grid-cols-4">
      <div>
        <dt className="text-xs text-muted-foreground">{uiText("telemetry.samples")}</dt>
        <dd>{summary.samples}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{uiText("telemetry.missedSamples")}</dt>
        <dd>{summary.missed_samples}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{uiText("telemetry.nozzlePeak")}</dt>
        <dd>{formatValue(summary.nozzle_peak_c)}</dd>
      </div>
      <div>
        <dt className="text-xs text-muted-foreground">{uiText("telemetry.bedPeak")}</dt>
        <dd>{formatValue(summary.bed_peak_c)}</dd>
      </div>
    </dl>
  );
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
  const fanFillId = chartId("fan", syncId);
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
  const { shownFrom, shownTo, shownStates } = shownWindow(data, from, to);
  const visibleStates = shownStates.filter(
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
  // Axis ticks stay short: the time of day within a day and a half, the date beyond.
  const formatTick = new Intl.DateTimeFormat(
    currentLocale(),
    to - from <= 36 * 3_600_000
      ? { timeZone: data.tz, hour: "numeric", minute: "2-digit" }
      : { timeZone: data.tz, month: "short", day: "numeric" },
  );
  const points = telemetryPoints(data, from, to);
  const temperatureScale = temperatureTicks(
    points.flatMap((point) => [
      point.nozzleBand?.[1] ?? point.nozzle,
      point.bedBand?.[1] ?? point.bed,
      point.chamberBand?.[1] ?? point.chamber,
      point.nozzleTarget,
      point.bedTarget,
    ]),
  );
  const percentages = PERCENTAGE_STYLE.filter(({ key }) =>
    points.some((point) => point[key] != null),
  );
  const hasSpeed = percentages.some(({ key }) => key === "speed");
  const percentageScale = niceTicks(Math.max(100, ...points.map(({ speed }) => speed ?? 0)), {
    count: 3,
  });
  // A sensor this printer never reported stays out of the legend and chart.
  const sensors = SENSOR_STYLE.filter(({ key }) => points.some((point) => point[key] != null));
  const gapReasons = [...new Set(visibleGaps.map(({ reason }) => reason))];
  const timeTicks = niceTimeTicks(from, to, data.tz);
  const hasTarget = {
    nozzleTarget: Boolean(data.series.nozzle_target?.n.some((count) => count > 0)),
    bedTarget: Boolean(data.series.bed_target?.n.some((count) => count > 0)),
  };
  const stateTime = stateSeconds(shownStates, shownFrom, shownTo);
  const workIntervals = shownStates.flatMap((interval) =>
    interval.state === "printing" || interval.state === "paused"
      ? [{ ...interval, state: interval.state }]
      : [],
  );
  const statesShown = STATES.filter((state) => stateTime[state] > 0);
  /** The newest reading of a series in the range, for its legend entry. */
  function latest(
    key: "nozzle" | "bed" | "chamber" | "nozzleTarget" | "bedTarget" | "fan" | "speed",
  ) {
    return points.findLast((point) => point[key] != null)?.[key] ?? null;
  }
  function celsius(value: number | null) {
    return value == null ? null : `${formatValue(value)} °C`;
  }

  function chart(temperature: boolean) {
    return (
      <div className="min-w-0">
        <ResponsiveContainer width="100%" height={temperature ? CHART_HEIGHT : CHART_HEIGHT * 0.6}>
          <ComposedChart
            data={points}
            syncId={syncId}
            // Room for the top tick and the last time label at the right edge.
            margin={CHART_MARGIN}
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
            {!temperature && <ChartFill id={fanFillId} color={PERCENTAGE_STYLE[0].stroke} />}
            <CartesianGrid {...CHART_GRID} />
            <XAxis
              dataKey="at"
              type="number"
              domain={[from, to]}
              ticks={timeTicks}
              tickFormatter={(value: number) => formatTick.format(value)}
              interval={0}
              tickLine={false}
              axisLine={false}
              tickMargin={8}
              tick={CHART_TICK}
            />
            <YAxis
              domain={
                temperature
                  ? [0, temperatureScale.at(-1) ?? 50]
                  : [0, percentageScale.at(-1) ?? 100]
              }
              ticks={temperature ? temperatureScale : percentageScale}
              // The unit is in the chart's caption; ticks stay short.
              tickFormatter={(value: number) => (temperature ? `${value}°` : `${value}%`)}
              tickLine={false}
              axisLine={false}
              tickMargin={6}
              width={48}
              tick={CHART_TICK}
            />
            <Tooltip
              isAnimationActive={false}
              cursor={CHART_LINE_CURSOR}
              content={
                <TelemetryTooltip
                  points={points}
                  temperature={temperature}
                  formatTime={formatTime}
                />
              }
            />
            {workIntervals.map((interval) => (
              <ReferenceArea
                key={`${interval.state}-${interval.starts_at}`}
                x1={Math.max(from, Date.parse(interval.starts_at))}
                x2={Math.min(to, Date.parse(interval.ends_at))}
                fill={STATE_SHADE[interval.state].fill}
                fillOpacity={STATE_SHADE[interval.state].opacity}
                strokeOpacity={0}
              />
            ))}
            {visibleGaps.map((gap) => (
              <ReferenceArea
                key={gap.from}
                x1={Date.parse(gap.from)}
                x2={Date.parse(gap.to)}
                fill="var(--muted-foreground)"
                fillOpacity={gap.reason === "offline" ? GAP_OPACITY.offline : GAP_OPACITY.other}
                strokeOpacity={0}
              />
            ))}
            {temperature
              ? // Reversed so the hotend draws on top where readings coincide.
                [...sensors]
                  .reverse()
                  .flatMap(({ key, labelKey, stroke }) => [
                    <Area
                      className="chart-draw"
                      key={`${key}-band`}
                      type="linear"
                      dataKey={`${key}Band`}
                      name={uiText(labelKey)}
                      fill={stroke}
                      fillOpacity={0.1}
                      stroke="none"
                      isAnimationActive={false}
                      connectNulls={false}
                    />,
                    <Line
                      className="chart-draw"
                      key={key}
                      type="linear"
                      dataKey={key}
                      name={uiText(labelKey)}
                      stroke={stroke}
                      strokeWidth={CHART_STROKE_WIDTH}
                      dot={false}
                      activeDot={activeDot(stroke)}
                      isAnimationActive={false}
                      connectNulls={false}
                    />,
                  ])
              : percentageTraces(percentages, fanFillId)}
            {temperature && (
              <>
                <Line
                  className="chart-draw"
                  type="stepAfter"
                  dataKey="nozzleTarget"
                  name={uiText("Hotend target")}
                  stroke={SENSOR_STYLE[0].stroke}
                  strokeOpacity={0.7}
                  strokeWidth={1}
                  strokeDasharray={TARGET_DASH}
                  dot={false}
                  activeDot={false}
                  isAnimationActive={false}
                  connectNulls={false}
                />
                <Line
                  className="chart-draw"
                  type="stepAfter"
                  dataKey="bedTarget"
                  name={uiText("Bed target")}
                  stroke={SENSOR_STYLE[1].stroke}
                  strokeOpacity={0.7}
                  strokeWidth={1}
                  strokeDasharray={TARGET_DASH}
                  dot={false}
                  activeDot={false}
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
      {data.job?.summary && <PrintSummary summary={data.job.summary} />}
      <figure aria-label={uiText("Printer state")}>
        <figcaption className="flex flex-wrap items-baseline gap-x-5 gap-y-1 text-sm">
          {data.job && <span className="font-medium">{uiText("This print")}</span>}
          {statesShown.map((state) => (
            <span key={state} className="inline-flex items-baseline gap-1.5">
              <span className="text-muted-foreground capitalize">{knownUiText(state)}</span>
              <span className="font-medium tabular-nums">
                {data.job ? formatDuration(stateTime[state]) : duration(stateTime[state])}
              </span>
            </span>
          ))}
        </figcaption>
        <ul className="sr-only">
          {visibleStates.map((interval) => (
            <li key={interval.starts_at}>
              {`${knownUiText(interval.state ?? "No data")} · ${formatTime.formatRange(
                Date.parse(interval.starts_at),
                Date.parse(interval.ends_at),
              )}`}
            </li>
          ))}
        </ul>
      </figure>
      <figure aria-label={uiText("Temperatures")}>
        <figcaption className="mb-3 flex flex-wrap gap-x-5 gap-y-1.5 text-xs text-muted-foreground">
          {sensors.flatMap(({ key, target, labelKey, targetLabelKey, stroke }) => [
            <LegendReading
              key={key}
              stroke={stroke}
              label={uiText(labelKey)}
              value={celsius(latest(key))}
            />,
            target && targetLabelKey && hasTarget[target] ? (
              <LegendReading
                key={target}
                stroke={stroke}
                dashed
                label={uiText(targetLabelKey)}
                value={celsius(latest(target))}
              />
            ) : null,
          ])}
          {(["printing", "paused"] as const)
            .filter((state) => stateTime[state] > 0)
            .map((state) => (
              <span key={state} className="inline-flex items-center gap-1.5">
                <span
                  aria-hidden
                  className="h-2.5 w-4 rounded-sm"
                  style={{
                    backgroundColor: STATE_SHADE[state].fill,
                    opacity: STATE_SHADE[state].opacity * 2.5,
                  }}
                />
                {knownUiText(state)}
              </span>
            ))}
          {gapReasons.length > 0 && (
            <span className="inline-flex items-center gap-1.5">
              <span aria-hidden className="h-2 w-4 rounded-sm bg-muted-foreground/20" />
              {gapReasons.map((reason) => uiText(GAP_LABEL[reason])).join(" · ")}
            </span>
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
      <figure
        aria-label={
          percentages.map(({ labelKey }) => uiText(labelKey)).join(" · ") || uiText("Fan")
        }
      >
        <figcaption className="mb-3 flex flex-wrap gap-4 text-xs">
          {percentages.length
            ? percentages.map(({ key, labelKey, stroke }) => (
                <LegendReading
                  key={key}
                  stroke={stroke}
                  label={uiText(labelKey)}
                  value={`${formatValue(latest(key))}%`}
                />
              ))
            : uiText("Fan")}
        </figcaption>
        {percentages.length ? (
          chart(false)
        ) : (
          <p className="rounded-md border border-dashed border-border px-3 py-6 text-center text-sm text-muted-foreground">
            {uiText("telemetry.noFanData")}
          </p>
        )}
      </figure>
      <div className="space-y-2">
        <Button
          variant="outline"
          size="sm"
          aria-expanded={tableOpen}
          aria-controls={tableId}
          onClick={() => setTableOpen((open) => !open)}
        >
          {uiText("View data table")}
        </Button>
        <div
          id={tableId}
          hidden={!tableOpen}
          className="max-h-80 overflow-auto rounded-md border border-border"
        >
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
                {hasSpeed && (
                  <th scope="col" className="p-2 text-start">
                    {uiText("Print speed override")} (%)
                  </th>
                )}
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
                  {hasSpeed && <td className="p-2">{formatValue(point.speed)}</td>}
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
    <section aria-label={uiText("Telemetry")} className="printer-desk-section">
      <div className="printer-desk-heading">
        <h2>{uiText("Temperature history")}</h2>
        <div className="flex flex-wrap items-center gap-4">
          {custom && (
            <Button variant="outline" size="xs" onClick={() => updateParams(resetZoom)}>
              {uiText("Reset zoom")}
            </Button>
          )}
          <RangeSegments
            label={uiText("Range")}
            // A zoom is none of the windows; Reset zoom returns to the preset.
            value={custom ? undefined : jobId !== null ? "job" : preset[0]}
            options={[
              ...(selectableJob !== undefined
                ? [{ value: "job", label: uiText("This print") }]
                : []),
              ...PRESETS.map(([value]) => ({ value, label: value })),
            ]}
            onChange={(selected) =>
              updateParams((next) => {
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
          />
          <label
            htmlFor={`${viewId}-step`}
            className="inline-flex items-center gap-2 text-xs font-medium text-muted-foreground"
          >
            {uiText("Step")}
            <select
              id={`${viewId}-step`}
              className="dropdown-field h-8 px-2.5 text-sm text-foreground"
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
        </div>
      </div>
      {query.isError && (
        <ErrorState
          message={userMessage(query.error)}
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
