import { useId } from "react";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Line,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import {
  dayLabel,
  drawn,
  type BucketStep,
  type BucketStyle,
  type DrawnPoint,
  type TrendPoint,
} from "@/components/statistics/chart-format";
import { ChartFill, ChartLegend, ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import {
  activeDot,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_MARGIN,
  CHART_STROKE_WIDTH,
  CHART_TICK,
  chartId,
  valueAxis,
} from "@/lib/chart-style";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

const SERIES = "var(--chart-1)";

function plain(value: number) {
  return formatNumber(value, { maximumFractionDigits: 2 });
}

function TrendTooltip({
  active,
  payload,
  label,
  comparing,
  seriesLabel,
  formatValue,
  formatBucket,
}: {
  active?: boolean;
  payload?: { payload: DrawnPoint }[];
  label?: string;
  comparing: boolean;
  seriesLabel: string;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point || !label) return null;
  const shown = (value: number | null | undefined) =>
    value === null || value === undefined ? "—" : formatValue(value);
  return (
    <ChartTooltipCard
      title={
        point.partial
          ? uiText("stats.soFar", { bucket: formatBucket(label, "long") })
          : formatBucket(label, "long")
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

/** One measure over time, optionally against the same days of the previous window. */
// The shortest a filling chart gets: two ticks and the date axis still read.
const FILL_MIN = 112;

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
}) {
  const fillId = chartId("trend", useId());
  const data = drawn(points, step, now);
  const axis = valueAxis(
    points.flatMap((point) => [point.current, point.previous]),
    formatValue,
    { domain, integers: !allowDecimals, count: ticks },
  );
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
      <ResponsiveContainer
        width="100%"
        height={height === "fill" ? "100%" : height}
        minHeight={height === "fill" ? FILL_MIN : undefined}
      >
        <ComposedChart data={data} margin={CHART_MARGIN}>
          <ChartFill id={fillId} color={SERIES} />
          <CartesianGrid {...CHART_GRID} />
          <XAxis
            dataKey="day"
            tickFormatter={(day: string) => formatBucket(day, "short")}
            tickLine={false}
            axisLine={false}
            minTickGap={40}
            tick={CHART_TICK}
          />
          <YAxis {...axis} tickLine={false} axisLine={false} tick={CHART_TICK} />
          <Tooltip
            isAnimationActive={false}
            cursor={CHART_LINE_CURSOR}
            content={
              <TrendTooltip
                comparing={comparing}
                seriesLabel={seriesLabel}
                formatValue={formatValue}
                formatBucket={formatBucket}
              />
            }
          />
          {comparing && (
            <Line
              dataKey="previous"
              type="monotone"
              stroke="var(--muted-foreground)"
              strokeOpacity={0.55}
              strokeWidth={CHART_STROKE_WIDTH}
              strokeDasharray="4 4"
              dot={false}
              activeDot={false}
              isAnimationActive={false}
            />
          )}
          <Area
            dataKey="settled"
            type="monotone"
            stroke={SERIES}
            strokeWidth={CHART_STROKE_WIDTH}
            fill={`url(#${fillId})`}
            dot={false}
            activeDot={activeDot(SERIES)}
            isAnimationActive={false}
          />
          <Line
            dataKey="running"
            type="monotone"
            stroke={SERIES}
            strokeWidth={CHART_STROKE_WIDTH}
            strokeDasharray="2 3"
            dot={false}
            activeDot={activeDot(SERIES)}
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </figure>
  );
}
