import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Area,
  CartesianGrid,
  ComposedChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { MeterPoint, Quantity } from "@/lib/api/energy";
import { formatNumber, parseApiInstant } from "@/lib/format";
import { useI18n } from "@/lib/i18n";
import { ChartFill, ChartTooltipCard, ChartTooltipRow, SeriesKey } from "@/components/ui/chart";
import {
  activeDot,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_STROKE_WIDTH,
  CHART_TICK,
  chartId,
} from "@/lib/chart-style";
import { niceTimeTicks } from "../telemetry";
import {
  energyDate,
  quantityText,
  readingAmount,
  readingText,
  valueScale,
  withGaps,
  type Sample,
} from "./presentation";

const QUANTITIES = ["power", "energy"] as const satisfies readonly Quantity[];
const STROKE = { power: "var(--chart-2)", energy: "var(--chart-1)" } as const;
const CHART_HEIGHT = 148;

/** Charted readings of one quantity: the latest assignment and segment, with a measured time. */
function plotted(points: MeterPoint[], quantity: Quantity) {
  const binding = points.at(-1)?.binding_id;
  const series = points.filter(
    (point) => point.quantity === quantity && point.binding_id === binding,
  );
  const latest = series.at(-1);
  const samples = series.flatMap((point) => {
    const time = parseApiInstant(point.observed_at)?.getTime();
    return point.epoch === latest?.epoch && point.verified_time && time !== undefined
      ? [{ time, value: readingAmount(quantity, point.value) }]
      : [];
  });
  return { latest, samples: withGaps(samples) };
}

export function MeterHistory({
  points,
  truncated,
  hours,
  end,
}: {
  points: MeterPoint[];
  truncated: boolean;
  hours: number;
  end: number;
}) {
  const { t } = useI18n();
  if (points.length === 0)
    return <p className="text-sm text-muted-foreground">{t("energy.noSample")}</p>;
  const series = QUANTITIES.map((quantity) => ({ quantity, ...plotted(points, quantity) }));
  const charts = series.some(({ samples }) => samples.some(({ value }) => value !== null));

  // One tile per quantity, as metrics dashboards set them: the latest value,
  // then its history. Tiles split by a rule instead of nesting boxes.
  return (
    <>
      <div className="grid gap-y-6 xl:grid-cols-2 xl:divide-x xl:divide-border">
        {series.map(({ quantity, latest, samples }) => {
          const readout = <Readout quantity={quantity} latest={latest} />;
          return charts ? (
            <figure
              key={quantity}
              aria-label={t(`energy.series.${quantity}`)}
              className="min-w-0 space-y-3 xl:px-6 xl:first:ps-0 xl:last:pe-0"
            >
              <figcaption>{readout}</figcaption>
              {samples.some(({ value }) => value !== null) ? (
                <MeterChart quantity={quantity} samples={samples} hours={hours} end={end} />
              ) : (
                // Readings without a measured time; with none at all the readout says so.
                latest && (
                  <p
                    className="flex items-center justify-center rounded-md border border-dashed border-border px-3 text-center text-xs text-muted-foreground"
                    style={{ height: CHART_HEIGHT }}
                  >
                    {t("energy.noChart")}
                  </p>
                )
              )}
            </figure>
          ) : (
            <div key={quantity} className="min-w-0 xl:px-6 xl:first:ps-0 xl:last:pe-0">
              {readout}
            </div>
          );
        })}
      </div>
      {!charts && (
        <p className="rounded-md border border-dashed border-border px-3 py-6 text-center text-sm text-muted-foreground">
          {t("energy.noChart")}
        </p>
      )}
      {truncated && <p className="text-xs text-muted-foreground">{t("energy.truncated")}</p>}
      <ReadingTable points={points} />
    </>
  );
}

function Readout({ quantity, latest }: { quantity: Quantity; latest: MeterPoint | undefined }) {
  const { t, locale } = useI18n();
  return (
    <div className="min-w-0 space-y-1">
      <p className="flex items-center gap-2 text-xs font-medium text-muted-foreground">
        <SeriesKey color={STROKE[quantity]} />
        {t(`energy.series.${quantity}`)}
      </p>
      {latest ? (
        <>
          <p className="text-2xl font-semibold leading-none tracking-tight tabular-nums">
            {readingText(quantity, latest.value)}
          </p>
          <p className="text-xs text-muted-foreground">
            {t(latest.verified_time ? "energy.measuredAt" : "energy.receivedAt", {
              date: energyDate(latest.observed_at, locale) ?? "",
            })}
          </p>
        </>
      ) : (
        <p className="text-sm text-muted-foreground">{t("energy.noSample")}</p>
      )}
    </div>
  );
}

function MeterChart({
  quantity,
  samples,
  hours,
  end,
}: {
  quantity: Quantity;
  samples: Sample[];
  hours: number;
  end: number;
}) {
  const { t, locale } = useI18n();
  const fillId = chartId("meter", useId());
  const start = end - hours * 3600_000;
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const tickTime = new Intl.DateTimeFormat(
    locale,
    hours > 24 ? { month: "short", day: "numeric" } : { hour: "numeric", minute: "2-digit" },
  );
  const pointTime = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "medium" });
  const values = samples.flatMap(({ value }) => (value === null ? [] : [value]));
  const scale = valueScale(quantity, Math.min(...values), Math.max(...values));
  const stroke = STROKE[quantity];
  const tick = (value: number) => formatNumber(value, { maximumFractionDigits: 3 });
  return (
    <div aria-hidden>
      <ResponsiveContainer width="100%" height={CHART_HEIGHT}>
        <ComposedChart
          data={samples}
          accessibilityLayer={false}
          margin={{ top: 4, right: 12, bottom: 0, left: 0 }}
        >
          <ChartFill id={fillId} color={stroke} />
          <CartesianGrid {...CHART_GRID} />
          <XAxis
            dataKey="time"
            type="number"
            domain={[start, end]}
            allowDataOverflow
            ticks={niceTimeTicks(start, end, timeZone)}
            interval="preserveStartEnd"
            minTickGap={24}
            tickFormatter={(value: number) => tickTime.format(value)}
            tickLine={false}
            axisLine={false}
            tickMargin={8}
            tick={CHART_TICK}
          />
          <YAxis
            dataKey="value"
            type="number"
            domain={scale.domain}
            ticks={scale.ticks}
            interval={0}
            tickFormatter={tick}
            tickLine={false}
            axisLine={false}
            tickMargin={6}
            // Wide enough for the longest label in the 11px mono face.
            width={Math.max(...scale.ticks.map((value) => tick(value).length)) * 7 + 20}
            tick={CHART_TICK}
          />
          <Tooltip
            isAnimationActive={false}
            cursor={CHART_LINE_CURSOR}
            content={({ active, label }) => {
              const sample = active
                ? samples.find(({ time }) => time === Number(label))
                : undefined;
              if (!sample || sample.value === null) return null;
              return (
                <ChartTooltipCard title={pointTime.format(sample.time)}>
                  <ChartTooltipRow
                    color={stroke}
                    label={t(`energy.series.${quantity}`)}
                    value={quantityText(quantity, sample.value)}
                  />
                </ChartTooltipCard>
              );
            }}
          />
          <Area
            type="monotone"
            dataKey="value"
            stroke={stroke}
            strokeWidth={CHART_STROKE_WIDTH}
            fill={`url(#${fillId})`}
            dot={samples.length === 1 ? { r: 2.5, fill: stroke, strokeWidth: 0 } : false}
            activeDot={activeDot(stroke)}
            isAnimationActive={false}
            connectNulls={false}
          />
        </ComposedChart>
      </ResponsiveContainer>
    </div>
  );
}

function ReadingTable({ points }: { points: MeterPoint[] }) {
  const { t, locale } = useI18n();
  const tableId = useId();
  const [open, setOpen] = useState(false);
  return (
    <div className="space-y-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        aria-expanded={open}
        aria-controls={tableId}
        onClick={() => setOpen((shown) => !shown)}
      >
        {t("energy.readingTable")}
      </Button>
      <div
        id={tableId}
        hidden={!open}
        className="max-h-72 overflow-auto rounded-md border border-border"
      >
        <table className="w-full text-left text-xs">
          <thead>
            <tr className="text-muted-foreground">
              <th scope="col" className="p-2">
                {t("energy.time")}
              </th>
              <th scope="col" className="p-2">
                {t("energy.reading")}
              </th>
              <th scope="col" className="p-2">
                {t("energy.segment")}
              </th>
            </tr>
          </thead>
          <tbody className="divide-y divide-border">
            {points
              .slice()
              .reverse()
              .map((point) => (
                <tr
                  key={`${point.binding_id}:${point.epoch}:${point.quantity}:${point.observed_at}`}
                >
                  <td className="p-2">
                    {energyDate(point.observed_at, locale)}
                    {!point.verified_time && ` · ${t("energy.unverifiedTime")}`}
                  </td>
                  <td className="p-2 tabular-nums">{readingText(point.quantity, point.value)}</td>
                  <td className="p-2 tabular-nums">
                    {t("energy.segmentValue", { binding: point.binding_id, epoch: point.epoch })}
                  </td>
                </tr>
              ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
