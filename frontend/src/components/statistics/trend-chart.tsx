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

import { dayLabel, type BucketStyle } from "@/components/statistics/chart-format";
import { ChartFill, ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import {
  activeDot,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_STROKE_WIDTH,
  CHART_TICK,
  chartId,
} from "@/lib/chart-style";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";

export interface TrendPoint {
  day: string;
  /** Null where the bucket has nothing to measure, such as a rate without prints. */
  current: number | null;
  /** The same position in the previous window; absent without one. */
  previous?: number | null;
}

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
  payload?: { payload: TrendPoint }[];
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
    <ChartTooltipCard title={formatBucket(label, "long")}>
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
}: {
  points: TrendPoint[];
  label: string;
  comparing: boolean;
  /** What the solid line is, named in the tooltip. */
  seriesLabel?: string;
  formatValue?: (value: number) => string;
  formatBucket?: (bucket: string, style: BucketStyle) => string;
  domain?: [number, number];
  height?: number;
  /** Fractional ticks, for measures such as kilograms that rarely reach a whole unit. */
  allowDecimals?: boolean;
}) {
  const fillId = chartId("trend", useId());
  return (
    <figure aria-label={label} className="m-0">
      <ResponsiveContainer width="100%" height={height}>
        <ComposedChart data={points} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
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
          <YAxis
            allowDecimals={allowDecimals}
            width={52}
            tickLine={false}
            axisLine={false}
            tick={CHART_TICK}
            tickFormatter={(value: number) => formatValue(value)}
            domain={domain}
          />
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
            dataKey="current"
            type="monotone"
            stroke={SERIES}
            strokeWidth={CHART_STROKE_WIDTH}
            fill={`url(#${fillId})`}
            dot={false}
            activeDot={activeDot(SERIES)}
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </figure>
  );
}
