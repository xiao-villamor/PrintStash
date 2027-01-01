/**
 * What a dashboard panel shows, and how a choice in its header changes it.
 *
 * A panel's header reads as a sentence: *what* (a measure, failure causes or
 * materials) *by* (day, week, month, printer or the whole period) *on* (every
 * printer or one). Each choice maps onto exactly one stored panel shape, so the
 * header can never produce a panel the server would refuse.
 */
import type { BusinessMetric, BusinessMetricRow } from "@/lib/api/analytics";
import {
  COST_REPORT_METRICS,
  type AnalyticsPanel,
  type CatalogMetric,
  type CostReportMetric,
  type CostReportPanel,
  type DashboardMeasure,
  type DashboardPanel,
  type ListOrder,
  type PanelWidth,
  type PrinterMeasure,
  type TrendPanel,
} from "@/lib/api/dashboards";
import {
  CATALOG_METRICS,
  CATALOG_SPECS,
  type CatalogTopic,
  type PanelScope,
} from "@/lib/catalog-panels";
import { formatMoney } from "@/lib/currency";
import { formatNumber } from "@/lib/format";
import { hoursText, weightScale, weightText } from "@/lib/statistics-readings";
import { isMessageKey, uiText, type MessageKey, type MessageValues } from "@/lib/locale";

export function costDashboardText(key: `costDashboards.${string}`, values?: MessageValues) {
  return isMessageKey(key) ? uiText(key, values) : key;
}

export function costMetricLabel(metric: CostReportMetric) {
  return costDashboardText(`costDashboards.${metric}`);
}

/** The rolling hours a cost panel reads, counted back from the moment it reads them. */
export function costPanelRange({ days, currency }: Pick<CostReportPanel, "days" | "currency">) {
  return days === 1
    ? uiText("costDashboards.rangeDay", { currency })
    : uiText("costDashboards.range", { days, currency });
}

const COST_CLOCKS = {
  attempt_energy: "costDashboards.finishedClock",
  manufacturing: "costDashboards.closedClock",
  loss: "costDashboards.closedClock",
  delivery: "costDashboards.dispatchClock",
  period_expenses: "costDashboards.effectiveClock",
} as const satisfies Record<CostReportMetric, `costDashboards.${string}`>;

export function costMetricClock(metric: CostReportMetric) {
  return costDashboardText(COST_CLOCKS[metric]);
}

export type PanelSubject =
  | DashboardMeasure
  | "failure_causes"
  | "materials"
  | "summary"
  | "printers"
  | CatalogMetric;
export type PanelGrouping = "day" | "week" | "month" | "printer" | "total";

export const MEASURES: readonly DashboardMeasure[] = [
  "completed_prints",
  "failed_prints",
  "success_rate",
  "print_hours",
  "filament_kg",
  "print_cost",
];
/** What a print panel can show, before the rest of the catalog. */
export const PRINT_SUBJECTS: readonly PanelSubject[] = [
  "summary",
  ...MEASURES,
  "failure_causes",
  "materials",
  "printers",
];
export const SUBJECTS: readonly PanelSubject[] = [...PRINT_SUBJECTS, ...CATALOG_METRICS];
const GROUPINGS: readonly PanelGrouping[] = ["day", "week", "month", "printer", "total"];

const PRINT_LABELS = {
  completed_prints: "dashboards.completedPrints",
  failed_prints: "dashboards.failedPrints",
  success_rate: "dashboards.successRate",
  print_hours: "dashboards.printHours",
  filament_kg: "dashboards.filament",
  print_cost: "dashboards.cost",
  failure_causes: "dashboards.failureCauses",
  materials: "dashboards.materials",
  summary: "dashboards.summary",
  printers: "dashboards.printersVsFleet",
} satisfies Record<Exclude<PanelSubject, CatalogMetric>, MessageKey>;

function isCatalogMetric(subject: PanelSubject): subject is CatalogMetric {
  return subject in CATALOG_SPECS;
}

const GROUPING_LABELS = {
  day: "dashboards.byDay",
  week: "dashboards.byWeek",
  month: "dashboards.byMonth",
  printer: "dashboards.byPrinter",
  total: "dashboards.wholePeriod",
} satisfies Record<PanelGrouping, MessageKey>;

export function subjectLabel(subject: PanelSubject) {
  return uiText(isCatalogMetric(subject) ? CATALOG_SPECS[subject].title : PRINT_LABELS[subject]);
}

export function groupingLabel(grouping: PanelGrouping) {
  return uiText(GROUPING_LABELS[grouping]);
}

function isPrinterMeasure(measure: DashboardMeasure): measure is PrinterMeasure {
  return measure !== "print_hours";
}

export function subjectOf(panel: AnalyticsPanel): PanelSubject {
  if (panel.kind === "catalog") return panel.metric;
  return "measure" in panel ? panel.measure : panel.kind;
}

/** How the panel splits its subject; causes and materials always split by their own key. */
export function groupingOf(panel: DashboardPanel): PanelGrouping | null {
  switch (panel.kind) {
    case "trend":
      return panel.step;
    case "figure":
      return "total";
    case "by_printer":
      return "printer";
    default:
      return null;
  }
}

/** The groupings a subject offers; the catalog has no print hours per printer. */
/** Subjects drawn one way only, with no grouping to choose. */
function isFixed(subject: PanelSubject) {
  return (
    subject === "failure_causes" ||
    subject === "materials" ||
    subject === "summary" ||
    subject === "printers" ||
    isCatalogMetric(subject)
  );
}

export function groupingsFor(subject: PanelSubject): readonly PanelGrouping[] {
  if (isFixed(subject)) return [];
  return subject === "print_hours" ? GROUPINGS.filter((g) => g !== "printer") : GROUPINGS;
}

const PRINT_SCOPES: readonly PanelScope[] = ["printer", "collection", "material"];

/** The filters a panel's metric accepts. */
export function scopesOf(panel: AnalyticsPanel): readonly PanelScope[] {
  if (panel.kind === "catalog") return CATALOG_SPECS[panel.metric].scopes;
  // A panel that compares printers cannot also be narrowed to one.
  return panel.kind === "by_printer" || panel.kind === "printers"
    ? ["collection", "material"]
    : PRINT_SCOPES;
}

/** The printer a panel is narrowed to; `undefined` when it cannot be narrowed to one. */
export function printerOf(panel: AnalyticsPanel): number | null | undefined {
  if (panel.kind === "by_printer" || panel.kind === "printers") return undefined;
  if (!scopesOf(panel).includes("printer")) return undefined;
  return panel.printer_id;
}

interface Scope {
  printerId: number | null;
  collectionId: number | null;
  materialType: string | null;
}

function scopeOf(panel: AnalyticsPanel): Scope {
  return {
    printerId: printerOf(panel) ?? null,
    collectionId: panel.collection_id,
    materialType: panel.material_type,
  };
}

/** The panel's id and width, with each filter kept only where the metric accepts it. */
function baseFor(panel: DashboardPanel, scope: Scope, scopes: readonly PanelScope[]) {
  return {
    id: panel.id,
    width: panel.width,
    collection_id: scopes.includes("collection") ? scope.collectionId : null,
    material_type: scopes.includes("material") ? scope.materialType : null,
  };
}

function measurePanel(
  base: {
    id: string;
    width: PanelWidth;
    collection_id: number | null;
    material_type: string | null;
  },
  measure: DashboardMeasure,
  grouping: PanelGrouping,
  printerId: number | null,
  chart: TrendPanel["chart"],
  order: ListOrder,
): AnalyticsPanel {
  if (grouping === "total") return { ...base, kind: "figure", measure, printer_id: printerId };
  if (grouping === "printer" && isPrinterMeasure(measure))
    return { ...base, ...order, kind: "by_printer", measure };
  const step = grouping === "printer" ? "day" : grouping;
  return { ...base, kind: "trend", measure, step, chart, printer_id: printerId };
}

function chartOf(panel: DashboardPanel): TrendPanel["chart"] {
  return panel.kind === "trend" ? panel.chart : "line";
}

export function withSubject(panel: AnalyticsPanel, subject: PanelSubject): AnalyticsPanel {
  const scope = scopeOf(panel);
  if (isCatalogMetric(subject)) {
    const scopes = CATALOG_SPECS[subject].scopes;
    return {
      ...baseFor(panel, scope, scopes),
      ...(orderOf(panel) ?? DEFAULT_ORDER),
      kind: "catalog",
      metric: subject,
      printer_id: scopes.includes("printer") ? scope.printerId : null,
    };
  }
  const base = baseFor(panel, scope, PRINT_SCOPES);
  const order = orderOf(panel) ?? DEFAULT_ORDER;
  if (subject === "failure_causes" || subject === "materials")
    return { ...base, ...order, kind: subject, printer_id: scope.printerId };
  if (subject === "summary") return { ...base, kind: subject, printer_id: scope.printerId };
  if (subject === "printers") return { ...base, kind: "printers" };
  const grouping = groupingOf(panel) ?? "day";
  return measurePanel(base, subject, grouping, scope.printerId, chartOf(panel), order);
}

export function withGrouping(panel: AnalyticsPanel, grouping: PanelGrouping): AnalyticsPanel {
  if (!("measure" in panel)) return panel;
  const scope = scopeOf(panel);
  return measurePanel(
    baseFor(panel, scope, PRINT_SCOPES),
    panel.measure,
    grouping,
    scope.printerId,
    chartOf(panel),
    orderOf(panel) ?? DEFAULT_ORDER,
  );
}

export function withPrinter(panel: AnalyticsPanel, printerId: number | null): AnalyticsPanel {
  if (panel.kind === "by_printer" || panel.kind === "printers" || printerOf(panel) === undefined)
    return panel;
  return { ...panel, printer_id: printerId };
}

export function withCollection(panel: AnalyticsPanel, collectionId: number | null): AnalyticsPanel {
  return scopesOf(panel).includes("collection") ? { ...panel, collection_id: collectionId } : panel;
}

export function withMaterial(panel: AnalyticsPanel, materialType: string | null): AnalyticsPanel {
  return scopesOf(panel).includes("material") ? { ...panel, material_type: materialType } : panel;
}

/** Largest first: what a list panel starts with. */
export const DEFAULT_ORDER: ListOrder = { sort_by: "value", direction: "desc" };

/** How a list panel orders its rows; null for panels that are not lists. */
export function orderOf(panel: DashboardPanel): ListOrder | null {
  return "sort_by" in panel ? { sort_by: panel.sort_by, direction: panel.direction } : null;
}

export function withOrder(panel: DashboardPanel, order: ListOrder): DashboardPanel {
  return "sort_by" in panel ? { ...panel, ...order } : panel;
}

export function replacePanel(panels: readonly DashboardPanel[], next: DashboardPanel) {
  return panels.map((panel) => (panel.id === next.id ? next : panel));
}

export function removePanel(panels: readonly DashboardPanel[], id: string) {
  return panels.filter((panel) => panel.id !== id);
}

/** Move one panel to `index` of the list without it, clamped to the ends. */
export function movePanel(panels: readonly DashboardPanel[], id: string, index: number) {
  const moving = panels.find((panel) => panel.id === id);
  if (!moving) return [...panels];
  const rest = panels.filter((panel) => panel.id !== id);
  const at = Math.max(0, Math.min(index, rest.length));
  return [...rest.slice(0, at), moving, ...rest.slice(at)];
}

/** A short id no other panel on the dashboard uses. */
export function newPanelId(taken: Iterable<string>, random: () => number = Math.random) {
  const used = new Set(taken);
  for (;;) {
    const id = `p${Math.floor(random() * 36 ** 6).toString(36)}`;
    if (!used.has(id)) return id;
  }
}

export function panelTitle(panel: DashboardPanel) {
  if (panel.kind === "cost_report") return costMetricLabel(panel.metric);
  const grouping = groupingOf(panel);
  const subject = subjectLabel(subjectOf(panel));
  return grouping === null
    ? subject
    : uiText("dashboards.panelTitle", { subject, grouping: groupingLabel(grouping) });
}

/* --------------------------------------------------------------------------
 * Reading a measure from the catalog
 * ------------------------------------------------------------------------ */

const SOURCES = {
  completed_prints: { metric: "print_outcomes", value: "completed" },
  failed_prints: { metric: "print_outcomes", value: "failed" },
  success_rate: { metric: "success_rate", value: "success_rate" },
  print_hours: { metric: "print_hours", value: "print_hours" },
  filament_kg: { metric: "print_filament_kg", value: "filament_kg" },
  print_cost: { metric: "print_cost", value: "total_cost" },
} satisfies Record<DashboardMeasure, { metric: BusinessMetric; value: string }>;

export function measureMetric(measure: DashboardMeasure): BusinessMetric {
  return SOURCES[measure].metric;
}

interface Tally {
  sum: number;
  numerator: number;
  denominator: number;
  known: boolean;
}

function tally(rows: readonly BusinessMetricRow[], measure: DashboardMeasure): Tally {
  const result = { sum: 0, numerator: 0, denominator: 0, known: false };
  for (const row of rows) {
    const value = row.values[SOURCES[measure].value];
    if (!value) continue;
    if ("numerator" in value) {
      result.numerator += value.numerator;
      result.denominator += value.denominator;
      result.known ||= value.denominator > 0;
    } else if (value.value !== null) {
      result.sum += value.value;
      result.known = true;
    }
  }
  return result;
}

function settle(measure: DashboardMeasure, { sum, numerator, denominator, known }: Tally) {
  if (!known) return measure === "success_rate" || measure === "print_cost" ? null : 0;
  return measure === "success_rate" ? numerator / denominator : sum;
}

/** The measure over the given rows: a sum, or a pooled rate; unknown costs and undefined rates stay null. */
export function measureValue(rows: readonly BusinessMetricRow[], measure: DashboardMeasure) {
  return settle(measure, tally(rows, measure));
}

export interface PrinterValue {
  id: number | null;
  name: string;
  value: number | null;
}

/** One value per printer from the per-printer totals, largest first. */
export function printerValues(
  rows: readonly BusinessMetricRow[],
  measure: PrinterMeasure,
): PrinterValue[] {
  const printers = new Map<
    string,
    { id: number | null; name: string; rows: BusinessMetricRow[] }
  >();
  for (const row of rows) {
    const id = row.keys.printer_id ?? null;
    const entry = printers.get(String(id)) ?? { id, name: row.keys.printer_name ?? "", rows: [] };
    entry.rows.push(row);
    printers.set(String(id), entry);
  }
  const read = (printerRows: BusinessMetricRow[]) => {
    const sum = (name: string) =>
      printerRows.reduce((total, row) => {
        const value = row.values[name];
        return total + (value && "value" in value ? (value.value ?? 0) : 0);
      }, 0);
    switch (measure) {
      case "completed_prints":
        return sum("completed");
      case "failed_prints":
        return sum("failed");
      case "filament_kg":
        return sum("filament_g") / 1000;
      case "print_cost":
        return measureValue(printerRows, measure);
      case "success_rate": {
        const decided = sum("completed") + sum("failed");
        return decided ? sum("completed") / decided : null;
      }
    }
  };
  return [...printers.values()]
    .map(({ id, name, rows: printerRows }) => ({ id, name, value: read(printerRows) }))
    .sort((left, right) => (right.value ?? -1) - (left.value ?? -1));
}

export function formatMeasure(measure: DashboardMeasure, value: number, currency: string | null) {
  switch (measure) {
    case "success_rate":
      return `${formatNumber(value * 100, { maximumFractionDigits: 1 })}%`;
    case "print_hours":
      return hoursText(value, 1);
    case "filament_kg":
      return weightText(value);
    case "print_cost":
      return currency
        ? formatMoney(value, currency)
        : formatNumber(value, { maximumFractionDigits: 2 });
    default:
      return formatNumber(value, { maximumFractionDigits: 0 });
  }
}

/** How a chart of `values` writes one of them, in the same unit throughout. */
export function measureFormat(
  measure: DashboardMeasure,
  values: readonly (number | null | undefined)[],
  currency: string | null,
): (value: number) => string {
  return measure === "filament_kg"
    ? weightScale(values)
    : (value) => formatMeasure(measure, value, currency);
}

/* --------------------------------------------------------------------------
 * The panels offered in "Add panels"
 * ------------------------------------------------------------------------ */

export type PanelTopic = CatalogTopic;
export const TOPICS: readonly PanelTopic[] = [
  "production",
  "quality",
  "cost",
  "materials",
  "library",
  "fleet",
  "accuracy",
  "thermal",
];

export const TOPIC_LABELS = {
  production: "dashboards.topic.production",
  quality: "dashboards.topic.quality",
  cost: "dashboards.topic.cost",
  materials: "dashboards.topic.materials",
  library: "dashboards.topic.library",
  fleet: "dashboards.topic.fleet",
  accuracy: "dashboards.topic.accuracy",
  thermal: "dashboards.topic.thermal",
} satisfies Record<PanelTopic, MessageKey>;

type WithoutId<T> = T extends unknown ? Omit<T, "id"> : never;
export type PanelDraft = WithoutId<DashboardPanel>;

export type PanelTemplate = {
  key: string;
  topic: PanelTopic;
  /** Shown only to administrators, who alone may read it. */
  admin: boolean;
} & (
  | { panel: WithoutId<AnalyticsPanel>; note: MessageKey }
  | { panel: WithoutId<CostReportPanel> }
);

const PRINT_TEMPLATES: readonly PanelTemplate[] = [
  {
    key: "summary",
    topic: "production",
    admin: false,
    note: "dashboards.note.summary",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "summary",
      printer_id: null,
      width: 3,
    },
  },
  {
    key: "printers",
    topic: "quality",
    admin: false,
    note: "dashboards.note.printers",
    panel: { collection_id: null, material_type: null, kind: "printers", width: 3 },
  },
  {
    key: "completed-trend",
    topic: "production",
    admin: false,
    note: "dashboards.note.completedTrend",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "trend",
      measure: "completed_prints",
      step: "day",
      chart: "line",
      printer_id: null,
      width: 2,
    },
  },
  {
    key: "hours-total",
    topic: "production",
    admin: false,
    note: "dashboards.note.againstBefore",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "figure",
      measure: "print_hours",
      printer_id: null,
      width: 1,
    },
  },
  {
    key: "completed-by-printer",
    topic: "production",
    admin: false,
    note: "dashboards.note.byPrinter",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "by_printer",
      sort_by: "value",
      direction: "desc",
      measure: "completed_prints",
      width: 1,
    },
  },
  {
    key: "success-by-printer",
    topic: "quality",
    admin: false,
    note: "dashboards.note.byPrinter",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "by_printer",
      sort_by: "value",
      direction: "desc",
      measure: "success_rate",
      width: 1,
    },
  },
  {
    key: "failure-causes",
    topic: "quality",
    admin: false,
    note: "dashboards.note.failureCauses",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "failure_causes",
      sort_by: "value",
      direction: "desc",
      printer_id: null,
      width: 1,
    },
  },
  {
    key: "success-trend",
    topic: "quality",
    admin: false,
    note: "dashboards.note.successTrend",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "trend",
      measure: "success_rate",
      step: "day",
      chart: "line",
      printer_id: null,
      width: 2,
    },
  },
  {
    key: "failed-total",
    topic: "quality",
    admin: false,
    note: "dashboards.note.againstBefore",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "figure",
      measure: "failed_prints",
      printer_id: null,
      width: 1,
    },
  },
  {
    key: "cost-trend",
    topic: "cost",
    admin: false,
    note: "dashboards.note.costTrend",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "trend",
      measure: "print_cost",
      step: "week",
      chart: "bars",
      printer_id: null,
      width: 2,
    },
  },
  {
    key: "cost-total",
    topic: "cost",
    admin: false,
    note: "dashboards.note.againstBefore",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "figure",
      measure: "print_cost",
      printer_id: null,
      width: 1,
    },
  },
  {
    key: "cost-by-printer",
    topic: "cost",
    admin: false,
    note: "dashboards.note.byPrinter",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "by_printer",
      sort_by: "value",
      direction: "desc",
      measure: "print_cost",
      width: 1,
    },
  },
  {
    key: "materials",
    topic: "materials",
    admin: false,
    note: "dashboards.note.materials",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "materials",
      sort_by: "value",
      direction: "desc",
      printer_id: null,
      width: 1,
    },
  },
  {
    key: "filament-trend",
    topic: "materials",
    admin: false,
    note: "dashboards.note.filamentTrend",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "trend",
      measure: "filament_kg",
      step: "week",
      chart: "bars",
      printer_id: null,
      width: 2,
    },
  },
  {
    key: "filament-by-printer",
    topic: "materials",
    admin: false,
    note: "dashboards.note.byPrinter",
    panel: {
      collection_id: null,
      material_type: null,
      kind: "by_printer",
      sort_by: "value",
      direction: "desc",
      measure: "filament_kg",
      width: 1,
    },
  },
];

/** One template per catalog metric, after the print panels. */
export const PANEL_TEMPLATES: readonly PanelTemplate[] = [
  ...PRINT_TEMPLATES,
  ...CATALOG_METRICS.map((metric): PanelTemplate => {
    const spec = CATALOG_SPECS[metric];
    return {
      key: metric,
      topic: spec.topic,
      note: spec.note,
      admin: spec.admin,
      panel: {
        kind: "catalog",
        metric,
        ...DEFAULT_ORDER,
        printer_id: null,
        collection_id: null,
        material_type: null,
        width: spec.reading === "months" ? 2 : 1,
      },
    };
  }),
];

export function costPanelTemplates(currency: string | null): PanelTemplate[] {
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  return COST_REPORT_METRICS.map((metric) => ({
    key: `cost-report-${metric}`,
    topic: "cost",
    admin: true,
    panel: {
      kind: "cost_report",
      metric,
      width: 1,
      scope: "global",
      days: 30,
      currency: currency && /^[A-Z]{3}$/.test(currency) ? currency : "USD",
      timezone,
    },
  }));
}

/** Give each draft an id the dashboard does not use yet. */
export function placePanels(
  drafts: readonly PanelDraft[],
  existing: readonly DashboardPanel[],
  random?: () => number,
): DashboardPanel[] {
  const taken = existing.map((panel) => panel.id);
  return drafts.map((draft) => {
    const id = newPanelId(taken, random);
    taken.push(id);
    return { ...draft, id };
  });
}
