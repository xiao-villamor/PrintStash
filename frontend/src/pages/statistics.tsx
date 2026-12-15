import { ApiError } from "@/lib/errors";
import { useAuth } from "@/lib/auth-context";
import { formatNumber } from "@/lib/format";
import { currentLocale } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { useUiLocale } from "@/lib/i18n";
import { useCallback, useId, useState } from "react";
import { Link } from "@/lib/link";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { BarChart3, Settings2 } from "lucide-react";

import { CostWorkspace } from "@/features/printers/cost-workspace";
import { PrintInsights } from "@/components/print-insights";
import { StatisticsSeries } from "@/components/statistics-series";
import { CatalogRankings } from "@/components/statistics/catalog-rankings";
import { RankingTable } from "@/components/statistics/ranking-table";
import { StatisticsDashboards } from "@/components/statistics/statistics-dashboards";
import { OverviewDashboard } from "@/components/statistics/overview-dashboard";
import { useSearchParams, useRouter, usePathname } from "@/lib/navigation";
import { PrinterPrintHistory } from "@/components/printer-print-history";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ChartFill, ChartTooltipCard, ChartTooltipRow } from "@/components/ui/chart";
import {
  activeDot,
  CHART_BAR_CURSOR,
  CHART_COLUMN_MAX,
  CHART_COLUMN_RADIUS,
  CHART_GRID,
  CHART_LINE_CURSOR,
  CHART_MARGIN,
  OUTCOME_STYLE,
  CHART_STROKE_WIDTH,
  CHART_TICK,
  chartId,
} from "@/lib/chart-style";
import { PageContainer } from "@/components/ui/page-container";
import { PageHeader } from "@/components/ui/page-header";
import { ErrorState } from "@/components/ui/error-state";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { TabBar } from "@/components/ui/tabs";
import { inputClasses } from "@/components/ui/input";
import { DropdownMenu } from "@/components/ui/dropdown-menu";
import { usePrintStatistics, useVaultConfig } from "@/lib/queries";
import type { StatsPeriod } from "@/lib/api";
import { formatDuration } from "@/lib/format";
import { formatCurrency } from "@/lib/currency";
import { useI18n } from "@/lib/i18n";
import { translateUiText } from "@/lib/locale";
import type { CollectionStatRead, FilamentStatRead, PrintStatisticsRead } from "@/types";

const PERIODS: { value: StatsPeriod; label: string }[] = [
  {
    value: "7d",
    get label() {
      return uiText("7 days");
    },
  },
  {
    value: "30d",
    get label() {
      return uiText("30 days");
    },
  },
  {
    value: "90d",
    get label() {
      return uiText("90 days");
    },
  },
  {
    value: "1y",
    get label() {
      return uiText("1 year");
    },
  },
  {
    value: "all",
    get label() {
      return uiText("All time");
    },
  },
];

const METRICS = [
  {
    id: "cost",
    get label() {
      return uiText("Cost");
    },
  },
  {
    id: "filament",
    get label() {
      return uiText("Filament");
    },
  },
  {
    id: "prints",
    get label() {
      return uiText("Prints");
    },
  },
] as const;
type Metric = (typeof METRICS)[number]["id"];

const CHART_TYPES = [
  {
    id: "area",
    get label() {
      return uiText("Area");
    },
  },
  {
    id: "line",
    get label() {
      return uiText("Line");
    },
  },
  {
    id: "bar",
    get label() {
      return uiText("Bar");
    },
  },
] as const;
type ChartType = (typeof CHART_TYPES)[number]["id"];

const ACCENT = "var(--chart-1)";

/** SVG presentation attributes recharts draws the tooltip cursor with. */
type ChartCursor = typeof CHART_BAR_CURSOR | typeof CHART_LINE_CURSOR;

/** A bucket's label: a day, or a month for monthly buckets. */
function bucketLabel(value: string, style: "short" | "long") {
  const monthly = value.length === 7;
  return new Intl.DateTimeFormat(currentLocale(), {
    month: style === "long" && monthly ? "long" : "short",
    ...(monthly
      ? { year: "numeric" }
      : { day: "numeric", ...(style === "long" && { weekday: "short", year: "numeric" }) }),
  }).format(new Date(`${monthly ? `${value}-01` : value}T00:00:00`));
}

function ChartTooltip({
  active,
  payload,
  label,
  valueLabel,
  formatValue,
  bar,
}: {
  active?: boolean;
  payload?: { value?: number | string }[];
  label?: string | number;
  valueLabel: string;
  formatValue?: (v: number) => string;
  bar: boolean;
}) {
  useUiLocale();
  const { locale } = useI18n();
  if (!active || !payload || payload.length === 0) return null;
  const raw = payload[0]?.value;
  const text = formatValue && raw != null ? formatValue(Number(raw)) : String(raw ?? "");
  return (
    <ChartTooltipCard title={label == null ? null : bucketLabel(String(label), "long")}>
      <ChartTooltipRow
        bar={bar}
        color={ACCENT}
        label={translateUiText(locale, valueLabel)}
        value={text}
      />
    </ChartTooltipCard>
  );
}

function formatFilament(grams: number | null | undefined): string {
  if (grams == null) return "—";
  if (grams >= 1000)
    return `${formatNumber(grams / 1000, { minimumFractionDigits: 2, maximumFractionDigits: 2 })} kg`;
  return `${Math.round(grams)} g`;
}

function Segmented<T extends string>({
  options,
  value,
  onChange,
}: {
  options: readonly { id: T; label: string }[];
  value: T;
  onChange: (v: T) => void;
}) {
  useUiLocale();
  const { locale } = useI18n();
  return (
    <div className="inline-flex shrink-0 rounded-md border border-border bg-card p-0.5">
      {options.map((opt) => (
        <button
          key={opt.id}
          type="button"
          onClick={() => onChange(opt.id)}
          aria-pressed={value === opt.id}
          className={`rounded px-2.5 py-1 text-xs font-medium transition-[color,background-color,transform] duration-press active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset ${
            value === opt.id
              ? "bg-accent text-accent-foreground"
              : "text-muted-foreground hover:bg-muted hover:text-foreground"
          }`}
        >
          {translateUiText(locale, opt.label)}
        </button>
      ))}
    </div>
  );
}

function MetricCard({ label, value }: { label: string; value: string }) {
  useUiLocale();
  const { locale } = useI18n();
  return (
    <div className="min-w-0 bg-card p-4">
      <div className="text-xs text-muted-foreground">{translateUiText(locale, label)}</div>
      <div className="mt-1 break-words text-xl font-semibold tabular-nums text-foreground">
        {value}
      </div>
    </div>
  );
}

function PeriodSelector({
  period,
  onChange,
}: {
  period: StatsPeriod;
  onChange: (period: StatsPeriod) => void;
}) {
  const { t } = useI18n();
  return (
    <label className="inline-flex items-center gap-2 whitespace-nowrap text-xs text-foreground">
      {t("Period")}
      <select
        value={period}
        onChange={(event) => {
          const selected = PERIODS.find((option) => option.value === event.target.value);
          if (selected) onChange(selected.value);
        }}
        className={`${inputClasses} h-9 w-auto`}
      >
        {PERIODS.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
    </label>
  );
}

function filamentLabel(f: Pick<FilamentStatRead, "material_type" | "material_brand">): string {
  if (f.material_type && f.material_brand) return `${f.material_brand} ${f.material_type}`;
  return f.material_type || f.material_brand || uiText("Unknown");
}

type RankingId = "collections" | "filaments" | "models" | "printers";
const PANEL_IDS = ["outcomes", "failures", "coverage", "printer-filaments"] as const;
type PanelId = (typeof PANEL_IDS)[number];
type WidgetId = RankingId | PanelId;
const WIDGETS: { id: WidgetId; label: string }[] = [
  {
    id: "models",
    get label() {
      return uiText("Most printed models");
    },
  },
  {
    id: "printers",
    get label() {
      return uiText("Printer workload");
    },
  },
  {
    id: "filaments",
    get label() {
      return uiText("Filament usage");
    },
  },
  {
    id: "collections",
    get label() {
      return uiText("Top collections");
    },
  },
  {
    id: "outcomes",
    get label() {
      return uiText("Print outcomes");
    },
  },
  {
    id: "failures",
    get label() {
      return uiText("Failures by printer");
    },
  },
  {
    id: "coverage",
    get label() {
      return uiText("Print data coverage");
    },
  },
  {
    id: "printer-filaments",
    get label() {
      return uiText("Filament by printer");
    },
  },
];
const ALL_WIDGET_IDS: readonly WidgetId[] = WIDGETS.map((widget) => widget.id);
const DEFAULT_WIDGETS: readonly RankingId[] = ["models", "printers", "filaments", "collections"];
const WIDGET_PREFERENCE_KEY = "printstash:statistics-widgets";

/**
 * Parses the saved widget preference into the set of widgets to show.
 *
 * The stored value is whatever a previous build wrote, so it is treated as
 * untrusted: anything that is not a JSON array of ids we still ship is
 * discarded and the default ranking panels are shown, which is also the first-visit default.
 */
function loadVisibleWidgets(): Set<WidgetId> {
  const saved = window.localStorage.getItem(WIDGET_PREFERENCE_KEY);
  if (saved === null) return new Set(DEFAULT_WIDGETS);
  try {
    const parsed: unknown = JSON.parse(saved);
    if (!Array.isArray(parsed)) return new Set(DEFAULT_WIDGETS);
    return new Set(ALL_WIDGET_IDS.filter((id) => parsed.includes(id)));
  } catch {
    return new Set(DEFAULT_WIDGETS);
  }
}

function TimeSeriesCard({
  stats,
  currency,
}: {
  stats: PrintStatisticsRead;
  currency: string | null;
}) {
  useUiLocale();
  const { locale, t } = useI18n();
  const [metric, setMetric] = useState<Metric>("prints");
  const [chartType, setChartType] = useState<ChartType>("bar");

  const data = stats.cost_over_time.map((b) => ({
    bucket: b.bucket,
    value:
      metric === "cost"
        ? (b.cost ?? 0)
        : metric === "filament"
          ? (b.filament_g ?? 0)
          : b.print_count,
  }));

  const metricLabel = METRICS.find((m) => m.id === metric)!.label;
  const localizedMetricLabel = translateUiText(locale, metricLabel);
  const formatValue = (v: number) =>
    metric === "cost"
      ? currency === null
        ? t("stats.costUnavailable")
        : formatCurrency(v, currency)
      : metric === "filament"
        ? formatFilament(v)
        : String(Math.round(v));

  const fillId = chartId("metric", useId());
  const grid = <CartesianGrid {...CHART_GRID} />;
  const xAxis = (
    <XAxis
      dataKey="bucket"
      tickLine={false}
      axisLine={false}
      tickMargin={10}
      tick={CHART_TICK}
      tickFormatter={(value: string) => bucketLabel(value, "short")}
    />
  );
  const yAxis = (
    <YAxis
      tickLine={false}
      axisLine={false}
      tickMargin={8}
      width={56}
      allowDecimals={metric !== "prints"}
      tick={CHART_TICK}
      tickFormatter={(v) => formatValue(Number(v))}
    />
  );
  const tooltip = (cursor: ChartCursor) => (
    <Tooltip
      isAnimationActive={false}
      content={
        <ChartTooltip
          valueLabel={localizedMetricLabel}
          formatValue={formatValue}
          bar={cursor === CHART_BAR_CURSOR}
        />
      }
      cursor={cursor}
    />
  );

  return (
    <Card className="min-w-0 overflow-hidden">
      <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3 space-y-0 border-b p-4">
        <CardTitle className="text-sm font-semibold">
          {metric === "prints"
            ? t("Completed jobs in selected period")
            : uiText("{metric} over time", { metric: localizedMetricLabel })}
        </CardTitle>
        <div className="flex flex-wrap items-center gap-3">
          <label className="inline-flex items-center gap-2 text-xs text-foreground">
            {t("Metric")}
            <select
              value={metric}
              onChange={(event) => {
                const selected = METRICS.find((option) => option.id === event.target.value);
                if (selected) setMetric(selected.id);
              }}
              className={`${inputClasses} h-9 w-auto`}
            >
              {METRICS.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <Segmented options={CHART_TYPES} value={chartType} onChange={setChartType} />
        </div>
      </CardHeader>
      <CardContent className="px-3 pb-3 pt-4 sm:px-4">
        {metric === "cost" && currency === null ? (
          <p role="status" className="py-12 text-center text-sm text-muted-foreground">
            {t("stats.costUnavailable")}
          </p>
        ) : (
          <ResponsiveContainer width="100%" height={280}>
            {chartType === "area" ? (
              <AreaChart data={data} margin={CHART_MARGIN}>
                <ChartFill id={fillId} color={ACCENT} />
                {grid}
                {xAxis}
                {yAxis}
                {tooltip(CHART_LINE_CURSOR)}
                <Area
                  isAnimationActive={false}
                  type="monotone"
                  dataKey="value"
                  stroke={ACCENT}
                  strokeWidth={CHART_STROKE_WIDTH}
                  fill={`url(#${fillId})`}
                  activeDot={activeDot(ACCENT)}
                />
              </AreaChart>
            ) : chartType === "line" ? (
              <LineChart data={data} margin={CHART_MARGIN}>
                {grid}
                {xAxis}
                {yAxis}
                {tooltip(CHART_LINE_CURSOR)}
                <Line
                  isAnimationActive={false}
                  type="monotone"
                  dataKey="value"
                  stroke={ACCENT}
                  strokeWidth={CHART_STROKE_WIDTH}
                  dot={false}
                  activeDot={activeDot(ACCENT)}
                />
              </LineChart>
            ) : (
              <BarChart data={data} margin={CHART_MARGIN}>
                {grid}
                {xAxis}
                {yAxis}
                {tooltip(CHART_BAR_CURSOR)}
                <Bar
                  dataKey="value"
                  fill={ACCENT}
                  radius={CHART_COLUMN_RADIUS}
                  maxBarSize={CHART_COLUMN_MAX}
                  isAnimationActive={false}
                />
              </BarChart>
            )}
          </ResponsiveContainer>
        )}
      </CardContent>
    </Card>
  );
}

function OutcomePanels({ stats, visible }: { stats: PrintStatisticsRead; visible: Set<WidgetId> }) {
  const { failed, cancelled } = stats.outcomes;
  const completed = stats.total_prints;
  const decided = completed + failed;
  const settled = decided + cancelled;
  const coverage = stats.data_coverage;
  const outcomes = [
    { label: uiText("Completed"), count: completed, color: OUTCOME_STYLE.completed.swatch },
    { label: uiText("Failed"), count: failed, color: OUTCOME_STYLE.failed.swatch },
    { label: uiText("Cancelled"), count: cancelled, color: OUTCOME_STYLE.cancelled.swatch },
  ];
  const sources = [
    [uiText("Recorded print time"), coverage.recorded_time],
    [uiText("Slicer time estimate"), coverage.slicer_time],
    [uiText("Recorded filament weight"), coverage.recorded_filament],
    [uiText("Slicer filament estimate"), coverage.slicer_filament],
    [uiText("Known filament cost"), coverage.known_cost],
  ] as const;
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      {visible.has("outcomes") && (
        <Card className="min-w-0">
          <CardHeader className="border-b p-4">
            <CardTitle className="text-sm">{uiText("Print outcomes")}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 p-4">
            <dl className="grid grid-cols-2 gap-3">
              <div>
                <dt className="text-xs text-muted-foreground">{uiText("Success rate")}</dt>
                <dd className="text-2xl font-semibold tabular-nums">
                  {decided > 0
                    ? formatNumber(completed / decided, {
                        style: "percent",
                        maximumFractionDigits: 1,
                      })
                    : "—"}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-muted-foreground">{uiText("Finished jobs")}</dt>
                <dd className="text-2xl font-semibold tabular-nums">{formatNumber(settled)}</dd>
              </div>
            </dl>
            <div className="flex h-2 overflow-hidden bg-muted" aria-hidden="true">
              {outcomes
                .filter(({ count }) => count > 0)
                .map(({ label, color, count }) => (
                  <div key={label} className={color} style={{ flex: count }} />
                ))}
            </div>
            <dl className="grid grid-cols-3 gap-2 text-xs">
              {outcomes.map(({ label, color, count }) => (
                <div key={label} className="min-w-0">
                  <dt className="flex items-center gap-1.5 break-words text-muted-foreground">
                    <span className={`size-2 shrink-0 ${color}`} aria-hidden="true" />
                    {label}
                  </dt>
                  <dd className="mt-1 font-mono tabular-nums">{formatNumber(count)}</dd>
                </div>
              ))}
            </dl>
            <p className="text-xs text-muted-foreground">
              {uiText("Success rate uses completed and failed jobs.")}
            </p>
          </CardContent>
        </Card>
      )}
      {visible.has("failures") && (
        <RankingTable
          title={uiText("Failures by printer")}
          nameLabel={uiText("Printer")}
          measureLabel={uiText("Failed jobs")}
          formatMeasure={formatNumber}
          columns={[uiText("Completed")]}
          rows={stats.printer_failures.map((printer) => ({
            key: `${printer.printer_id ?? "manual"}`,
            name: printer.name ?? uiText("Unassigned / manual"),
            label: printer.name ?? uiText("Unassigned / manual"),
            measure: printer.failed,
            cells: [{ shown: formatNumber(printer.completed), value: printer.completed }],
          }))}
        />
      )}
      {visible.has("coverage") && (
        <Card className="min-w-0">
          <CardHeader className="border-b p-4">
            <CardTitle className="text-sm">{uiText("Print data coverage")}</CardTitle>
          </CardHeader>
          <CardContent className="p-4">
            <dl className="grid gap-3 text-xs">
              {sources.map(([label, count]) => (
                <div key={label} className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2">
                  <dt>{label}</dt>
                  <dd className="font-mono tabular-nums">
                    {uiText("{known} of {total}", {
                      known: formatNumber(count),
                      total: formatNumber(completed),
                    })}
                  </dd>
                  <dd aria-hidden="true" className="col-span-2 h-1.5 overflow-hidden bg-muted">
                    <span
                      className="block h-full origin-left bg-chart-cyan rtl:origin-right"
                      style={{ transform: `scaleX(${completed > 0 ? count / completed : 0})` }}
                    />
                  </dd>
                </div>
              ))}
            </dl>
          </CardContent>
        </Card>
      )}
      {visible.has("printer-filaments") && (
        <RankingTable
          title={uiText("Filament by printer")}
          nameLabel={uiText("Material")}
          measureLabel={uiText("Filament weight")}
          formatMeasure={formatFilament}
          columns={[uiText("Prints")]}
          rows={stats.printer_filaments.map((row) => ({
            key: `${row.printer_id ?? "manual"}:${row.material_type ?? ""}:${row.material_brand ?? ""}`,
            name: filamentLabel(row),
            label: filamentLabel(row),
            detail: row.printer_name ?? uiText("Unassigned / manual"),
            measure: row.total_g,
            cells: [{ shown: formatNumber(row.print_count), value: row.print_count }],
          }))}
        />
      )}
    </div>
  );
}

function StatsContent({
  stats,
  currency,
  visibleWidgets,
  section,
}: {
  stats: PrintStatisticsRead;
  currency: string | null;
  visibleWidgets: Set<WidgetId>;
  section: "overview" | "rankings";
}) {
  useUiLocale();
  const { locale, t } = useI18n();
  const panels =
    section === "overview" && PANEL_IDS.some((id) => visibleWidgets.has(id)) ? (
      <OutcomePanels stats={stats} visible={visibleWidgets} />
    ) : null;
  if (stats.total_prints === 0) {
    return (
      <div className="space-y-4">
        {panels}
        <Card className="animate-panel-in">
          <CardContent className="flex flex-col items-center justify-center gap-2 py-16 text-center">
            <BarChart3 className="h-8 w-8 text-muted-foreground" />
            <p className="text-sm text-muted-foreground">
              {translateUiText(locale, "No completed prints in this period.")}
            </p>
            <p className="max-w-md text-sm text-muted-foreground">
              {translateUiText(
                locale,
                "Material and time totals use completed jobs. Review the selected period or manage your printers.",
              )}
            </p>
            <Button variant="outline" className="mt-2" asChild>
              <Link href="/printers">{translateUiText(locale, "Manage printers")}</Link>
            </Button>
          </CardContent>
        </Card>
      </div>
    );
  }

  const periodDays = stats.start_at
    ? Math.max(
        1,
        (new Date(stats.end_at).getTime() - new Date(stats.start_at).getTime()) / 86400000,
      )
    : Math.max(1, stats.cost_over_time.length);
  const weeklyFilament =
    stats.total_filament_g == null ? null : (stats.total_filament_g / periodDays) * 7;
  const money = (value: number | null | undefined) =>
    value == null || currency === null ? "—" : formatCurrency(value, currency);
  const prints = (value: number) => formatNumber(value);

  const rankingCards = [
    {
      id: "models",
      card: (
        <RankingTable
          title={uiText("Most printed models")}
          nameLabel={uiText("Model")}
          measureLabel={uiText("Prints")}
          formatMeasure={prints}
          columns={[uiText("Filament")]}
          rows={stats.top_models.map((model) => ({
            key: String(model.model_id),
            name: (
              <Link href={`/models/${model.model_id}`} className="hover:underline">
                {model.name}
              </Link>
            ),
            label: model.name,
            measure: model.print_count,
            cells: [{ shown: formatFilament(model.total_g), value: model.total_g ?? null }],
          }))}
        />
      ),
    },
    {
      id: "printers",
      card: (
        <RankingTable
          title={uiText("Printer workload")}
          nameLabel={uiText("Printer")}
          measureLabel={uiText("Print time")}
          formatMeasure={formatDuration}
          columns={[uiText("Prints")]}
          rows={stats.top_printers.map((printer) => ({
            key: `${printer.printer_id ?? "removed"}:${printer.name}`,
            name:
              printer.printer_id === null ? (
                printer.name
              ) : (
                <Link href={`/printers/${printer.printer_id}`} className="hover:underline">
                  {printer.name}
                </Link>
              ),
            label: printer.name,
            measure: printer.print_time_s,
            cells: [{ shown: prints(printer.print_count), value: printer.print_count }],
          }))}
        />
      ),
    },
    {
      id: "filaments",
      card: (
        <RankingTable
          title={uiText("Filament usage")}
          nameLabel={uiText("Material")}
          measureLabel={uiText("Filament weight")}
          formatMeasure={formatFilament}
          columns={[uiText("Prints"), uiText("Cost")]}
          rows={stats.top_filaments.map((filament: FilamentStatRead) => ({
            key: `${filament.material_type ?? ""}:${filament.material_brand ?? ""}`,
            name: filament.material_type ?? uiText("Unknown"),
            detail: filament.material_brand,
            label: filament.material_type ?? uiText("Unknown"),
            measure: filament.total_g ?? 0,
            cells: [
              { shown: prints(filament.print_count), value: filament.print_count },
              { shown: money(filament.total_cost), value: filament.total_cost ?? null },
            ],
          }))}
        />
      ),
    },
    {
      id: "collections",
      card: (
        <RankingTable
          title={uiText("Top collections")}
          nameLabel={uiText("Collection")}
          measureLabel={uiText("Prints")}
          formatMeasure={prints}
          columns={[uiText("Cost")]}
          rows={stats.top_collections.map((collection: CollectionStatRead) => ({
            key: `${collection.collection_id ?? "unfiled"}:${collection.name}`,
            name: collection.name,
            detail: collection.path,
            label: collection.name,
            measure: collection.print_count,
            cells: [{ shown: money(collection.total_cost), value: collection.total_cost ?? null }],
          }))}
        />
      ),
    },
  ] satisfies { id: RankingId; card: React.ReactNode }[];
  const rankings = rankingCards.filter(({ id }) => visibleWidgets.has(id));
  const [previewRanking, ...remainingRankings] = rankings;

  return (
    <div className="space-y-6 animate-panel-in">
      <div hidden={section !== "overview"} className="space-y-4">
        <div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border bg-border sm:grid-cols-3 2xl:grid-cols-6">
          <MetricCard
            label={uiText("Total cost")}
            value={
              currency === null
                ? t("stats.costUnavailable")
                : formatCurrency(stats.total_cost, currency)
            }
          />
          <MetricCard
            label={uiText("Print time")}
            value={formatDuration(stats.total_print_time_s)}
          />
          <MetricCard
            label={uiText("Filament used")}
            value={formatFilament(stats.total_filament_g)}
          />
          <MetricCard label={uiText("Completed prints")} value={formatNumber(stats.total_prints)} />
          <MetricCard label={uiText("Avg / print")} value={formatFilament(stats.avg_filament_g)} />
          <MetricCard label={uiText("7-day forecast")} value={formatFilament(weeklyFilament)} />
        </div>

        <p className="text-xs text-muted-foreground">
          {translateUiText(locale, "7-day forecast uses selected period’s daily filament average.")}
        </p>

        <div
          className={
            previewRanking ? "grid gap-4 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]" : undefined
          }
        >
          <TimeSeriesCard stats={stats} currency={currency} />
          {section === "overview" && previewRanking?.card}
        </div>
      </div>

      {panels}
      <div
        className={
          section === "rankings"
            ? "grid gap-4 lg:grid-cols-2"
            : "grid gap-4 lg:grid-cols-2 2xl:grid-cols-3"
        }
      >
        {(section === "rankings" ? rankings : remainingRankings).map(({ id, card }) => (
          <div key={id} className="min-w-0">
            {card}
          </div>
        ))}
      </div>
    </div>
  );
}

export default function StatisticsPage() {
  useUiLocale();
  const { locale, t } = useI18n();
  const { user } = useAuth();
  const [period, setPeriod] = useState<StatsPeriod>("30d");
  const params = useSearchParams();
  const router = useRouter();
  const pathname = usePathname();
  const [legacySection, setLegacySection] = useState<"overview" | "rankings" | "printer-history">(
    "overview",
  );
  // Panel customization belongs to the legacy overview, shown without analytics.
  const [overviewFallback, setOverviewFallback] = useState(false);
  const [rankingsFallback, setRankingsFallback] = useState(false);
  const urlTab = params.get("tab");
  const section =
    (urlTab === "costs" && user?.is_superuser) ||
    urlTab === "series" ||
    ((urlTab === "insights" || urlTab === "dashboards") && user)
      ? urlTab
      : legacySection;
  // The overview reads the analytics catalog and reports its own loading and errors.
  const showReports =
    (section === "rankings" && rankingsFallback) || (section === "overview" && overviewFallback);
  function setSection(next: typeof section) {
    const target = new URLSearchParams(params);
    target.delete("dashboard");
    target.delete("view");
    if (next === "costs" || next === "series" || next === "insights" || next === "dashboards")
      target.set("tab", next);
    else {
      target.delete("tab");
      setLegacySection(next);
    }
    router.replace(target.size ? `${pathname}?${target}` : pathname, { resetScroll: false });
  }
  const [customizeOpen, setCustomizeOpen] = useState(false);
  const focusFirstWidget = useCallback((button: HTMLButtonElement | null) => {
    button?.focus({ preventScroll: true });
  }, []);
  const [visibleWidgets, setVisibleWidgets] = useState<Set<WidgetId>>(loadVisibleWidgets);
  const { data, error, isLoading, isError, refetch } = usePrintStatistics(period);
  const denied = error instanceof ApiError && [401, 403, 404].includes(error.status);
  const config = useVaultConfig({ enabled: !!user?.is_superuser, retry: false });
  const currency = config.isError ? null : (config.data?.currency ?? null);

  function toggleWidget(id: WidgetId) {
    setVisibleWidgets((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      window.localStorage.setItem(WIDGET_PREFERENCE_KEY, JSON.stringify([...next]));
      return next;
    });
  }

  return (
    <PageContainer>
      <PageHeader
        title={translateUiText(locale, "Statistics")}
        description={translateUiText(
          locale,
          "Cost, filament and print activity from completed jobs",
        )}
        actions={
          <div className="flex flex-wrap items-center gap-3">
            {section !== "insights" && section !== "series" && section !== "costs" && (
              <PeriodSelector period={period} onChange={setPeriod} />
            )}
            {showReports && (
              <DropdownMenu
                portal
                open={customizeOpen}
                onOpenChange={setCustomizeOpen}
                role="dialog"
                aria-label={uiText("Visible statistics panels")}
                trigger={
                  <Button
                    data-menu-trigger
                    variant="outline"
                    size="xs"
                    aria-haspopup="dialog"
                    aria-expanded={customizeOpen}
                    onClick={() => setCustomizeOpen((open) => !open)}
                  >
                    <Settings2 className="h-3.5 w-3.5" />
                    {translateUiText(locale, "Customize")}
                  </Button>
                }
                contentClassName="w-64 border border-border bg-popover p-2 text-popover-foreground shadow-md"
              >
                <p className="px-2 pb-2 text-xs font-semibold">
                  {uiText("Visible statistics panels")}
                </p>
                {WIDGETS.map((widget, index) => (
                  <label
                    key={widget.id}
                    className="flex cursor-action items-center gap-2 rounded px-2 py-2 text-sm hover:bg-popover-hover"
                  >
                    <Checkbox
                      ref={customizeOpen && index === 0 ? focusFirstWidget : undefined}
                      checked={visibleWidgets.has(widget.id)}
                      onChange={() => toggleWidget(widget.id)}
                      className="shrink-0"
                    />
                    {translateUiText(locale, widget.label)}
                  </label>
                ))}
              </DropdownMenu>
            )}
          </div>
        }
      />

      <TabBar
        variant="framed"
        tabs={[
          { key: "overview", label: t("Overview") },
          { key: "rankings", label: t("Rankings") },
          { key: "series", label: t("stats.series") },
          ...(user ? [{ key: "insights" as const, label: uiText("Insights") }] : []),
          ...(user ? [{ key: "dashboards" as const, label: uiText("dashboards.tab") }] : []),
          ...(user?.is_superuser
            ? [
                { key: "printer-history" as const, label: uiText("Printer history") },
                { key: "costs" as const, label: t("costs.tab") },
              ]
            : []),
        ]}
        active={section}
        onChange={setSection}
      />

      {user?.is_superuser && config.isError && (
        <ErrorState
          message={t("settings.configLoadFailed")}
          retryLabel={t("Retry")}
          onRetry={() => void config.refetch()}
        />
      )}
      {section === "costs" && user?.is_superuser && !denied && (
        <CostWorkspace key={user.id} currency={currency} />
      )}
      {section === "printer-history" && user?.is_superuser && (
        <PrinterPrintHistory period={period} currency={currency} />
      )}
      {section === "series" && <StatisticsSeries stats={data} currency={currency} />}
      {section === "insights" && <PrintInsights standalone />}
      {section === "dashboards" && <StatisticsDashboards period={period} currency={currency} />}
      {showReports && isLoading && (
        <div className="animate-panel-in py-16 text-center text-sm text-muted-foreground">
          {translateUiText(locale, "Loading statistics…")}
        </div>
      )}
      {showReports && isError && (
        <Card className="animate-panel-in">
          <ErrorState
            layout="block"
            message={translateUiText(locale, "Failed to load statistics.")}
            retryLabel={uiText("Retry")}
            onRetry={() => void refetch()}
          />
        </Card>
      )}
      {/* Kept mounted while Rankings shows, so the overview keeps its chart choices. */}
      {(section === "overview" || section === "rankings") && (
        <div hidden={section !== "overview"}>
          <OverviewDashboard
            period={period}
            currency={currency}
            onFallbackChange={setOverviewFallback}
            fallback={
              data &&
              !denied && (
                <StatsContent
                  stats={data}
                  currency={currency}
                  visibleWidgets={visibleWidgets}
                  section="overview"
                />
              )
            }
          />
        </div>
      )}
      {section === "rankings" && (
        <CatalogRankings
          period={period}
          currency={currency}
          onFallbackChange={setRankingsFallback}
          fallback={
            data &&
            !denied && (
              <StatsContent
                stats={data}
                currency={currency}
                visibleWidgets={visibleWidgets}
                section="rankings"
              />
            )
          }
        />
      )}
    </PageContainer>
  );
}
