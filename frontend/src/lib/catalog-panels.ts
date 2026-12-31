/**
 * Every catalog metric without a dedicated panel kind, and how a dashboard
 * reads it: as one figure for the period, a ranked list, a list of names, or
 * monthly bars. The filters each metric accepts mirror the server's catalog,
 * so a panel only offers a scope the server can apply.
 */
import type { BusinessMetric, MetricLabels, MetricReportRow } from "@/lib/api/analytics";
import type { CatalogMetric } from "@/lib/api/dashboards";
import { formatMoney } from "@/lib/currency";
import { failureCategoryLabel } from "@/lib/failure-categories";
import { formatDuration, formatNumber } from "@/lib/format";
import { gramsText, hoursText, weightText } from "@/lib/statistics-readings";
import { uiText, type MessageKey } from "@/lib/locale";

export type CatalogTopic =
  | "production"
  | "quality"
  | "cost"
  | "materials"
  | "library"
  | "fleet"
  | "accuracy"
  | "thermal";
export type PanelScope = "printer" | "collection" | "material";
/** How a panel draws its metric. */
export type CatalogReading = "figure" | "list" | "names" | "months";

const PRINT: readonly PanelScope[] = ["printer", "collection", "material"];
const LIBRARY: readonly PanelScope[] = ["collection"];
const FLEET: readonly PanelScope[] = ["printer"];

export interface CatalogSpec {
  topic: CatalogTopic;
  title: MessageKey;
  note: MessageKey;
  scopes: readonly PanelScope[];
  reading: CatalogReading;
  /** Read only by administrators; the server answers 403 to anyone else. */
  admin: boolean;
  /** Whether a rise is good news, for a figure's change against the period before. */
  upIs: "good" | "bad" | "neutral";
}

function spec(
  topic: CatalogTopic,
  [title, note]: readonly [MessageKey, MessageKey],
  reading: CatalogReading,
  scopes: readonly PanelScope[],
  options: { admin?: boolean; upIs?: CatalogSpec["upIs"] } = {},
): CatalogSpec {
  return {
    topic,
    title,
    note,
    scopes,
    reading,
    admin: options.admin ?? false,
    upIs: options.upIs ?? "neutral",
  };
}

export const CATALOG_SPECS = {
  cost_per_completed_print: spec(
    "cost",
    ["dashboards.metric.costPerPrint", "dashboards.metricNote.costPerPrint"],
    "figure",
    PRINT,
    { upIs: "bad" },
  ),
  effective_cost_per_kg: spec(
    "cost",
    ["dashboards.metric.costPerKg", "dashboards.metricNote.costPerKg"],
    "list",
    PRINT,
  ),
  failed_waste: spec(
    "quality",
    ["dashboards.metric.failedWaste", "dashboards.metricNote.failedWaste"],
    "figure",
    PRINT,
    { upIs: "bad" },
  ),
  reprint_rate: spec(
    "quality",
    ["dashboards.metric.reprintRate", "dashboards.metricNote.reprintRate"],
    "figure",
    PRINT,
  ),
  duration_accuracy: spec(
    "accuracy",
    ["dashboards.metric.durationAccuracy", "dashboards.metricNote.durationAccuracy"],
    "list",
    PRINT,
  ),
  filament_accuracy: spec(
    "accuracy",
    ["dashboards.metric.filamentAccuracy", "dashboards.metricNote.filamentAccuracy"],
    "figure",
    PRINT,
  ),
  printer_utilization: spec(
    "fleet",
    ["dashboards.metric.utilization", "dashboards.metricNote.utilization"],
    "list",
    FLEET,
  ),
  queue_wait: spec(
    "fleet",
    ["dashboards.metric.queueWait", "dashboards.metricNote.queueWait"],
    "list",
    PRINT,
    { admin: true },
  ),
  dispatch_retries: spec(
    "fleet",
    ["dashboards.metric.dispatchRetries", "dashboards.metricNote.dispatchRetries"],
    "list",
    PRINT,
    { admin: true },
  ),
  between_failures: spec(
    "fleet",
    ["dashboards.metric.betweenFailures", "dashboards.metricNote.betweenFailures"],
    "list",
    PRINT,
    { admin: true },
  ),
  since_maintenance: spec(
    "fleet",
    ["dashboards.metric.sinceMaintenance", "dashboards.metricNote.sinceMaintenance"],
    "list",
    FLEET,
    { admin: true },
  ),
  top_models: spec(
    "library",
    ["dashboards.metric.topModels", "dashboards.metricNote.topModels"],
    "list",
    PRINT,
  ),
  printed_revisions: spec(
    "library",
    ["dashboards.metric.printedRevisions", "dashboards.metricNote.printedRevisions"],
    "list",
    PRINT,
  ),
  collection_totals: spec(
    "library",
    ["dashboards.metric.collectionTotals", "dashboards.metricNote.collectionTotals"],
    "list",
    PRINT,
  ),
  unprinted_models: spec(
    "library",
    ["dashboards.metric.unprintedModels", "dashboards.metricNote.unprintedModels"],
    "names",
    LIBRARY,
  ),
  library_growth: spec(
    "library",
    ["dashboards.metric.libraryGrowth", "dashboards.metricNote.libraryGrowth"],
    "months",
    LIBRARY,
    { upIs: "good" },
  ),
  spool_consumption: spec(
    "materials",
    ["dashboards.metric.spoolConsumption", "dashboards.metricNote.spoolConsumption"],
    "list",
    PRINT,
  ),
  thermal_stability: spec(
    "thermal",
    ["dashboards.metric.thermalStability", "dashboards.metricNote.thermalStability"],
    "list",
    PRINT,
  ),
  thermal_deviation: spec(
    "thermal",
    ["dashboards.metric.thermalDeviation", "dashboards.metricNote.thermalDeviation"],
    "list",
    PRINT,
  ),
  heatup_time: spec(
    "thermal",
    ["dashboards.metric.heatupTime", "dashboards.metricNote.heatupTime"],
    "list",
    PRINT,
  ),
} satisfies Record<CatalogMetric, CatalogSpec>;

/** Every catalog panel metric, in the order "Add panels" lists them. */
export const CATALOG_METRICS: readonly CatalogMetric[] = [
  "top_models",
  "collection_totals",
  "printed_revisions",
  "unprinted_models",
  "library_growth",
  "reprint_rate",
  "failed_waste",
  "cost_per_completed_print",
  "effective_cost_per_kg",
  "spool_consumption",
  "duration_accuracy",
  "filament_accuracy",
  "printer_utilization",
  "queue_wait",
  "dispatch_retries",
  "between_failures",
  "since_maintenance",
  "thermal_stability",
  "thermal_deviation",
  "heatup_time",
];

export interface ReadContext {
  labels: MetricLabels;
  currency: string | null;
}

/* ---------------------------------------------------------------- values -- */

function measurement(row: MetricReportRow, name: string): number | null {
  const value = row.values[name];
  return value && "value" in value ? value.value : null;
}

function pooled(rows: readonly MetricReportRow[], name: string): number | null {
  let numerator = 0;
  let denominator = 0;
  for (const row of rows) {
    const value = row.values[name];
    if (value && "numerator" in value) {
      numerator += value.numerator;
      denominator += value.denominator;
    }
  }
  return denominator ? numerator / denominator : null;
}

function sum(rows: readonly MetricReportRow[], name: string): number | null {
  let total = 0;
  let known = false;
  for (const row of rows) {
    const value = measurement(row, name);
    if (value !== null) {
      total += value;
      known = true;
    }
  }
  return known ? total : null;
}

function money(value: number, currency: string | null) {
  return currency
    ? formatMoney(value, currency)
    : formatNumber(value, { maximumFractionDigits: 2 });
}

function percent(value: number) {
  return `${formatNumber(value * 100, { maximumFractionDigits: 1 })}%`;
}

function count(value: number) {
  return formatNumber(value, { maximumFractionDigits: 0 });
}

function celsius(value: number) {
  return `${formatNumber(value, { maximumFractionDigits: 1 })} °C`;
}

/* ---------------------------------------------------------------- labels -- */

type KeyValue = string | number | null | undefined;

function named(table: Record<string, string>, id: KeyValue, missing: MessageKey) {
  return (id !== null && id !== undefined && table[String(id)]) || uiText(missing);
}

/**
 * A group's name, and whether it has one: no group at all (a print outside
 * any collection) reads `none`, a group that no longer exists reads `missing`.
 */
export function groupName(
  table: Record<string, string>,
  id: KeyValue,
  none: MessageKey,
  missing: MessageKey,
) {
  if (id === null || id === undefined) return { label: uiText(none), unknown: true };
  const label = table[String(id)];
  return label ? { label, unknown: false } : { label: uiText(missing), unknown: true };
}

function printer(row: MetricReportRow, ctx: ReadContext) {
  return groupName(
    ctx.labels.printers,
    row.keys.printer_id,
    "dashboards.noPrinter",
    "dashboards.unknownPrinter",
  ).label;
}

function sensorLabel(sensor: string) {
  switch (sensor) {
    case "nozzle":
      return uiText("Nozzle");
    case "bed":
      return uiText("Bed");
    case "chamber":
      return uiText("Chamber");
    default:
      return sensor;
  }
}

/** The printer and heater, with the material as the detail when it was recorded. */
function thermalName(row: MetricReportRow, ctx: ReadContext) {
  return {
    label: `${printer(row, ctx)} · ${sensorLabel(String(row.keys.sensor ?? ""))}`,
    detail: row.keys.material_type ? String(row.keys.material_type) : null,
  };
}

/** A material's type with its brand as the quieter detail; unrecorded reads as such. */
export function materialName(row: { keys: Record<string, KeyValue> }) {
  const type = row.keys.material_type;
  const brand = row.keys.material_brand;
  return {
    label: type ? String(type) : uiText("dashboards.unknownMaterial"),
    detail: brand ? String(brand) : null,
    unknown: !type,
  };
}

/* --------------------------------------------------------------- figures -- */

export interface CatalogFigure {
  value: number | null;
  shown: string;
  /** A second line, such as the cost of the waste. */
  detail: string | null;
}

/** The whole period as one figure. */
export function catalogFigure(
  metric: CatalogMetric,
  rows: readonly MetricReportRow[],
  ctx: ReadContext,
): CatalogFigure {
  const figure = (value: number | null, format: (value: number) => string, detail = null) => ({
    value,
    shown: value === null ? "—" : format(value),
    detail,
  });
  switch (metric) {
    case "cost_per_completed_print":
      return figure(pooled(rows, "cost_per_print"), (value) => money(value, ctx.currency));
    case "reprint_rate":
      return figure(pooled(rows, "reprint_rate"), percent);
    case "filament_accuracy":
      return figure(pooled(rows, "actual_to_estimated"), percent);
    case "failed_waste": {
      const measured = sum(rows, "measured_grams");
      const estimated = sum(rows, "estimated_grams");
      const grams =
        measured === null && estimated === null ? null : (measured ?? 0) + (estimated ?? 0);
      const costs = rows.flatMap((row) => {
        const recorded = measurement(row, "recorded_cost");
        const guessed = measurement(row, "estimated_cost");
        if (recorded === null && guessed === null) return [];
        // A cost recorded without its own currency is in the workspace currency.
        const currency = row.keys.waste_currency ? String(row.keys.waste_currency) : ctx.currency;
        return [money((recorded ?? 0) + (guessed ?? 0), currency)];
      });
      return {
        value: grams,
        shown: grams === null ? "—" : gramsText(grams),
        detail: costs.length ? uiText("dashboards.wasteCost", { cost: costs.join(" · ") }) : null,
      };
    }
    default:
      return figure(null, String);
  }
}

/** The calendar series a figure's daily shape reads from, or null where the catalog keeps none. */
export function catalogDailyMetric(metric: CatalogMetric): BusinessMetric | null {
  switch (metric) {
    // Completed prints with a recorded cost: its total over its count is the
    // same ratio as cost per completed print.
    case "cost_per_completed_print":
      return "print_cost";
    case "filament_accuracy":
    case "failed_waste":
      return metric;
    default:
      return null;
  }
}

/** How a figure writes one of its values, on its axis and in its tooltip. */
export function catalogFormat(metric: CatalogMetric, ctx: ReadContext): (value: number) => string {
  switch (metric) {
    case "cost_per_completed_print":
      return (value) => money(value, ctx.currency);
    case "failed_waste":
      return gramsText;
    default:
      return percent;
  }
}

/**
 * The figure for each day of `days`, from the rows of its calendar series
 * (`catalogDailyMetric`). A day without failures wasted nothing; a day
 * without prints has no cost or accuracy to read, so it stays empty.
 */
export function catalogDaily(
  metric: CatalogMetric,
  rows: readonly MetricReportRow[],
  days: readonly string[],
  ctx: ReadContext,
): { day: string; current: number | null }[] {
  const byDay = new Map<string, MetricReportRow[]>();
  for (const row of rows) {
    const day = String(row.keys.bucket);
    byDay.set(day, [...(byDay.get(day) ?? []), row]);
  }
  return days.map((day) => {
    const found = byDay.get(day) ?? [];
    if (metric === "cost_per_completed_print") {
      let total = 0;
      let priced = 0;
      for (const row of found) {
        const cost = row.values.total_cost;
        if (cost && "value" in cost && cost.value !== null) {
          total += cost.value;
          priced += cost.n;
        }
      }
      return { day, current: priced > 0 ? total / priced : null };
    }
    const value = catalogFigure(metric, found, ctx).value;
    return { day, current: metric === "failed_waste" ? (value ?? 0) : value };
  });
}

/** The two counts behind the reprint rate: Models printed again, of those printed. */
export function reprintCounts(rows: readonly MetricReportRow[]) {
  let again = 0;
  let printed = 0;
  for (const row of rows) {
    const value = row.values.reprint_rate;
    if (value && "numerator" in value) {
      again += value.numerator;
      printed += value.denominator;
    }
  }
  return printed > 0 ? { again, printed } : null;
}

/* ----------------------------------------------------------------- lists -- */

export interface CatalogListRow {
  key: string;
  label: string;
  /** A quieter second part of the name, such as a brand. */
  detail?: string | null;
  /** The group has no name to show; it reads quieter and sorts last. */
  unknown?: boolean;
  /** A second reading under the bar, such as the slow wait beside the typical one. */
  note?: string | null;
  /** What the bar measures; larger draws longer. */
  value: number;
  shown: string;
  /** Model or printer the row links to. */
  href: string | null;
}

function link(prefix: string, id: KeyValue) {
  return id === null || id === undefined ? null : `${prefix}/${String(id)}`;
}

function betweenHours(hours: number | null): string | undefined {
  if (hours === null) return undefined;
  return uiText("dashboards.betweenHours", {
    hours: formatNumber(hours, { maximumFractionDigits: 1 }),
  });
}

/** One row per group, largest bar first; rows with nothing measured are left out. */
export function catalogList(
  metric: CatalogMetric,
  rows: readonly MetricReportRow[],
  ctx: ReadContext,
): CatalogListRow[] {
  const read = (row: MetricReportRow, index: number): CatalogListRow | null => {
    const key = `${index}:${JSON.stringify(row.keys)}`;
    const toPrinter = link("/printers", row.keys.printer_id);
    switch (metric) {
      case "effective_cost_per_kg": {
        const value = pooled([row], "cost_per_kg");
        if (value === null) return null;
        const shown = uiText("dashboards.perKg", { amount: money(value, ctx.currency) });
        return { key, ...materialName(row), value, shown, href: null };
      }
      case "queue_wait": {
        const p50 = measurement(row, "p50_seconds");
        const p95 = measurement(row, "p95_seconds");
        if (p50 === null) return null;
        // The typical wait ranks the row; the slow one reads under its bar.
        const shown = formatDuration(p50);
        const note = uiText("dashboards.waitSlow", { slow: formatDuration(p95 ?? p50) });
        return { key, label: printer(row, ctx), value: p50, shown, note, href: toPrinter };
      }
      case "dispatch_retries": {
        const value = measurement(row, "retries");
        if (value === null) return null;
        return { key, label: printer(row, ctx), value, shown: count(value), href: toPrinter };
      }
      case "between_failures": {
        const prints = measurement(row, "mean_prints");
        const hours = measurement(row, "mean_hours");
        if (prints === null) return null;
        const shown = uiText("dashboards.betweenPrints", {
          prints: formatNumber(prints, { maximumFractionDigits: 1 }),
        });
        const note = betweenHours(hours);
        return { key, label: printer(row, ctx), value: prints, shown, note, href: toPrinter };
      }
      case "printer_utilization": {
        const value = pooled([row], "utilization");
        if (value === null) return null;
        return { key, label: printer(row, ctx), value, shown: percent(value), href: toPrinter };
      }
      case "since_maintenance": {
        const hours = measurement(row, "print_hours");
        const elapsed = measurement(row, "elapsed_hours");
        if (hours === null) return null;
        const shown = hoursText(hours, 0);
        const note = uiText("dashboards.sinceDays", {
          days: formatNumber((elapsed ?? 0) / 24, { maximumFractionDigits: 0 }),
        });
        const label = `${printer(row, ctx)} · ${String(row.keys.category ?? "")}`;
        return { key, label, value: hours, shown, note, href: toPrinter };
      }
      case "top_models":
      case "printed_revisions": {
        const value = measurement(row, metric === "top_models" ? "completed" : "revisions");
        if (value === null) return null;
        const name = groupName(
          ctx.labels.models,
          row.keys.model_id,
          "dashboards.unknownModel",
          "dashboards.unknownModel",
        );
        return {
          key,
          ...name,
          value,
          shown: count(value),
          href: link("/models", row.keys.model_id),
        };
      }
      case "collection_totals": {
        const value = measurement(row, "completed");
        if (value === null) return null;
        const name = groupName(
          ctx.labels.collections,
          row.keys.collection_id,
          "dashboards.noCollection",
          "dashboards.unknownCollection",
        );
        return { key, ...name, value, shown: count(value), href: null };
      }
      case "spool_consumption": {
        const value = measurement(row, "filament_kg");
        if (value === null) return null;
        const label = uiText("dashboards.spool", { id: String(row.keys.spool_id ?? "?") });
        return { key, label, value, shown: weightText(value), href: null };
      }
      case "thermal_stability": {
        const value = measurement(row, "stddev_c");
        if (value === null) return null;
        return {
          key,
          ...thermalName(row, ctx),
          value,
          shown: `±${celsius(value)}`,
          href: null,
        };
      }
      case "thermal_deviation": {
        const deviation = row.values.mean_deviation_c;
        if (!deviation || !("value" in deviation) || deviation.value === null) return null;
        return {
          key,
          ...thermalName(row, ctx),
          value: deviation.value,
          // A mean distance from the target has no direction.
          shown: celsius(deviation.value),
          note: uiText("{count} prints", { count: deviation.n }),
          href: null,
        };
      }
      case "heatup_time": {
        const value = measurement(row, "mean_seconds");
        if (value === null) return null;
        return {
          key,
          ...thermalName(row, ctx),
          value,
          shown: formatDuration(value),
          href: null,
        };
      }
      case "duration_accuracy": {
        const ratio = measurement(row, "p50");
        if (ratio === null) return null;
        const label = [
          printer(row, ctx),
          row.keys.slicer_name ?? uiText("dashboards.unknownSlicer"),
          row.keys.spool_filament_id ? `#${String(row.keys.spool_filament_id)}` : null,
        ]
          .filter(Boolean)
          .join(" · ");
        const shown = `× ${formatNumber(ratio, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
        // The bar shows how far the slicer was off, either way.
        return { key, label, value: Math.abs(ratio - 1), shown, href: toPrinter };
      }
      default:
        return null;
    }
  };
  return rows
    .map(read)
    .filter((row): row is CatalogListRow => row !== null)
    .sort((left, right) => right.value - left.value);
}

/** The bar's full length: rates fill against one, everything else against the largest row. */
export function listScale(metric: CatalogMetric): number | undefined {
  return metric === "printer_utilization" ? 1 : undefined;
}

/** Models the library holds but the period never printed. */
export function catalogNames(rows: readonly MetricReportRow[], ctx: ReadContext) {
  return rows.map((row) => ({
    key: String(row.keys.model_id),
    label: named(ctx.labels.models, row.keys.model_id, "dashboards.unknownModel"),
    href: link("/models", row.keys.model_id),
  }));
}

/** Artifacts added each month, oldest first. */
export function catalogMonths(rows: readonly MetricReportRow[]) {
  return rows
    .map((row) => ({ day: String(row.keys.bucket), current: measurement(row, "artifacts") }))
    .sort((left, right) => left.day.localeCompare(right.day));
}

export interface PrinterTotal {
  id: string;
  completed: number;
  failed: number;
  filamentKg: number;
}

/** The per-printer calendar rows summed over the period, one total per printer. */
export function printerTotals(rows: readonly MetricReportRow[]): PrinterTotal[] {
  const totals = new Map<string, PrinterTotal>();
  for (const row of rows) {
    const id = String(row.keys.printer_id ?? "");
    const total = totals.get(id) ?? { id, completed: 0, failed: 0, filamentKg: 0 };
    total.completed += measurement(row, "completed") ?? 0;
    total.failed += measurement(row, "failed") ?? 0;
    total.filamentKg += (measurement(row, "filament_g") ?? 0) / 1000;
    totals.set(id, total);
  }
  return [...totals.values()].sort((left, right) => right.completed - left.completed);
}

export interface FailureCause {
  category: string;
  label: string;
  count: number;
  /** Failures of this cause on each printer, most first. */
  printers: { id: string; name: string; count: number }[];
}

/** Failures per cause from the per-printer rows, most common cause first. */
export function failureCauses(
  rows: readonly MetricReportRow[],
  printerNames: Record<string, string>,
): FailureCause[] {
  const causes = new Map<string, FailureCause>();
  for (const row of rows) {
    const count = measurement(row, "failed") ?? 0;
    if (!count) continue;
    const category = String(row.keys.failure_category ?? "unknown");
    const cause = causes.get(category) ?? {
      category,
      label: failureCategoryLabel(category) ?? category,
      count: 0,
      printers: [],
    };
    const id = String(row.keys.printer_id ?? "");
    cause.count += count;
    cause.printers.push({
      id,
      name: printerNames[id] ?? uiText("dashboards.unknownPrinter"),
      count,
    });
    causes.set(category, cause);
  }
  return [...causes.values()]
    .map((cause) => ({
      ...cause,
      printers: [...cause.printers].sort((left, right) => right.count - left.count),
    }))
    .sort((left, right) => right.count - left.count);
}

/** How many printers had any failure at all in the rows. */
export function failingPrinters(rows: readonly MetricReportRow[]) {
  return new Set(
    rows.filter((row) => (measurement(row, "failed") ?? 0) > 0).map((row) => row.keys.printer_id),
  ).size;
}

/** Where a cause comes from, in words: one printer, mostly one, or several. */
export function causeSource(cause: FailureCause) {
  const [top] = cause.printers;
  if (!top) return "";
  if (cause.printers.length === 1) return uiText("stats.causeOnly", { printer: top.name });
  if (top.count * 2 > cause.count)
    return uiText("stats.causeMostly", {
      printer: top.name,
      count: top.count,
      total: cause.count,
    });
  return uiText("stats.causeAcross", { count: cause.printers.length });
}
