import { formatMoney } from "@/lib/currency";
import { useId } from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { dayLabel } from "@/components/statistics/chart-format";
import { ChartFill, ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import { inputClasses } from "@/components/ui/input";
import { Figure } from "@/components/statistics/figure";
import {
  lossCost,
  type CountCoverage,
  type ReportDay,
  type ReportTotals,
} from "@/lib/api/cost-reports";
import {
  activeDot,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_MARGIN,
  CHART_STROKE_WIDTH,
  CHART_TICK,
  chartId,
} from "@/lib/chart-style";
import { ENERGY_UNIT } from "@/lib/electricity";
import { formatNumber } from "@/lib/format";
import { coverageText, energyText, valueText } from "./presentation";
import { reportText as t, type ReportMessage } from "./text";

const SERIES = "var(--chart-1)";

interface Measure {
  metric: ReportMessage;
  clock: ReportMessage;
  unit?: "currency" | "energy";
  value: (day: ReportTotals) => string | null;
  coverage?: (day: ReportTotals) => CountCoverage;
}

const measures: Measure[] = [
  {
    metric: "attemptEnergy",
    clock: "finishedClock",
    unit: "energy",
    value: (d) => d.attempts.energy.known_kwh,
    coverage: (d) => d.attempts.energy.coverage,
  },
  {
    metric: "completedEnergy",
    clock: "finishedClock",
    unit: "energy",
    value: (d) => d.by_outcome.completed.energy.known_kwh,
    coverage: (d) => d.by_outcome.completed.energy.coverage,
  },
  {
    metric: "failedEnergy",
    clock: "finishedClock",
    unit: "energy",
    value: (d) => d.by_outcome.failed.energy.known_kwh,
    coverage: (d) => d.by_outcome.failed.energy.coverage,
  },
  {
    metric: "cancelledEnergy",
    clock: "finishedClock",
    unit: "energy",
    value: (d) => d.by_outcome.cancelled.energy.known_kwh,
    coverage: (d) => d.by_outcome.cancelled.energy.coverage,
  },
  {
    metric: "attemptCost",
    clock: "finishedClock",
    unit: "currency",
    value: (d) => d.attempts.known_cost,
    coverage: (d) => d.attempts.cost_coverage,
  },
  {
    metric: "manufacturing",
    clock: "closedClock",
    unit: "currency",
    value: (d) => d.manufacturing.technical_cost,
  },
  {
    metric: "energyPerUnit",
    clock: "closedClock",
    unit: "energy",
    value: (d) => d.manufacturing.kwh_per_accepted_unit,
    coverage: (d) => d.manufacturing.energy.coverage,
  },
  {
    metric: "losses",
    clock: "closedClock",
    unit: "currency",
    value: (d) => lossCost(d.manufacturing),
  },
  {
    metric: "lossLotCost",
    clock: "closedClock",
    unit: "currency",
    value: (d) => d.manufacturing.loss_lot_cost,
  },
  {
    metric: "lossAttemptCost",
    clock: "closedClock",
    unit: "currency",
    value: (d) => d.manufacturing.failed_attempt_cost,
  },
  {
    metric: "deliveredCost",
    clock: "dispatchClock",
    unit: "currency",
    value: (d) => d.delivered.posted_cost,
  },
  { metric: "deliveredUnits", clock: "dispatchClock", value: (d) => d.delivered.units },
  {
    metric: "credits",
    clock: "effectiveClock",
    unit: "currency",
    value: (d) => d.adjustments.posted_amount,
  },
  { metric: "returnedUnits", clock: "effectiveClock", value: (d) => d.returned_units },
  {
    metric: "periodExpenses",
    clock: "effectiveClock",
    unit: "currency",
    value: (d) => d.period_expenses.technical_amount,
  },
];

export function Series({
  days,
  totals,
  currency,
  indicator,
  onIndicator,
}: {
  days: ReportDay[];
  totals: ReportTotals;
  currency: string;
  indicator: string | null;
  onIndicator: (metric: ReportMessage) => void;
}) {
  const selector = useId();
  const selected = measures.find((item) => item.metric === indicator) ?? measures[0];
  const fillId = chartId("cost-series", selector);
  const unit =
    selected.unit === "currency" ? currency : selected.unit === "energy" ? ENERGY_UNIT : null;
  const rows = days.map((day) => ({
    day: day.day,
    exact: selected.value(day),
    coverage: selected.coverage?.(day),
  }));
  const shown = (exact: string | null) =>
    selected.unit === "currency"
      ? formatMoney(exact, currency)
      : selected.unit === "energy"
        ? energyText(exact)
        : valueText(exact);
  const points = rows.map(({ day, exact }) => ({
    // Use real calendar spacing. Only chart coordinates use floating point.
    day: Date.parse(day),
    exact,
    y: exact !== null && Number.isFinite(Number(exact)) ? Number(exact) : null,
  }));
  // Insert gaps for unreported dates without introducing rows or synthetic zeroes.
  const chart = points.flatMap((point, index) => {
    const next = points[index + 1];
    return next && next.day - point.day > 86_400_000
      ? [point, { day: point.day + 86_400_000, exact: null, y: null }]
      : [point];
  });
  const title = unit ? `${t(selected.metric)} (${unit})` : t(selected.metric);
  return (
    <StatsPanel title={t("dailySeries")} status={t(selected.clock)}>
      <div className="grid gap-3 p-4">
        <div className="grid gap-1">
          <label className="text-field font-medium" htmlFor={selector}>
            {t("indicator")}
          </label>
          <select
            className={`${inputClasses} w-full max-w-sm`}
            id={selector}
            value={selected.metric}
            onChange={(event) => {
              const measure = measures.find((item) => item.metric === event.target.value);
              if (measure) onIndicator(measure.metric);
            }}
          >
            {measures.map(({ metric: label }) => (
              <option key={label} value={label}>
                {t(label)}
              </option>
            ))}
          </select>
        </div>
        <Figure
          size="md"
          label={t(selected.metric)}
          shown={selected.value(totals) === null ? null : shown(selected.value(totals))}
          note={t("wholePeriod")}
        />
        {chart.some(({ y }) => y !== null) && (
          <div aria-hidden="true">
            <ResponsiveContainer
              width="100%"
              height={200}
              initialDimension={{ width: 640, height: 200 }}
            >
              <AreaChart data={chart} margin={CHART_MARGIN} accessibilityLayer={false}>
                <ChartFill id={fillId} color={SERIES} />
                <CartesianGrid {...CHART_GRID} />
                <XAxis
                  dataKey="day"
                  type="number"
                  scale="time"
                  domain={["dataMin", "dataMax"]}
                  ticks={points.map(({ day }) => day)}
                  tickFormatter={(day: number) =>
                    dayLabel(new Date(day).toISOString().slice(0, 10), "short")
                  }
                  tick={CHART_TICK}
                  minTickGap={44}
                  tickLine={false}
                  axisLine={false}
                />
                <YAxis
                  width={82}
                  tick={CHART_TICK}
                  tickLine={false}
                  axisLine={false}
                  tickFormatter={(value: number) =>
                    formatNumber(value, {
                      notation:
                        value !== 0 && (Math.abs(value) < 0.001 || Math.abs(value) >= 1e8)
                          ? "scientific"
                          : "standard",
                      maximumSignificantDigits: 4,
                    })
                  }
                />
                <Tooltip
                  isAnimationActive={false}
                  cursor={CHART_LINE_CURSOR}
                  content={({ active, label }) => {
                    const point = active
                      ? points.find(({ day }) => day === Number(label))
                      : undefined;
                    if (!point) return null;
                    return (
                      <ChartTooltipCard
                        title={dayLabel(new Date(point.day).toISOString().slice(0, 10), "long")}
                      >
                        <ChartTooltipRow
                          color={SERIES}
                          label={t(selected.metric)}
                          value={shown(point.exact)}
                        />
                      </ChartTooltipCard>
                    );
                  }}
                />
                <Area
                  className="chart-draw"
                  type="linear"
                  dataKey="y"
                  stroke={SERIES}
                  strokeWidth={CHART_STROKE_WIDTH}
                  fill={`url(#${fillId})`}
                  // Days stand apart, so each keeps its mark.
                  dot={{ r: 2.5, fill: SERIES, strokeWidth: 0 }}
                  activeDot={activeDot(SERIES)}
                  isAnimationActive={false}
                  connectNulls={false}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
        <div className="@container/series max-h-80 overflow-auto">
          <table className="w-full text-xs @min-[22rem]/series:text-sm">
            <caption className="pb-2 text-left text-muted-foreground">
              {title} · {t(selected.clock)}
            </caption>
            <thead className="sticky top-0 border-b bg-card">
              <tr>
                <th scope="col" className="px-1.5 @min-[22rem]/series:px-3 py-2 text-left">
                  {t("day")}
                </th>
                <th scope="col" className="px-1.5 @min-[22rem]/series:px-3 py-2 text-right">
                  {t("value")}
                </th>
                {selected.coverage && (
                  <th
                    scope="col"
                    className="px-1.5 @min-[22rem]/series:px-3 py-2 text-right wrap-anywhere"
                  >
                    {t("coverage")}
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-border tabular-nums">
              {rows.map(({ day, exact, coverage }) => (
                <tr key={day}>
                  <th
                    scope="row"
                    className="px-1.5 @min-[22rem]/series:px-3 py-1.5 text-left font-medium"
                  >
                    <time className="whitespace-nowrap" dateTime={day}>
                      {dayLabel(day, "short")}
                    </time>
                  </th>
                  <td
                    className="px-1.5 @min-[22rem]/series:px-3 py-1.5 text-right whitespace-nowrap"
                    title={exact === null ? undefined : exact + " " + (unit ?? "")}
                  >
                    {shown(exact)}
                  </td>
                  {coverage && (
                    <td className="px-1.5 @min-[22rem]/series:px-3 py-1.5 text-right">
                      {coverageText(coverage)}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </StatsPanel>
  );
}
