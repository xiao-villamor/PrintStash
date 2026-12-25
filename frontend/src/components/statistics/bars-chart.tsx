import { useId } from "react";

import {
  bucketHoldsNow,
  type BucketStep,
  type BucketStyle,
  type TrendPoint,
} from "@/components/statistics/chart-format";
import { MarkLabel, Plot, type Drawing } from "@/components/statistics/plot";
import {
  BUCKET_DAYS,
  bucketTicks,
  columnPath,
  columnWindow,
  dayNumber,
  type PlotTarget,
} from "@/components/statistics/plot-frame";
import {
  ChartColumnFill,
  ChartHatch,
  ChartLegend,
  ChartTooltipCard,
  ChartTooltipRow,
} from "@/components/ui/chart";
import { CHART_COLUMN_RADIUS, chartId, valueAxis } from "@/lib/chart-style";
import { uiText } from "@/lib/locale";
import { cn } from "@/lib/utils";

const SERIES = "var(--chart-1)";

function Columns({ id, drawing, open }: { id: string; drawing: Drawing; open: number | null }) {
  const columns = (keep: (at: number) => boolean) =>
    drawing.frame.points
      .filter((point) => keep(point.at))
      .map((point) =>
        columnPath(
          drawing.x(point.at),
          drawing.column,
          drawing.y(point.values.current ?? 0),
          drawing.base,
          CHART_COLUMN_RADIUS[0],
        ),
      )
      .join("");
  return (
    <>
      <ChartColumnFill id={`${id}-fill`} color={SERIES} top={drawing.crown} base={drawing.base} />
      <ChartHatch id={`${id}-hatch`} color={SERIES} />
      <path
        d={columns((at) => at !== open && at !== drawing.hovered)}
        fill={`url(#${id}-fill)`}
        className="transition-opacity duration-press ease-out motion-reduce:transition-none"
        opacity={drawing.hovered === null ? 1 : 0.5}
      />
      <path d={columns((at) => at === open)} fill={`url(#${id}-hatch)`} />
      {drawing.hovered !== null && drawing.hovered !== open && (
        <path d={columns((at) => at === drawing.hovered)} fill={`url(#${id}-fill)`} />
      )}
    </>
  );
}

/**
 * Columns per bucket. The peak and the latest bucket carry their reading on
 * the cap, a dashed rule marks the average of the finished buckets, and a
 * bucket still running is striped, as a total so far.
 */
export function BarsChart({
  data,
  label,
  height,
  minHeight = 0,
  step,
  formatValue,
  formatBucket,
  legend = true,
}: {
  data: TrendPoint[];
  label: string;
  height: number | "fill";
  minHeight?: number;
  step: BucketStep;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
  legend?: boolean;
}) {
  const id = chartId("bars", useId());
  const last = data.at(-1)?.day ?? null;
  const running = last && bucketHoldsNow(last, step, new Date()) ? last : null;
  const settled = data.flatMap((point) =>
    point.day !== running && point.current !== null ? [point.current] : [],
  );
  const average =
    settled.length >= 3 ? settled.reduce((sum, value) => sum + value, 0) / settled.length : null;
  const peak = data.reduce<TrendPoint | null>(
    (best, point) =>
      point.current !== null && (best?.current ?? -Infinity) < point.current ? point : best,
    null,
  );
  const labelled = data.filter((point) => point.day === peak?.day || point.day === last);
  const byDay = new Map(data.map((point) => [dayNumber(point.day), point]));
  const axis = valueAxis(
    data.map((point) => point.current),
    formatValue,
  );
  const buckets = data.map((point) => point.day);
  const target = (room: number): PlotTarget => ({
    points: data.map((point) => ({
      at: dayNumber(point.day),
      values: { current: point.current },
    })),
    ...columnWindow(buckets, step),
    top: axis.domain[1],
    valueTicks: axis.ticks.map((tick) => ({ at: tick, label: axis.tickFormatter(tick) })),
    bucketTicks: bucketTicks(buckets, step, room - axis.width, (day) => formatBucket(day, "short")),
    gutter: axis.width,
    span: BUCKET_DAYS[step],
    level: average,
    columns: true,
  });
  return (
    <figure
      aria-label={label}
      className={cn("m-0 flex flex-col gap-2", height === "fill" && "min-h-0 flex-1")}
    >
      {legend && (average !== null || running) && (
        <ChartLegend
          entries={[
            ...(average === null
              ? []
              : [
                  {
                    color: "var(--muted-foreground)",
                    dashed: true,
                    muted: true,
                    label: uiText("stats.average", { value: formatValue(average) }),
                  },
                ]),
            ...(running
              ? [
                  {
                    color: SERIES,
                    hatched: true,
                    muted: true,
                    label: uiText("stats.soFar", { bucket: formatBucket(running, "short") }),
                  },
                ]
              : []),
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
          if (!point) return null;
          const title = formatBucket(point.day, "long");
          return (
            <ChartTooltipCard
              title={running === point.day ? uiText("stats.soFar", { bucket: title }) : title}
            >
              <ChartTooltipRow
                bar
                color={SERIES}
                label={label}
                value={point.current === null ? "—" : formatValue(point.current)}
              />
            </ChartTooltipCard>
          );
        }}
        above={(drawing) =>
          labelled.map((point) => {
            const at = dayNumber(point.day);
            const drawn = drawing.frame.points.find((candidate) => candidate.at === at);
            const value = drawn?.values.current;
            if (value == null || point.current === null) return null;
            return (
              <MarkLabel key={at} drawing={drawing} at={at} y={drawing.y(value) - 8}>
                {formatValue(point.current)}
              </MarkLabel>
            );
          })
        }
      >
        {(drawing) => (
          <Columns id={id} drawing={drawing} open={running === null ? null : dayNumber(running)} />
        )}
      </Plot>
    </figure>
  );
}
