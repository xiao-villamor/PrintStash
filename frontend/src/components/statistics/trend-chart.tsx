import { useId } from "react";

import {
  dayLabel,
  drawn,
  type BucketStep,
  type BucketStyle,
  type DrawnPoint,
  type TrendPoint,
} from "@/components/statistics/chart-format";
import { MarkLabel, Plot, type Drawing } from "@/components/statistics/plot";
import {
  bucketTicks,
  dayNumber,
  linePaths,
  type PlotTarget,
} from "@/components/statistics/plot-frame";
import { ChartFill, ChartLegend, ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import { activeDot, CHART_STROKE_WIDTH, chartId, valueAxis } from "@/lib/chart-style";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

const SERIES = "var(--chart-1)";

function plain(value: number) {
  return formatNumber(value, { maximumFractionDigits: 2 });
}

function TrendTooltip({
  point,
  comparing,
  seriesLabel,
  formatValue,
  formatBucket,
}: {
  point: DrawnPoint;
  comparing: boolean;
  seriesLabel: string;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
}) {
  const shown = (value: number | null | undefined) =>
    value === null || value === undefined ? "—" : formatValue(value);
  return (
    <ChartTooltipCard
      title={
        point.partial
          ? uiText("stats.soFar", { bucket: formatBucket(point.day, "long") })
          : formatBucket(point.day, "long")
      }
    >
      <ChartTooltipRow color={SERIES} label={seriesLabel} value={shown(point.current)} />
      {comparing && point.previous !== undefined && (
        <ChartTooltipRow
          color="var(--muted-foreground)"
          dashed
          muted
          label={uiText("stats.previousPeriod")}
          value={shown(point.previous)}
        />
      )}
    </ChartTooltipCard>
  );
}

function landmark(points: readonly DrawnPoint[], lowest: boolean) {
  const settled = points.filter((point) => point.settled !== null);
  const readings = settled.map((point) => point.settled ?? 0);
  const goal = lowest ? Math.min(...readings) : Math.max(...readings);
  if (readings.every((value) => value === goal)) return null;
  return settled.findLast((point) => point.settled === goal) ?? null;
}

function Dot({
  drawing,
  at,
  value,
  size = 4,
}: {
  drawing: Drawing;
  at: number;
  value: number;
  size?: number;
}) {
  const x = drawing.x(at);
  if (x < drawing.frame.gutter - 2 || x > drawing.right + 2) return null;
  return <circle {...activeDot(SERIES)} cx={x} cy={drawing.y(value)} r={size} />;
}

function TrendMarks({
  id,
  drawing,
  comparing,
}: {
  id: string;
  drawing: Drawing;
  comparing: boolean;
}) {
  const path = (name: "settled" | "running" | "previous") =>
    linePaths(
      drawing.frame.points.map((point) => {
        const value = point.values[name];
        return { x: drawing.x(point.at), y: value == null ? null : drawing.y(value) };
      }),
      drawing.base,
    );
  const settled = path("settled");
  const stroke = { fill: "none", strokeWidth: CHART_STROKE_WIDTH } as const;
  return (
    <>
      <ChartFill id={id} color={SERIES} />
      {comparing && (
        <path
          d={path("previous").line}
          {...stroke}
          stroke="var(--muted-foreground)"
          strokeOpacity={0.55}
          strokeDasharray="4 4"
        />
      )}
      <path d={settled.area} fill={`url(#${id})`} />
      <path d={settled.line} {...stroke} stroke={SERIES} strokeLinecap="round" />
      <path d={path("running").line} {...stroke} stroke={SERIES} strokeDasharray="2 3" />
    </>
  );
}

function TrendReadings({
  drawing,
  latest,
  named,
  now,
  under,
  formatValue,
}: {
  drawing: Drawing;
  latest: DrawnPoint | null;
  named: DrawnPoint | null;
  now: DrawnPoint | undefined;
  under: boolean;
  formatValue: (value: number) => string;
}) {
  const valueOf = (day: string) =>
    drawing.frame.points.find((point) => point.at === dayNumber(day))?.values.settled ?? null;
  const peak = named && valueOf(named.day);
  const last = latest && valueOf(latest.day);
  return (
    <>
      {last != null && latest && (
        <Dot drawing={drawing} at={dayNumber(latest.day)} value={last} size={3.5} />
      )}
      {peak != null && named && (
        <>
          <Dot drawing={drawing} at={dayNumber(named.day)} value={peak} size={3.5} />
          <MarkLabel
            drawing={drawing}
            at={dayNumber(named.day)}
            y={
              under && drawing.y(peak) < drawing.base - 24
                ? drawing.y(peak) + 20
                : drawing.y(peak) - 10
            }
          >
            {formatValue(named.settled ?? 0)}
          </MarkLabel>
        </>
      )}
      {now && now.current !== null && (
        <Dot drawing={drawing} at={dayNumber(now.day)} value={now.current} size={5} />
      )}
    </>
  );
}

// The shortest a filling chart gets: two ticks and the date axis still read.
const FILL_MIN = 112;

/** One measure over time, optionally against the same days of the previous window. */
export function TrendChart({
  points,
  label,
  comparing,
  seriesLabel = uiText("stats.thisPeriod"),
  formatValue = plain,
  formatBucket = dayLabel,
  domain,
  height = 220,
  allowDecimals = false,
  step = "day",
  now = new Date(),
  legend = true,
  ticks = 4,
  minHeight = FILL_MIN,
}: {
  points: TrendPoint[];
  label: string;
  comparing: boolean;
  /** What the solid line is, named in the tooltip. */
  seriesLabel?: string;
  formatValue?: (value: number) => string;
  formatBucket?: (bucket: string, style: BucketStyle) => string;
  domain?: [number, number];
  /** Pixels, or "fill" to take the height its flex column leaves, at least a short chart's. */
  height?: number | "fill";
  /** Fractional ticks, for measures such as kilograms that rarely reach a whole unit. */
  allowDecimals?: boolean;
  /** How long each bucket is, to tell whether the last one is still running. */
  step?: BucketStep;
  now?: Date;
  /** Name the series above the plot; a small preview leaves the key out. */
  legend?: boolean;
  /** About how many value ticks to draw; a short chart under a figure wants two. */
  ticks?: number;
  minHeight?: number;
}) {
  const fillId = chartId("trend", useId());
  const data = drawn(points, step, now);
  const axis = valueAxis(
    points.flatMap((point) => [point.current, point.previous]),
    formatValue,
    { domain, integers: !allowDecimals, count: ticks },
  );
  const byDay = new Map(data.map((point) => [dayNumber(point.day), point]));
  const latest = data.findLast((point) => point.settled !== null) ?? null;
  const named = landmark(data, domain !== undefined);
  const days = data.map((point) => dayNumber(point.day));
  const first = days[0] ?? 0;
  const final = days.at(-1) ?? first;
  const pad = final === first ? 0.5 : 0;
  const target = (room: number): PlotTarget => ({
    points: data.map((point) => ({
      at: dayNumber(point.day),
      values: {
        settled: point.settled,
        running: point.running,
        previous: point.previous ?? null,
      },
    })),
    start: first - pad,
    end: final + pad,
    top: axis.domain[1],
    valueTicks: axis.ticks.map((tick) => ({ at: tick, label: axis.tickFormatter(tick) })),
    bucketTicks: bucketTicks(
      data.map((point) => point.day),
      step,
      room - axis.width,
      (day) => formatBucket(day, "short"),
    ),
    gutter: axis.width,
    span: 1,
    level: null,
    columns: false,
  });
  return (
    <figure
      aria-label={label}
      className={cn("m-0 flex flex-col gap-2", height === "fill" && "min-h-0 flex-1")}
    >
      {comparing && legend && (
        <ChartLegend
          entries={[
            { color: SERIES, label: seriesLabel },
            {
              color: "var(--muted-foreground)",
              dashed: true,
              muted: true,
              label: uiText("stats.previousPeriod"),
            },
          ]}
        />
      )}
      <Plot
        label={label}
        height={height}
        minHeight={minHeight}
        target={target}
        tooltip={(at) => {
          const point = byDay.get(at);
          return point ? (
            <TrendTooltip
              point={point}
              comparing={comparing}
              seriesLabel={seriesLabel}
              formatValue={formatValue}
              formatBucket={formatBucket}
            />
          ) : null;
        }}
        above={(drawing) => (
          <TrendReadings
            drawing={drawing}
            latest={latest}
            named={named}
            now={drawing.hovered === null ? undefined : byDay.get(drawing.hovered)}
            under={domain !== undefined}
            formatValue={formatValue}
          />
        )}
      >
        {(drawing) => <TrendMarks id={fillId} drawing={drawing} comparing={comparing} />}
      </Plot>
    </figure>
  );
}
