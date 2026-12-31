import { EmptyState } from "@/components/ui/empty-state";
import { ChartLine } from "lucide-react";
import { useQueries, type UseQueryResult } from "@tanstack/react-query";
import { useEffect } from "react";

import { Reading } from "@/components/statistics/figure";
import { StatsPanel } from "@/components/statistics/stats-panel";
import { bucketFormatter, calendarBuckets } from "@/components/statistics/chart-format";
import { Held } from "@/components/statistics/held";
import {
  OUTCOMES,
  OutcomesChart,
  type OutcomeBucket,
} from "@/components/statistics/outcomes-chart";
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
import { formatMoney } from "@/lib/currency";
import { followAnalytics } from "@/lib/events";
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
function value(row: BusinessMetricRow, name: string) {
  const metric = row.values[name];
  if (!metric) return null;
  if ("value" in metric) return metric.value;
  return metric.denominator ? (100 * metric.numerator) / metric.denominator : null;
}

function rowsOf(result: UseQueryResult<Awaited<ReturnType<typeof getBusinessSeries>>>) {
  return result.data && "rows" in result.data ? result.data.rows : [];
}

function outcomeBuckets(rows: readonly BusinessMetricRow[], buckets: string[]): OutcomeBucket[] {
  const known = new Map(rows.map((row) => [row.keys.bucket, row]));
  return buckets.map((bucket) => {
    const row = known.get(bucket);
    const count = (name: string) => (row ? (value(row, name) ?? 0) : 0);
    return {
      bucket,
      completed: count("completed"),
      failed: count("failed"),
      cancelled: count("cancelled"),
    };
  });
}

function measurePoints(
  rows: readonly BusinessMetricRow[],
  buckets: string[],
  measure: string,
  empty: number | null = null,
): TrendPoint[] {
  const known = new Map(rows.map((row) => [row.keys.bucket, value(row, measure)]));
  const measured = [...known.values()].some((reading) => reading !== null);
  return buckets.map((day) => ({
    day,
    current: known.get(day) ?? (known.has(day) || !measured ? null : empty),
  }));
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
      <figure aria-label={uiText("stats.seriesOutcomes")} className="m-0 px-4 pt-2 pb-3">
        <OutcomesChart
          rows={rows}
          step={step}
          label={uiText("stats.seriesOutcomes")}
          height={280}
          formatBucket={formatBucket}
        />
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
      <div className="px-4 pt-2 pb-3">
        <TrendChart
          points={points}
          label={title}
          comparing={false}
          seriesLabel={title}
          formatValue={formatValue}
          formatBucket={bucketFormatter(step)}
          domain={domain}
          step={step}
          height={208}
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
  const recorded = responses.flatMap((result) => rowsOf(result).map((row) => row.keys.bucket));
  const buckets = calendarBuckets(span, step, currentLocale() === "en" ? 6 : 0, recorded);
  const outcomeRows = outcomeBuckets(rowsOf(outcomes), buckets);
  // Buckets with nothing recorded add nothing; a range with nothing recorded stays unknown.
  const sum = (points: TrendPoint[]) => {
    const known = points.flatMap((point) => (point.current === null ? [] : [point.current]));
    return known.length ? known.reduce((total, amount) => total + amount, 0) : null;
  };
  const completed = outcomeRows.reduce((total, row) => total + row.completed, 0);
  const decided = completed + outcomeRows.reduce((total, row) => total + row.failed, 0);
  const successPoints = measurePoints(rowsOf(success), buckets, "success_rate");
  const costPoints = measurePoints(rowsOf(cost), buckets, "total_cost");
  const filamentPoints = measurePoints(rowsOf(filament), buckets, "filament_kg", 0);
  const percent = (rate: number) => formatNumber(rate / 100, { style: "percent" });
  const money = (amount: number) =>
    currency === null
      ? formatNumber(amount, { maximumFractionDigits: 2 })
      : formatMoney(amount, currency);
  const kilograms = (amount: number) =>
    `${formatNumber(amount, { maximumFractionDigits: amount < 10 ? 2 : 1 })} kg`;
  const nullable = (amount: number | null, format: (amount: number) => string) =>
    amount === null ? null : format(amount);
  const ready = responses.some((result) => result.data && "rows" in result.data);
  const waiting = responses.some((result) => result.isLoading);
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
      <Held
        key={`${selectedPrinter}|${selectedMaterial}|${selectedCollection}`}
        waiting={waiting}
        placeholder={
          <div className="space-y-4">
            <Skeleton className="h-80" />
            <div className="grid gap-4 lg:grid-cols-3">
              <Skeleton className="h-64" />
              <Skeleton className="h-64" />
              <Skeleton className="h-64" />
            </div>
          </div>
        }
      >
        {() =>
          ready ? (
            <div className="space-y-4">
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
                  title={uiText("Filament cost")}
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
          ) : (
            <EmptyState
              icon={ChartLine}
              title={uiText("stats.seriesUnavailable")}
              className="rounded-lg border bg-card"
            />
          )
        }
      </Held>
    </section>
  );
}
