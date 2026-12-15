import { useId } from "react";

import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import {
  bucketFormatter,
  bucketHoldsNow,
  type BucketStep,
  type BucketStyle,
} from "@/components/statistics/chart-format";
import { ChartHatch, ChartLegend, ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import {
  CHART_BAR_CURSOR,
  CHART_CAPPED_MARGIN,
  CHART_COLUMN_GAP,
  CHART_COLUMN_MAX,
  CHART_COLUMN_RADIUS,
  CHART_GRID,
  CHART_REFERENCE,
  CHART_TICK,
  chartId,
  valueAxis,
} from "@/lib/chart-style";
import { useReport, useSeries } from "@/components/statistics/catalog-queries";
import {
  OverviewSummary,
  PrintersAgainstFleet,
  FailureCausesByPrinter,
} from "@/components/statistics/overview-panels";
import { Figure } from "@/components/statistics/figure";
import { MeasureBar } from "@/components/statistics/measure-bar";
import { PanelEmpty, PanelStatus } from "@/components/statistics/panel-status";
import { RankingList } from "@/components/statistics/ranking-list";
import { namedFirst } from "@/lib/statistics-readings";
import { TrendChart } from "@/components/statistics/trend-chart";
import type { TrendPoint } from "@/components/statistics/chart-format";
import { type BusinessMetricRow, type MetricReportRow } from "@/lib/api/analytics";
import type {
  ListOrder,
  CatalogPanel,
  DashboardMeasure,
  DashboardPanel,
  FigurePanel,
  PrinterPanel,
  TrendPanel,
} from "@/lib/api/dashboards";
import {
  catalogDaily,
  catalogDailyMetric,
  catalogFigure,
  catalogFormat,
  catalogList,
  catalogMonths,
  catalogNames,
  CATALOG_SPECS,
  listScale,
  materialName,
  reprintCounts,
} from "@/lib/catalog-panels";
import {
  formatMeasure,
  measureMetric,
  measureValue,
  panelTitle,
  printerValues,
} from "@/lib/dashboard-panels";
import { panelScope } from "@/lib/dashboard-scope";
import { sortRows } from "@/lib/table-sort";
import { Link } from "@/lib/link";
import { CostDashboardPanel } from "./cost-dashboard-panel";
import { formatNumber } from "@/lib/format";
import { uiText } from "@/lib/locale";
import {
  pointChange,
  relativeChange,
  type OverviewWindows,
  type Window,
} from "@/lib/statistics-overview";

type Step = TrendPanel["step"];

/** Where a measure going up is good news, bad news, or neither. */
const UP_IS = {
  completed_prints: "good",
  failed_prints: "bad",
  success_rate: "good",
  print_hours: "good",
  filament_kg: "neutral",
  print_cost: "bad",
} satisfies Record<DashboardMeasure, "good" | "bad" | "neutral">;

/** Buckets in date order; a day window counts every day, a printed one or not. */
function points(
  rows: BusinessMetricRow[],
  measure: DashboardMeasure,
  step: Step,
  window: Window | undefined,
  previous: BusinessMetricRow[] | null,
): TrendPoint[] {
  const byBucket = (source: BusinessMetricRow[]) => {
    const buckets = new Map<string, BusinessMetricRow[]>();
    for (const row of source)
      buckets.set(row.keys.bucket, [...(buckets.get(row.keys.bucket) ?? []), row]);
    return buckets;
  };
  const current = byBucket(rows);
  const days =
    step === "day" && window ? window.days : [...current.keys()].sort((a, b) => a.localeCompare(b));
  const earlier = previous ? byBucket(previous) : null;
  return days.map((day, index) => {
    const point: TrendPoint = { day, current: measureValue(current.get(day) ?? [], measure) };
    if (earlier && window) {
      const priorDay = previousDay(window, index);
      point.previous =
        priorDay === null ? null : measureValue(earlier.get(priorDay) ?? [], measure);
    }
    return point;
  });
}

// The previous window has the same number of days, so position matches position.
function previousDay(window: Window, index: number) {
  const day = new Date(window.from);
  day.setDate(day.getDate() - window.days.length + index);
  const y = day.getFullYear();
  const m = String(day.getMonth() + 1).padStart(2, "0");
  const d = String(day.getDate()).padStart(2, "0");
  return `${y}-${m}-${d}`;
}

const SERIES = "var(--chart-1)";

function BarTooltip({
  active,
  payload,
  label,
  name,
  running,
  formatValue,
  formatBucket,
}: {
  active?: boolean;
  payload?: { payload: TrendPoint }[];
  label?: string;
  name: string;
  /** The bucket still running, whose total is only what has happened so far. */
  running: string | null;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point || !label) return null;
  const title = formatBucket(label, "long");
  return (
    <ChartTooltipCard title={running === label ? uiText("stats.soFar", { bucket: title }) : title}>
      <ChartTooltipRow
        bar
        color={SERIES}
        label={name}
        value={point.current === null ? "—" : formatValue(point.current)}
      />
    </ChartTooltipCard>
  );
}

/**
 * Columns per bucket. The peak and the latest bucket carry their reading on
 * the cap, a dashed rule marks the average of the finished buckets, and a
 * bucket still running is striped, as a total so far.
 */
function BarsChart({
  data,
  label,
  height,
  step,
  formatValue,
  formatBucket,
  legend = true,
}: {
  data: TrendPoint[];
  label: string;
  height: number;
  step: BucketStep;
  formatValue: (value: number) => string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
  /** A preview inside "Add panels" draws the plot alone. */
  legend?: boolean;
}) {
  const hatch = chartId("running", useId());
  const last = data.at(-1)?.day ?? null;
  const running = last && bucketHoldsNow(last, step, new Date()) ? last : null;
  const settled = data.flatMap((point) =>
    point.day !== running && point.current !== null ? [point.current] : [],
  );
  // An average of one or two buckets says nothing the columns don't.
  const average =
    settled.length >= 3 ? settled.reduce((sum, value) => sum + value, 0) / settled.length : null;
  const peak = data.reduce<TrendPoint | null>(
    (best, point) =>
      point.current !== null && (best?.current ?? -Infinity) < point.current ? point : best,
    null,
  );
  const labelled = new Set([peak?.day, last]);
  return (
    <figure aria-label={label} className="m-0 flex flex-col gap-2">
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
      <ResponsiveContainer width="100%" height={height}>
        <BarChart data={data} margin={CHART_CAPPED_MARGIN} barCategoryGap={CHART_COLUMN_GAP}>
          <ChartHatch id={hatch} color={SERIES} />
          <CartesianGrid {...CHART_GRID} />
          <XAxis
            dataKey="day"
            tickFormatter={(day: string) => formatBucket(day, "short")}
            tickLine={false}
            axisLine={false}
            minTickGap={24}
            tick={CHART_TICK}
          />
          <YAxis
            {...valueAxis(
              data.map((point) => point.current),
              formatValue,
            )}
            tickLine={false}
            axisLine={false}
            tick={CHART_TICK}
          />
          <Tooltip
            isAnimationActive={false}
            cursor={CHART_BAR_CURSOR}
            content={
              <BarTooltip
                name={label}
                running={running}
                formatValue={formatValue}
                formatBucket={formatBucket}
              />
            }
          />
          {average !== null && (
            <ReferenceLine y={average} ifOverflow="extendDomain" {...CHART_REFERENCE} />
          )}
          <Bar
            dataKey="current"
            fill={SERIES}
            radius={CHART_COLUMN_RADIUS}
            maxBarSize={CHART_COLUMN_MAX}
            isAnimationActive={false}
          >
            {data.map((point) => (
              <Cell key={point.day} fill={point.day === running ? `url(#${hatch})` : SERIES} />
            ))}
            <LabelList
              dataKey="current"
              content={(props) => (
                <CapLabel
                  {...props}
                  show={labelled.has(data[Number(props.index)]?.day)}
                  format={formatValue}
                />
              )}
            />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </figure>
  );
}

/** A column's reading, centred just above its cap. */
function CapLabel({
  x,
  y,
  width,
  value,
  show,
  format,
}: {
  x?: number | string;
  y?: number | string;
  width?: number | string;
  value?: unknown;
  show: boolean;
  format: (value: number) => string;
}) {
  if (!show || !Number.isFinite(value) || x === undefined || y === undefined) return null;
  return (
    <text
      x={Number(x) + Number(width ?? 0) / 2}
      y={Number(y) - 8}
      textAnchor="middle"
      {...CHART_TICK}
      fontWeight={600}
      fill="var(--foreground)"
    >
      {format(Number(value))}
    </text>
  );
}

function TrendBody({
  panel,
  windows,
  currency,
  height,
  preview,
}: {
  panel: TrendPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  height: number;
  preview: boolean;
}) {
  const metric = measureMetric(panel.measure);
  // All history reads by month: years of single days would be noise.
  const step = windows === null && panel.step === "day" ? "month" : panel.step;
  const comparing = step === "day" && panel.chart === "line" && windows !== null;
  const scope = panelScope(panel);
  const current = useSeries(metric, windows?.current, step, scope);
  const previous = useSeries(metric, windows?.previous, step, scope, comparing);
  const format = (value: number) => formatMeasure(panel.measure, value, currency);
  const formatBucket = bucketFormatter(step);
  const label = panelTitle(panel);
  return (
    <PanelStatus query={current} height={height}>
      {({ rows }) => {
        if (!rows.length) return <PanelEmpty />;
        const prior =
          comparing && previous.data && "rows" in previous.data ? previous.data.rows : null;
        const data = points(rows, panel.measure, step, windows?.current, prior);
        return panel.chart === "bars" ? (
          <BarsChart
            data={data}
            label={label}
            height={height}
            step={step}
            formatValue={format}
            formatBucket={formatBucket}
            legend={!preview}
          />
        ) : (
          <TrendChart
            points={data}
            label={label}
            comparing={prior !== null}
            seriesLabel={label}
            formatValue={format}
            formatBucket={formatBucket}
            domain={panel.measure === "success_rate" ? [0, 1] : undefined}
            step={step}
            allowDecimals={
              panel.measure !== "completed_prints" && panel.measure !== "failed_prints"
            }
            legend={!preview}
            height={height}
          />
        );
      }}
    </PanelStatus>
  );
}

const BETTER = { good: "up", bad: "down", neutral: "neither" } as const;

function FigureBody({
  panel,
  windows,
  currency,
  preview,
}: {
  panel: FigurePanel;
  windows: OverviewWindows | null;
  currency: string | null;
  /** A preview inside "Add panels" keeps the trend to a bare line. */
  preview: boolean;
}) {
  const metric = measureMetric(panel.measure);
  const scope = panelScope(panel);
  // Day buckets give the same total as one month bucket, and the period's shape;
  // all history reads its shape by month.
  const step = windows ? "day" : "month";
  const current = useSeries(metric, windows?.current, step, scope);
  const previous = useSeries(metric, windows?.previous, step, scope, windows !== null);
  return (
    <PanelStatus query={current} height={56}>
      {({ rows }) => {
        const value = measureValue(rows, panel.measure);
        const prior =
          previous.data && "rows" in previous.data
            ? measureValue(previous.data.rows, panel.measure)
            : null;
        const change =
          panel.measure === "success_rate"
            ? pointChange(value, prior)
            : relativeChange(value, prior);
        const daily = points(rows, panel.measure, step, windows?.current, null);
        const format = (amount: number) => formatMeasure(panel.measure, amount, currency);
        return (
          <Figure
            shown={value === null ? null : format(value)}
            change={windows ? change : null}
            before={prior === null ? null : format(prior)}
            better={BETTER[UP_IS[panel.measure]]}
            note={windows && !change ? uiText("dashboards.noComparison") : null}
            series={daily.map((point) => point.current)}
            seriesMax={panel.measure === "success_rate" ? 1 : undefined}
            trend={
              preview || daily.length < 2 ? undefined : (
                <TrendChart
                  points={daily}
                  label={uiText(step === "day" ? "stats.perDay" : "stats.perMonth")}
                  seriesLabel={uiText(step === "day" ? "stats.perDay" : "stats.perMonth")}
                  comparing={false}
                  legend={false}
                  height="fill"
                  ticks={3}
                  step={step}
                  formatValue={format}
                  formatBucket={bucketFormatter(step)}
                  allowDecimals={
                    panel.measure !== "completed_prints" && panel.measure !== "failed_prints"
                  }
                  domain={panel.measure === "success_rate" ? [0, 1] : undefined}
                />
              )
            }
            className="h-full"
          />
        );
      }}
    </PanelStatus>
  );
}

interface BarRow {
  key: string;
  label: string;
  detail?: string | null;
  note?: string | null;
  value: number | null;
  shown: string;
  href?: string | null;
  unknown?: boolean;
}

/** A ranked panel: rows in the panel's order, unnamed groups last, up to `limit`. */
function BarList({
  rows,
  includeEmpty = false,
  label,
  max,
  limit,
  order,
  links = true,
}: {
  includeEmpty?: boolean;
  rows: BarRow[];
  label: string;
  max?: number;
  limit: number;
  order: ListOrder;
  /** A preview inside "Add panels" names rows without linking away. */
  links?: boolean;
}) {
  const shown = namedFirst(
    sortRows(
      includeEmpty ? rows : rows.filter((row) => row.value !== null && row.value > 0),
      (row) => (order.sort_by === "name" ? row.label : row.value),
      order.direction,
    ),
  ).slice(0, limit);
  if (!shown.length) return <PanelEmpty />;
  return <RankingList items={shown} label={label} scale={max} links={links} />;
}

function PrinterBody({
  panel,
  windows,
  currency,
  limit,
}: {
  panel: PrinterPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  limit: number;
}) {
  const query = useSeries("monthly_printer_totals", windows?.current, "month", panelScope(panel));
  return (
    <PanelStatus query={query} height={96}>
      {({ rows }) => (
        <BarList
          order={panel}
          label={panelTitle(panel)}
          limit={limit}
          max={panel.measure === "success_rate" ? 1 : undefined}
          includeEmpty={panel.measure === "print_cost"}
          rows={printerValues(rows, panel.measure).map((printer) => ({
            key: String(printer.id),
            ...(printer.id === null
              ? { label: uiText("dashboards.noPrinter"), unknown: true }
              : {
                  label: printer.name || uiText("dashboards.unknownPrinter"),
                  unknown: !printer.name,
                }),
            value: printer.value,
            shown:
              printer.value === null ? "—" : formatMeasure(panel.measure, printer.value, currency),
          }))}
        />
      )}
    </PanelStatus>
  );
}

function measured(row: MetricReportRow, name: string) {
  const value = row.values[name];
  return value && "value" in value ? value.value : null;
}

function MaterialsBody({
  panel,
  windows,
  limit,
}: {
  panel: DashboardPanel & { kind: "materials" };
  windows: OverviewWindows | null;
  limit: number;
}) {
  const query = useReport("material_consumption", windows?.current, panelScope(panel));
  return (
    <PanelStatus query={query} height={96}>
      {({ rows }) => (
        <BarList
          order={panel}
          label={panelTitle(panel)}
          limit={limit}
          rows={rows.map((row) => {
            const kg = measured(row, "filament_kg");
            return {
              key: `${row.keys.material_type ?? ""}|${row.keys.material_brand ?? ""}`,
              ...materialName(row),
              value: kg,
              shown: kg === null ? "—" : formatMeasure("filament_kg", kg, null),
            };
          })}
        />
      )}
    </PanelStatus>
  );
}

function CatalogBody({
  panel,
  windows,
  currency,
  height,
  limit,
  preview,
}: {
  panel: CatalogPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  height: number;
  limit: number;
  /** A preview inside "Add panels" names rows without linking away and draws figures bare. */
  preview: boolean;
}) {
  const links = !preview;
  const spec = CATALOG_SPECS[panel.metric];
  const scope = panelScope(panel);
  const comparing = spec.reading === "figure" && windows !== null;
  // A library's growth is read over all of its months, not the selected period.
  const window = spec.reading === "months" ? undefined : windows?.current;
  const current = useReport(panel.metric, window, scope);
  const previous = useReport(panel.metric, windows?.previous, scope, comparing);
  // A figure with a calendar series draws its days under the reading.
  const dailyMetric = spec.reading === "figure" ? catalogDailyMetric(panel.metric) : null;
  const daily = useSeries(
    dailyMetric ?? "print_cost",
    windows?.current,
    "day",
    scope,
    dailyMetric !== null && windows !== null && !preview,
  );
  const label = panelTitle(panel);
  return (
    <PanelStatus query={current} height={spec.reading === "figure" ? 56 : 96}>
      {({ rows, labels }) => {
        const ctx = { labels, currency };
        switch (spec.reading) {
          case "figure": {
            const figure = catalogFigure(panel.metric, rows, ctx);
            const earlier =
              previous.data && "rows" in previous.data
                ? catalogFigure(panel.metric, previous.data.rows, ctx)
                : null;
            const before = earlier?.value ?? null;
            // Rates in percent move in points; money and weights move in percent.
            const inPoints =
              panel.metric === "reprint_rate" || panel.metric === "filament_accuracy";
            const change = inPoints
              ? pointChange(figure.value, before)
              : relativeChange(figure.value, before);
            const format = catalogFormat(panel.metric, ctx);
            const days =
              windows && daily.data && "rows" in daily.data
                ? catalogDaily(panel.metric, daily.data.rows, windows.current.days, ctx)
                : [];
            const reprints = panel.metric === "reprint_rate" ? reprintCounts(rows) : null;
            const trend =
              !preview && days.some((day) => day.current !== null) ? (
                <TrendChart
                  points={days}
                  label={uiText("stats.perDay")}
                  seriesLabel={uiText("stats.perDay")}
                  comparing={false}
                  legend={false}
                  height="fill"
                  ticks={3}
                  step="day"
                  formatValue={format}
                  formatBucket={bucketFormatter("day")}
                  allowDecimals
                />
              ) : !preview && reprints ? (
                <div className="flex flex-col gap-2">
                  <MeasureBar fraction={reprints.again / reprints.printed} />
                  <p className="text-sm text-muted-foreground">
                    {uiText("dashboards.reprintedOf", {
                      again: formatNumber(reprints.again),
                      printed: formatNumber(reprints.printed),
                    })}
                  </p>
                </div>
              ) : undefined;
            return (
              <Figure
                shown={figure.value === null ? null : figure.shown}
                change={comparing ? change : null}
                before={earlier && before !== null ? earlier.shown : null}
                better={BETTER[spec.upIs]}
                note={
                  figure.detail ?? (comparing && !change ? uiText("dashboards.noComparison") : null)
                }
                trend={trend}
                className="h-full"
              />
            );
          }
          case "list":
            return (
              <BarList
                order={panel}
                label={label}
                limit={limit}
                max={listScale(panel.metric)}
                links={links}
                rows={catalogList(panel.metric, rows, ctx)}
              />
            );
          case "names": {
            const names = sortRows(catalogNames(rows, ctx), (name) => name.label, panel.direction);
            if (!names.length)
              return (
                <p className="py-6 text-sm text-muted-foreground">
                  {uiText("dashboards.allPrinted")}
                </p>
              );
            return (
              <ul aria-label={label} className="flex flex-col gap-1.5 py-1 text-sm">
                {names.slice(0, limit).map((name) => (
                  <li key={name.key} className="truncate">
                    {links && name.href ? (
                      <Link href={name.href} className="hover:underline">
                        {name.label}
                      </Link>
                    ) : (
                      name.label
                    )}
                  </li>
                ))}
                {names.length > limit && (
                  <li className="text-muted-foreground">
                    {uiText("dashboards.moreNames", { count: names.length - limit })}
                  </li>
                )}
              </ul>
            );
          }
          case "months": {
            const data = catalogMonths(rows);
            if (!data.length) return <PanelEmpty />;
            return (
              <BarsChart
                data={data}
                label={label}
                height={height}
                step="month"
                formatValue={(value) => formatNumber(value)}
                formatBucket={bucketFormatter("month")}
              />
            );
          }
        }
      }}
    </PanelStatus>
  );
}

/**
 * What a panel shows, read from the statistics catalog for the period. A
 * preview is the same reading drawn smaller.
 */
export function DashboardPanelBody({
  panel,
  windows,
  currency,
  preview = false,
}: {
  panel: DashboardPanel;
  windows: OverviewWindows | null;
  currency: string | null;
  preview?: boolean;
}) {
  const height = preview ? 88 : 200;
  const limit = preview ? 3 : 8;
  switch (panel.kind) {
    case "cost_report":
      return preview ? null : <CostDashboardPanel panel={panel} />;
    case "trend":
      return (
        <TrendBody
          panel={panel}
          windows={windows}
          currency={currency}
          height={height}
          preview={preview}
        />
      );
    case "figure":
      return <FigureBody panel={panel} windows={windows} currency={currency} preview={preview} />;
    case "by_printer":
      return <PrinterBody panel={panel} windows={windows} currency={currency} limit={limit} />;
    case "failure_causes":
      return (
        <FailureCausesByPrinter
          label={panelTitle(panel)}
          windows={windows}
          scope={panelScope(panel)}
          limit={limit}
          order={panel}
        />
      );
    case "summary":
      return (
        <OverviewSummary
          windows={windows}
          scope={panelScope(panel)}
          currency={currency}
          compact={preview}
        />
      );
    case "printers":
      return (
        <PrintersAgainstFleet
          windows={windows}
          scope={panelScope(panel)}
          currency={currency}
          compact={preview}
        />
      );
    case "materials":
      return <MaterialsBody panel={panel} windows={windows} limit={limit} />;
    case "catalog":
      return (
        <CatalogBody
          panel={panel}
          windows={windows}
          currency={currency}
          height={height}
          limit={limit}
          preview={preview}
        />
      );
  }
}
