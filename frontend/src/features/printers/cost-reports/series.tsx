import { useId, useState } from "react";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, XAxis, YAxis } from "recharts";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { CHART_TICK, dayLabel } from "@/components/statistics/chart-format";
import { inputClasses } from "@/components/ui/input";
import type { CountCoverage, ReportDay } from "@/lib/api/cost-reports";
import { formatNumber } from "@/lib/format";
import { coverageText, displayMoney, valueText } from "./presentation";
import { reportText as t, type ReportMessage } from "./text";

interface Measure {
  metric: ReportMessage;
  clock: ReportMessage;
  unit?: "currency" | "kWh";
  value: (day: ReportDay) => string | null;
  coverage?: (day: ReportDay) => CountCoverage;
}

const measures: Measure[] = [
  {
    metric: "attemptEnergy",
    clock: "finishedClock",
    unit: "kWh",
    value: (d) => d.attempts.energy.known_kwh,
    coverage: (d) => d.attempts.energy.coverage,
  },
  {
    metric: "completedEnergy",
    clock: "finishedClock",
    unit: "kWh",
    value: (d) => d.by_outcome.completed.energy.known_kwh,
    coverage: (d) => d.by_outcome.completed.energy.coverage,
  },
  {
    metric: "failedEnergy",
    clock: "finishedClock",
    unit: "kWh",
    value: (d) => d.by_outcome.failed.energy.known_kwh,
    coverage: (d) => d.by_outcome.failed.energy.coverage,
  },
  {
    metric: "cancelledEnergy",
    clock: "finishedClock",
    unit: "kWh",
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
    unit: "kWh",
    value: (d) => d.manufacturing.kwh_per_accepted_unit,
    coverage: (d) => d.manufacturing.energy.coverage,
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

export function Series({ days, currency }: { days: ReportDay[]; currency: string }) {
  const selector = useId();
  const [selected, setSelected] = useState(measures[0]);
  const unit = selected.unit === "currency" ? currency : selected.unit;
  const rows = days.map((day) => ({
    day: day.day,
    exact: selected.value(day),
    coverage: selected.coverage?.(day),
  }));
  const wattHours =
    unit === "kWh" &&
    rows.some(({ exact }) => Number(exact) > 0) &&
    rows.every(({ exact }) => Number(exact) < 1);
  const points = rows.map(({ day, exact }) => ({
    // Use real calendar spacing. Only chart coordinates use floating point.
    day: Date.parse(day),
    y:
      exact !== null && Number.isFinite(Number(exact))
        ? Number(exact) * (wattHours ? 1000 : 1)
        : null,
  }));
  // Insert gaps for unreported dates without introducing rows or synthetic zeroes.
  const chart = points.flatMap((point, index) => {
    const next = points[index + 1];
    return next && next.day - point.day > 86_400_000
      ? [point, { day: point.day + 86_400_000, y: null }]
      : [point];
  });
  const title = unit ? `${t(selected.metric)} (${wattHours ? "Wh" : unit})` : t(selected.metric);
  return (
    <StatsPanel title={t("dailySeries")} status={t(selected.clock)}>
      <div className="grid gap-3 p-4">
        <div className="grid gap-1">
          <label className="text-sm font-medium" htmlFor={selector}>
            {t("indicator")}
          </label>
          <select
            className={`${inputClasses} w-full max-w-sm`}
            id={selector}
            value={selected.metric}
            onChange={(event) => {
              const measure = measures.find((item) => item.metric === event.target.value);
              if (measure) setSelected(measure);
            }}
          >
            {measures.map(({ metric: label }) => (
              <option key={label} value={label}>
                {t(label)}
              </option>
            ))}
          </select>
        </div>
        {chart.some(({ y }) => y !== null) && (
          <div aria-hidden="true">
            <ResponsiveContainer
              width="100%"
              height={200}
              initialDimension={{ width: 640, height: 200 }}
            >
              <LineChart data={chart} accessibilityLayer={false}>
                <CartesianGrid vertical={false} stroke="var(--chart-grid)" />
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
                />
                <YAxis
                  width={82}
                  tick={CHART_TICK}
                  tickLine={false}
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
                <Line
                  dataKey="y"
                  stroke="var(--chart-1)"
                  strokeWidth={2}
                  dot={{ r: 3 }}
                  isAnimationActive={false}
                />
              </LineChart>
            </ResponsiveContainer>
          </div>
        )}
        <div className="max-h-80 overflow-auto">
          <table className="w-full text-sm">
            <caption className="pb-2 text-left text-muted-foreground">
              {title} · {t(selected.clock)}
            </caption>
            <thead className="sticky top-0 border-b bg-card">
              <tr>
                <th scope="col" className="px-3 py-2 text-left">
                  {t("day")}
                </th>
                <th scope="col" className="px-3 py-2 text-right">
                  {t("value")}
                </th>
                {selected.coverage && (
                  <th scope="col" className="px-3 py-2 text-right">
                    {t("coverage")}
                  </th>
                )}
              </tr>
            </thead>
            <tbody className="divide-y divide-border tabular-nums">
              {rows.map(({ day, exact, coverage }) => (
                <tr key={day}>
                  <th scope="row" className="px-3 py-1.5 text-left font-medium">
                    <time dateTime={day}>{dayLabel(day, "short")}</time>
                  </th>
                  <td
                    className="px-3 py-1.5 text-right"
                    title={exact === null ? undefined : exact + " " + (unit ?? "")}
                  >
                    {selected.unit === "currency"
                      ? displayMoney(exact, currency)
                      : valueText(exact, unit)}
                  </td>
                  {coverage && <td className="px-3 py-1.5 text-right">{coverageText(coverage)}</td>}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </StatsPanel>
  );
}
