import { keepPreviousData, useQueries } from "@tanstack/react-query";
import { useEffect } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { Reading } from "@/components/statistics/figure";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { bucketFormatter, type BucketStyle } from "@/components/statistics/chart-format";
import { ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import { TrendChart } from "@/components/statistics/trend-chart";
import type { TrendPoint } from "@/components/statistics/chart-format";
import { OptionPicker } from "@/components/ui/option-picker";
import { RangeSegments } from "@/components/ui/range-segments";
import { Skeleton } from "@/components/ui/skeleton";
import {
  getBusinessSeries,
  type BusinessMetric,
  type BusinessMetricRow,
  type BusinessSeriesFilter,
} from "@/lib/api/analytics";
import { formatCurrency } from "@/lib/currency";
import { followAnalytics } from "@/lib/events";
import {
  CHART_BAR_CURSOR,
  CHART_COLUMN_GAP,
  CHART_COLUMN_MAX,
  CHART_GRID,
  CHART_MARGIN,
  CHART_STACK_GAP,
  CHART_TICK,
  OUTCOME_STYLE,
  valueAxisWidth,
  type Outcome,
} from "@/lib/chart-style";
import { formatNumber } from "@/lib/format";
import { currentLocale, uiText } from "@/lib/locale";
import { usePathname, useRouter, useSearchParams } from "@/lib/navigation";
import { useCollectionLookupById, usePrinters } from "@/lib/queries";
import { statsRangeDays, type StatsRange } from "@/lib/stats-range";
import { cn } from "@/lib/utils";
import type { PrintStatisticsRead } from "@/types";

const METRICS: readonly BusinessMetric[] = [
  "print_outcomes",
  "success_rate",
  "print_cost",
  "print_filament_kg",
];
const STEPS = ["day", "week", "month"] as const;
type Step = (typeof STEPS)[number];
/** Longer ranges than this read month by month unless a step is chosen. */
const DAILY_LIMIT_DAYS = 92;
const OUTCOMES = [
  { key: "completed", labelKey: "Completed", ...OUTCOME_STYLE.completed },
  { key: "failed", labelKey: "Failed", ...OUTCOME_STYLE.failed },
  { key: "cancelled", labelKey: "Cancelled", ...OUTCOME_STYLE.cancelled },
] as const satisfies readonly { key: Outcome; labelKey: string; fill: string; swatch: string }[];

function value(row: BusinessMetricRow, name: string) {
  const metric = row.values[name];
  if (!metric) return null;
  if ("value" in metric) return metric.value;
  return metric.denominator ? (100 * metric.numerator) / metric.denominator : null;
}

interface OutcomeBucket {
  bucket: string;
  completed: number;
  failed: number;
  cancelled: number;
}

function OutcomeTooltip({
  active,
  payload,
  label,
  formatBucket,
}: {
  active?: boolean;
  payload?: { payload: OutcomeBucket }[];
  label?: string;
  formatBucket: (bucket: string, style: BucketStyle) => string;
}) {
  const point = payload?.[0]?.payload;
  if (!active || !point || !label) return null;
  const decided = point.completed + point.failed;
  return (
    <ChartTooltipCard title={formatBucket(label, "long")}>
      {OUTCOMES.map(({ key, labelKey, fill }) => (
        <ChartTooltipRow
          key={key}
          bar
          color={fill}
          label={uiText(labelKey)}
          value={formatNumber(point[key])}
        />
      ))}
      {decided > 0 && (
        <div className="mt-1.5 flex justify-between gap-2 border-t pt-1.5 text-muted-foreground">
          <span>{uiText("stats.seriesSuccess")}</span>
          <span className="tabular-nums">
            {formatNumber(point.completed / decided, {
              style: "percent",
              maximumFractionDigits: 1,
            })}
          </span>
        </div>
      )}
    </ChartTooltipCard>
  );
}

function OutcomesPanel({ rows, step }: { rows: OutcomeBucket[]; step: Step }) {
  const formatBucket = bucketFormatter(step);
  const totals = Object.fromEntries(
    OUTCOMES.map(({ key }) => [key, rows.reduce((sum, row) => sum + row[key], 0)]),
  );
  return (
    <StatsPanel
      title={uiText("stats.seriesOutcomes")}
      status={
        <ul className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {OUTCOMES.map(({ key, labelKey, swatch }) => (
            <li key={key} className="flex items-center gap-1.5">
              <span aria-hidden className={cn("size-2 rounded-sm", swatch)} />
              {uiText(labelKey)}
              <span className="font-mono text-foreground tabular-nums">
                {formatNumber(totals[key] ?? 0)}
              </span>
            </li>
          ))}
        </ul>
      }
    >
      <figure aria-label={uiText("stats.seriesOutcomes")} className="m-0 p-4">
        <ResponsiveContainer width="100%" height={240}>
          <BarChart data={rows} margin={CHART_MARGIN} barGap={0} barCategoryGap={CHART_COLUMN_GAP}>
            <CartesianGrid {...CHART_GRID} />
            <XAxis
              dataKey="bucket"
              tickFormatter={(bucket: string) => formatBucket(bucket, "short")}
              tickLine={false}
              axisLine={false}
              minTickGap={32}
              tick={CHART_TICK}
            />
            <YAxis
              allowDecimals={false}
              width={valueAxisWidth(
                rows.map((row) => row.completed + row.failed + row.cancelled),
                (count) => formatNumber(count),
              )}
              tickLine={false}
              axisLine={false}
              tick={CHART_TICK}
            />
            <Tooltip
              isAnimationActive={false}
              cursor={CHART_BAR_CURSOR}
              content={<OutcomeTooltip formatBucket={formatBucket} />}
            />
            {OUTCOMES.map(({ key, labelKey, fill }) => (
              <Bar
                key={key}
                dataKey={key}
                name={uiText(labelKey)}
                stackId="outcomes"
                fill={fill}
                {...CHART_STACK_GAP}
                maxBarSize={CHART_COLUMN_MAX}
                isAnimationActive={false}
              />
            ))}
          </BarChart>
        </ResponsiveContainer>
      </figure>
    </StatsPanel>
  );
}

function MeasurePanel({
  title,
  summary,
  points,
  step,
  formatValue,
  domain,
}: {
  title: string;
  /** The whole range in one figure, such as its success rate or total cost; null when unknown. */
  summary: string | null;
  points: TrendPoint[];
  step: Step;
  formatValue: (value: number) => string;
  domain?: [number, number];
}) {
  return (
    <StatsPanel
      title={title}
      status={
        summary === null ? (
          <span className="font-mono text-sm text-muted-foreground">—</span>
        ) : (
          <span className="text-foreground">
            <Reading shown={summary} size="md" />
          </span>
        )
      }
    >
      <div className="p-4">
        <TrendChart
          points={points}
          label={title}
          comparing={false}
          seriesLabel={title}
          formatValue={formatValue}
          formatBucket={bucketFormatter(step)}
          domain={domain}
          step={step}
          height={180}
          allowDecimals
        />
      </div>
    </StatsPanel>
  );
}

/**
 * The page's range bucket by bucket, narrowed to one printer, material or
 * collection. The range comes from the Statistics time picker; the step and
 * the filters live in the URL beside it.
 */
export function StatisticsSeries({
  range,
  stats,
  currency = null,
}: {
  range: StatsRange;
  stats: PrintStatisticsRead | undefined;
  currency?: string | null;
}) {
  const params = useSearchParams();
  const pathname = usePathname();
  const router = useRouter();
  const span = statsRangeDays(range, new Date());
  const defaultStep: Step =
    span === null ||
    (span.through.getTime() - span.start.getTime()) / 86_400_000 >= DAILY_LIMIT_DAYS
      ? "month"
      : "day";
  const step: Step = STEPS.find((item) => item === params.get("step")) ?? defaultStep;
  const getFilters = (): BusinessSeriesFilter => {
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    const weekStart = currentLocale() === "en" ? 6 : 0;
    const filters: BusinessSeriesFilter = {
      step,
      timezone: tz,
      weekStart,
    };
    // The same whole local days as the overview, so both count the same prints.
    const days = statsRangeDays(range, new Date());
    if (days) {
      const end = new Date(days.through);
      end.setDate(end.getDate() + 1);
      filters.from = days.start.toISOString();
      filters.to = end.toISOString();
    }
    const printer = params.get("printer");
    const collection = params.get("collection");
    const material = params.get("material");
    if (printer) filters.printer = printer;
    if (collection) filters.collection = collection;
    if (material) filters.material = material;
    return filters;
  };
  const [outcomes, success, cost, filament] = useQueries({
    queries: METRICS.map((metric) => ({
      queryKey: ["business-analytics-series", metric, params.toString(), currentLocale()],
      queryFn: ({ signal }: { signal: AbortSignal }) =>
        getBusinessSeries(metric, getFilters(), signal),
      placeholderData: keepPreviousData,
      staleTime: 30_000,
      refetchOnWindowFocus: false,
    })),
  });
  const refetchers = [outcomes.refetch, success.refetch, cost.refetch, filament.refetch];
  const [refreshOutcomes, refreshSuccess, refreshCost, refreshFilament] = refetchers;
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const unsubscribe = followAnalytics(() => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        for (const refresh of [refreshOutcomes, refreshSuccess, refreshCost, refreshFilament])
          void refresh({ cancelRefetch: false });
      }, 2000);
    });
    return () => {
      clearTimeout(timer);
      unsubscribe();
    };
  }, [refreshOutcomes, refreshSuccess, refreshCost, refreshFilament]);

  function update(key: string, nextValue: string) {
    const next = new URLSearchParams(params);
    if (nextValue) next.set(key, nextValue);
    else next.delete(key);
    router.replace(`${pathname}?${next}`, { resetScroll: false });
  }
  const selectedPrinter = params.get("printer") ?? "";
  const selectedMaterial = params.get("material") ?? "";
  const selectedCollection = params.get("collection") ?? "";
  // The pickers list what printed in the range; a chosen one outside it is still named.
  const printerOptions = (stats?.top_printers ?? []).flatMap((item) =>
    item.printer_id === null ? [] : [{ value: String(item.printer_id), label: item.name }],
  );
  const collectionOptions = (stats?.top_collections ?? []).flatMap((item) =>
    item.collection_id === null ? [] : [{ value: String(item.collection_id), label: item.name }],
  );
  const printerMissing =
    selectedPrinter !== "" && !printerOptions.some((item) => item.value === selectedPrinter);
  const collectionMissing =
    selectedCollection !== "" &&
    !collectionOptions.some((item) => item.value === selectedCollection);
  const printers = usePrinters({ enabled: printerMissing });
  const missingCollection = useCollectionLookupById(
    collectionMissing ? Number(selectedCollection) : null,
  );
  const printerName = printers.data?.find((item) => String(item.id) === selectedPrinter)?.name;
  if (printerMissing && printerName)
    printerOptions.push({ value: selectedPrinter, label: printerName });
  const collectionName = missingCollection.data?.collection.name;
  if (collectionMissing && collectionName)
    collectionOptions.push({ value: selectedCollection, label: collectionName });
  const materials = [
    ...new Set(
      stats?.top_filaments.flatMap((item) => (item.material_type ? [item.material_type] : [])) ??
        [],
    ),
  ];
  if (selectedMaterial && !materials.includes(selectedMaterial)) materials.push(selectedMaterial);
  const filters = [
    {
      key: "printer",
      labelKey: "Printer",
      allKey: "stats.seriesAllPrinters",
      selected: selectedPrinter,
      options: printerOptions,
    },
    {
      key: "material",
      labelKey: "Material",
      allKey: "stats.seriesAllMaterials",
      selected: selectedMaterial,
      options: materials.map((text) => ({ value: text, label: text })),
    },
    {
      key: "collection",
      labelKey: "Collection",
      allKey: "stats.seriesAllCollections",
      selected: selectedCollection,
      options: collectionOptions,
    },
  ] as const;
  const responses = [outcomes, success, cost, filament];
  const rowsFrom = (result: typeof outcomes) =>
    result.data && "rows" in result.data ? result.data.rows : [];
  const outcomeRows: OutcomeBucket[] = rowsFrom(outcomes).map((row) => ({
    bucket: row.keys.bucket,
    completed: value(row, "completed") ?? 0,
    failed: value(row, "failed") ?? 0,
    cancelled: value(row, "cancelled") ?? 0,
  }));
  const pointsOf = (result: typeof outcomes, measure: string): TrendPoint[] =>
    rowsFrom(result).map((row) => ({ day: row.keys.bucket, current: value(row, measure) }));
  // Buckets with nothing recorded add nothing; a range with nothing recorded stays unknown.
  const sum = (points: TrendPoint[]) => {
    const known = points.flatMap((point) => (point.current === null ? [] : [point.current]));
    return known.length ? known.reduce((total, amount) => total + amount, 0) : null;
  };
  const completed = outcomeRows.reduce((total, row) => total + row.completed, 0);
  const decided = completed + outcomeRows.reduce((total, row) => total + row.failed, 0);
  const successPoints = pointsOf(success, "success_rate");
  const costPoints = pointsOf(cost, "total_cost");
  const filamentPoints = pointsOf(filament, "filament_kg");
  const percent = (rate: number) => formatNumber(rate / 100, { style: "percent" });
  const money = (amount: number) =>
    currency === null
      ? formatNumber(amount, { maximumFractionDigits: 2 })
      : formatCurrency(amount, currency);
  const kilograms = (amount: number) =>
    `${formatNumber(amount, { maximumFractionDigits: amount < 10 ? 2 : 1 })} kg`;
  const nullable = (amount: number | null, format: (amount: number) => string) =>
    amount === null ? null : format(amount);
  const ready = responses.some((result) => result.data && "rows" in result.data);
  return (
    <section aria-label={uiText("stats.series")} className="space-y-4">
      <div className="flex flex-wrap items-end gap-x-4 gap-y-3">
        <div className="space-y-1">
          <p className="text-sm font-medium">{uiText("Step")}</p>
          <div className="flex h-9 items-center">
            <RangeSegments
              label={uiText("Step")}
              value={step}
              options={[
                { value: "day", label: uiText("stats.seriesDay") },
                { value: "week", label: uiText("stats.seriesWeek") },
                { value: "month", label: uiText("stats.seriesMonth") },
              ]}
              onChange={(next) => update("step", next)}
            />
          </div>
        </div>
        <span aria-hidden className="hidden h-9 border-l sm:block" />
        {filters.map(({ key, labelKey, allKey, selected, options }) => (
          <div key={key} className="w-52">
            <OptionPicker
              label={uiText(labelKey)}
              options={[{ value: "", label: uiText(allKey) }, ...options]}
              value={selected}
              onChange={(next) => update(key, next)}
            />
          </div>
        ))}
      </div>
      {!ready && responses.some((result) => result.isLoading) && (
        <div className="space-y-4">
          <Skeleton className="h-72" />
          <div className="grid gap-4 lg:grid-cols-3">
            <Skeleton className="h-56" />
            <Skeleton className="h-56" />
            <Skeleton className="h-56" />
          </div>
        </div>
      )}
      {!ready && responses.every((result) => !result.isFetching) && (
        <p className="rounded-lg border bg-card px-4 py-6 text-sm text-muted-foreground">
          {uiText("stats.seriesUnavailable")}
        </p>
      )}
      {ready && (
        <div
          className={cn("space-y-4", responses.some((result) => result.isFetching) && "opacity-60")}
        >
          <OutcomesPanel rows={outcomeRows} step={step} />
          <div className="grid gap-4 lg:grid-cols-3">
            <MeasurePanel
              title={uiText("stats.seriesSuccess")}
              summary={decided ? percent((100 * completed) / decided) : "—"}
              points={successPoints}
              step={step}
              formatValue={percent}
              domain={[0, 100]}
            />
            <MeasurePanel
              title={uiText("Cost")}
              summary={nullable(sum(costPoints), money)}
              points={costPoints}
              step={step}
              formatValue={money}
            />
            <MeasurePanel
              title={uiText("Filament")}
              summary={nullable(sum(filamentPoints), kilograms)}
              points={filamentPoints}
              step={step}
              formatValue={kilograms}
            />
          </div>
        </div>
      )}
    </section>
  );
}
