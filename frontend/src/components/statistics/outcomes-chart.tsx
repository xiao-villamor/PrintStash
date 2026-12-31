import { useId } from "react";

import type { BucketStep, BucketStyle } from "@/components/statistics/chart-format";
import { MarkLabel, Plot, type Drawing } from "@/components/statistics/plot";
import {
  BUCKET_DAYS,
  bucketTicks,
  columnPath,
  columnWindow,
  dayNumber,
  type PlotTarget,
} from "@/components/statistics/plot-frame";
import { ChartColumnFill, ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import {
  CHART_COLUMN_RADIUS,
  chartId,
  OUTCOME_STYLE,
  valueAxis,
  type Outcome,
} from "@/lib/chart-style";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";

/** Outcomes from the baseline up, in the order every Statistics screen lists them. */
export const OUTCOMES = [
  { key: "completed", labelKey: "Completed", ...OUTCOME_STYLE.completed },
  { key: "failed", labelKey: "Failed", ...OUTCOME_STYLE.failed },
  { key: "cancelled", labelKey: "Cancelled", ...OUTCOME_STYLE.cancelled },
] as const satisfies readonly { key: Outcome; labelKey: string; fill: string; swatch: string }[];

export interface OutcomeBucket {
  bucket: string;
  completed: number;
  failed: number;
  cancelled: number;
}

const STACK_GAP_PX = 2;

function total(row: OutcomeBucket) {
  return row.completed + row.failed + row.cancelled;
}

function stacks(drawing: Drawing, keep: (at: number) => boolean) {
  const paths = { completed: "", failed: "", cancelled: "" };
  for (const point of drawing.frame.points) {
    if (!keep(point.at)) continue;
    const present = OUTCOMES.filter(({ key }) => (point.values[key] ?? 0) > 0);
    let below = 0;
    present.forEach(({ key }, index) => {
      const cap = index === present.length - 1;
      const bottom = drawing.y(below);
      below += point.values[key] ?? 0;
      const top = drawing.y(below) + (cap ? 0 : STACK_GAP_PX);
      paths[key] += columnPath(
        drawing.x(point.at),
        drawing.column,
        Math.min(bottom - 1, top),
        bottom,
        cap ? CHART_COLUMN_RADIUS[0] : 0,
      );
    });
  }
  return paths;
}

export type OutcomeWords = Pick<Record<Outcome, string>, "completed" | "failed">;

function OutcomeTooltip({
  row,
  title,
  words,
}: {
  row: OutcomeBucket;
  title: string;
  words: OutcomeWords | null;
}) {
  const decided = row.completed + row.failed;
  return (
    <ChartTooltipCard title={title}>
      {OUTCOMES.filter(({ key }) => !words || key !== "cancelled").map(
        ({ key, labelKey, fill }) => (
          <ChartTooltipRow
            key={key}
            bar
            color={fill}
            label={words && key !== "cancelled" ? words[key] : uiText(labelKey)}
            value={formatNumber(row[key])}
          />
        ),
      )}
      {!words && decided > 0 && (
        <div className="mt-1.5 flex justify-between gap-2 border-t pt-1.5 text-muted-foreground">
          <span>{uiText("stats.seriesSuccess")}</span>
          <span className="tabular-nums">
            {formatNumber(row.completed / decided, {
              style: "percent",
              maximumFractionDigits: 1,
            })}
          </span>
        </div>
      )}
    </ChartTooltipCard>
  );
}

/** How prints ended, bucket by bucket, stacked from completed up. The busiest bucket is named. */
export function OutcomesChart({
  rows,
  step,
  label,
  height,
  formatBucket,
  words = null,
}: {
  rows: OutcomeBucket[];
  step: BucketStep;
  label: string;
  height: number;
  formatBucket: (bucket: string, style: BucketStyle) => string;
  words?: OutcomeWords | null;
}) {
  const id = chartId("outcomes", useId());
  const buckets = rows.map((row) => row.bucket);
  const byDay = new Map(rows.map((row) => [dayNumber(row.bucket), row]));
  const axis = valueAxis(rows.map(total), (count) => formatNumber(count), { integers: true });
  const busiest = rows.reduce<OutcomeBucket | null>(
    (best, row) => (total(row) > (best ? total(best) : 0) ? row : best),
    null,
  );
  const target = (room: number): PlotTarget => ({
    points: rows.map((row) => ({
      at: dayNumber(row.bucket),
      values: { completed: row.completed, failed: row.failed, cancelled: row.cancelled },
    })),
    ...columnWindow(buckets, step),
    top: axis.domain[1],
    valueTicks: axis.ticks.map((tick) => ({ at: tick, label: axis.tickFormatter(tick) })),
    bucketTicks: bucketTicks(buckets, step, room - axis.width, (day) => formatBucket(day, "short")),
    gutter: axis.width,
    span: BUCKET_DAYS[step],
    level: null,
    columns: true,
  });
  return (
    <Plot
      label={label}
      height={height}
      minHeight={0}
      target={target}
      tooltip={(at) => {
        const row = byDay.get(at);
        return row ? (
          <OutcomeTooltip row={row} title={formatBucket(row.bucket, "long")} words={words} />
        ) : null;
      }}
      above={(drawing) => {
        if (!busiest) return null;
        const at = dayNumber(busiest.bucket);
        const point = drawing.frame.points.find((candidate) => candidate.at === at);
        if (!point) return null;
        const height = OUTCOMES.reduce((sum, { key }) => sum + (point.values[key] ?? 0), 0);
        return (
          <MarkLabel drawing={drawing} at={at} y={drawing.y(height) - 8}>
            {formatNumber(total(busiest))}
          </MarkLabel>
        );
      }}
    >
      {(drawing) => {
        const rest = stacks(drawing, (at) => at !== drawing.hovered);
        const picked = stacks(drawing, (at) => at === drawing.hovered);
        return (
          <>
            {OUTCOMES.map(({ key, fill }) => (
              <ChartColumnFill
                key={key}
                id={`${id}-${key}`}
                color={fill}
                top={drawing.crown}
                base={drawing.base}
              />
            ))}
            <g
              className="transition-opacity duration-press ease-out motion-reduce:transition-none"
              opacity={drawing.hovered === null ? 1 : 0.5}
            >
              {OUTCOMES.map(({ key }) => (
                <path key={key} d={rest[key]} fill={`url(#${id}-${key})`} />
              ))}
            </g>
            {OUTCOMES.map(({ key }) => (
              <path key={key} d={picked[key]} fill={`url(#${id}-${key})`} />
            ))}
          </>
        );
      }}
    </Plot>
  );
}
