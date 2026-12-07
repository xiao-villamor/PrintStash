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

import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";

export interface TrendPoint {
  day: string;
  current: number;
  /** The same position in the previous window; absent without one. */
  previous?: number;
}

const TICK = { className: "font-mono", fontSize: 11, fill: "var(--muted-foreground)" };

function dayLabel(day: string, style: "short" | "long") {
  return new Intl.DateTimeFormat(currentLocale(), {
    month: "short",
    day: "numeric",
    ...(style === "long" && { weekday: "short" }),
  }).format(new Date(`${day}T00:00:00`));
}

function TrendTooltip({
  active,
  payload,
  label,
  comparing,
}: {
  active?: boolean;
  payload?: { payload: TrendPoint }[];
  label?: string;
  comparing: boolean;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point || !label) return null;
  return (
    <div className="min-w-48 rounded-lg border bg-popover px-3 py-2 text-sm text-popover-foreground shadow-md">
      <div className="mb-1.5 font-semibold">{dayLabel(label, "long")}</div>
      <div className="flex items-center gap-2">
        <span aria-hidden className="h-0.5 w-3 bg-chart-blue" />
        <span className="flex-1">{uiText("stats.thisPeriod")}</span>
        <span className="font-mono font-semibold tabular-nums">{formatNumber(point.current)}</span>
      </div>
      {comparing && point.previous !== undefined && (
        <div className="flex items-center gap-2 text-muted-foreground">
          <span aria-hidden className="w-3 border-t-2 border-dashed border-muted-foreground" />
          <span className="flex-1">{uiText("stats.previousPeriod")}</span>
          <span className="font-mono tabular-nums">{formatNumber(point.previous)}</span>
        </div>
      )}
    </div>
  );
}

/** One daily measure against the same days of the previous window. */
export function TrendChart({
  points,
  label,
  comparing,
}: {
  points: TrendPoint[];
  label: string;
  comparing: boolean;
}) {
  // SVG url() references cannot carry the punctuation React puts in ids.
  const fillId = `trend-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;
  return (
    <figure aria-label={label} className="m-0">
      <ResponsiveContainer width="100%" height={220}>
        <ComposedChart data={points} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <defs>
            <linearGradient id={fillId} x1="0" x2="0" y1="0" y2="1">
              <stop offset="0%" stopColor="var(--chart-1)" stopOpacity={0.16} />
              <stop offset="100%" stopColor="var(--chart-1)" stopOpacity={0} />
            </linearGradient>
          </defs>
          <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
          <XAxis
            dataKey="day"
            tickFormatter={(day: string) => dayLabel(day, "short")}
            tickLine={false}
            axisLine={false}
            minTickGap={40}
            tick={TICK}
          />
          <YAxis allowDecimals={false} width={32} tickLine={false} axisLine={false} tick={TICK} />
          <Tooltip
            isAnimationActive={false}
            cursor={{ stroke: "var(--muted-foreground)", strokeWidth: 1 }}
            content={<TrendTooltip comparing={comparing} />}
          />
          {comparing && (
            <Line
              dataKey="previous"
              type="monotone"
              stroke="var(--muted-foreground)"
              strokeOpacity={0.55}
              strokeWidth={1.5}
              strokeDasharray="4 4"
              dot={false}
              activeDot={false}
              isAnimationActive={false}
            />
          )}
          <Area
            dataKey="current"
            type="monotone"
            stroke="var(--chart-1)"
            strokeWidth={2}
            fill={`url(#${fillId})`}
            dot={false}
            activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--card)", fill: "var(--chart-1)" }}
            isAnimationActive={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </figure>
  );
}
