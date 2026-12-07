/**
 * What a dashboard panel shows, and how a choice in its header changes it.
 *
 * A panel's header reads as a sentence: *what* (a measure, failure causes or
 * materials) *by* (day, week, month, printer or the whole period) *on* (every
 * printer or one). Each choice maps onto exactly one stored panel shape, so the
 * header can never produce a panel the server would refuse.
 */
import type { BusinessMetric, BusinessMetricRow } from "@/lib/api/analytics";
import type {
  DashboardMeasure,
  DashboardPanel,
  PanelWidth,
  PrinterMeasure,
  TrendPanel,
} from "@/lib/api/dashboards";
import { formatCurrency } from "@/lib/currency";
import { formatNumber } from "@/lib/format";
import { uiText, type MessageKey } from "@/lib/locale";

export type PanelSubject = DashboardMeasure | "failure_causes" | "materials";
export type PanelGrouping = "day" | "week" | "month" | "printer" | "total";

export const MEASURES: readonly DashboardMeasure[] = [
  "completed_prints",
  "failed_prints",
  "success_rate",
  "print_hours",
  "filament_kg",
  "print_cost",
];
export const SUBJECTS: readonly PanelSubject[] = [...MEASURES, "failure_causes", "materials"];
const GROUPINGS: readonly PanelGrouping[] = ["day", "week", "month", "printer", "total"];

const SUBJECT_LABELS = {
  completed_prints: "dashboards.completedPrints",
  failed_prints: "dashboards.failedPrints",
  success_rate: "dashboards.successRate",
  print_hours: "dashboards.printHours",
  filament_kg: "dashboards.filament",
  print_cost: "dashboards.cost",
  failure_causes: "dashboards.failureCauses",
  materials: "dashboards.materials",
} satisfies Record<PanelSubject, MessageKey>;

const GROUPING_LABELS = {
  day: "dashboards.byDay",
  week: "dashboards.byWeek",
  month: "dashboards.byMonth",
  printer: "dashboards.byPrinter",
  total: "dashboards.wholePeriod",
} satisfies Record<PanelGrouping, MessageKey>;

export function subjectLabel(subject: PanelSubject) {
  return uiText(SUBJECT_LABELS[subject]);
}

export function groupingLabel(grouping: PanelGrouping) {
  return uiText(GROUPING_LABELS[grouping]);
}

function isPrinterMeasure(measure: DashboardMeasure): measure is PrinterMeasure {
  return measure !== "print_hours";
}

export function subjectOf(panel: DashboardPanel): PanelSubject {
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
export function groupingsFor(subject: PanelSubject): readonly PanelGrouping[] {
  if (subject === "failure_causes" || subject === "materials") return [];
  return subject === "print_hours" ? GROUPINGS.filter((g) => g !== "printer") : GROUPINGS;
}

/** The printer a panel is narrowed to; `undefined` when it compares printers instead. */
export function printerOf(panel: DashboardPanel): number | null | undefined {
  return panel.kind === "by_printer" ? undefined : panel.printer_id;
}

function measurePanel(
  base: { id: string; width: PanelWidth },
  measure: DashboardMeasure,
  grouping: PanelGrouping,
  printerId: number | null,
  chart: TrendPanel["chart"],
): DashboardPanel {
  if (grouping === "total") return { ...base, kind: "figure", measure, printer_id: printerId };
  if (grouping === "printer" && isPrinterMeasure(measure))
    return { ...base, kind: "by_printer", measure };
  const step = grouping === "printer" ? "day" : grouping;
  return { ...base, kind: "trend", measure, step, chart, printer_id: printerId };
}

function chartOf(panel: DashboardPanel): TrendPanel["chart"] {
  return panel.kind === "trend" ? panel.chart : "line";
}

export function withSubject(panel: DashboardPanel, subject: PanelSubject): DashboardPanel {
  const base = { id: panel.id, width: panel.width };
  const printerId = printerOf(panel) ?? null;
  if (subject === "failure_causes" || subject === "materials")
    return { ...base, kind: subject, printer_id: printerId };
  const grouping = groupingOf(panel) ?? "day";
  return measurePanel(base, subject, grouping, printerId, chartOf(panel));
}

export function withGrouping(panel: DashboardPanel, grouping: PanelGrouping): DashboardPanel {
  if (!("measure" in panel)) return panel;
  return measurePanel(
    { id: panel.id, width: panel.width },
    panel.measure,
    grouping,
    printerOf(panel) ?? null,
    chartOf(panel),
  );
}

export function withPrinter(panel: DashboardPanel, printerId: number | null): DashboardPanel {
  return panel.kind === "by_printer" ? panel : { ...panel, printer_id: printerId };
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
  if (!known) return measure === "success_rate" ? null : 0;
  return measure === "success_rate" ? numerator / denominator : sum;
}

/** The measure over the given rows: a sum, or a pooled rate; null when a rate has nothing to rate. */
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
        return sum("total_cost");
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
      return `${formatNumber(value, { maximumFractionDigits: 1 })} h`;
    case "filament_kg":
      return `${formatNumber(value, { maximumFractionDigits: 2 })} kg`;
    case "print_cost":
      return currency
        ? formatCurrency(value, currency)
        : formatNumber(value, { maximumFractionDigits: 2 });
    default:
      return formatNumber(value, { maximumFractionDigits: 0 });
  }
}

/* --------------------------------------------------------------------------
 * The panels offered in "Add panels"
 * ------------------------------------------------------------------------ */

export type PanelTopic = "production" | "quality" | "cost" | "materials";
export const TOPICS: readonly PanelTopic[] = ["production", "quality", "cost", "materials"];

type WithoutId<T> = T extends unknown ? Omit<T, "id"> : never;
export type PanelDraft = WithoutId<DashboardPanel>;

export interface PanelTemplate {
  key: string;
  topic: PanelTopic;
  note: MessageKey;
  panel: PanelDraft;
}

export const PANEL_TEMPLATES: readonly PanelTemplate[] = [
  {
    key: "completed-trend",
    topic: "production",
    note: "dashboards.note.completedTrend",
    panel: {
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
    note: "dashboards.note.againstBefore",
    panel: { kind: "figure", measure: "print_hours", printer_id: null, width: 1 },
  },
  {
    key: "completed-by-printer",
    topic: "production",
    note: "dashboards.note.byPrinter",
    panel: { kind: "by_printer", measure: "completed_prints", width: 1 },
  },
  {
    key: "success-by-printer",
    topic: "quality",
    note: "dashboards.note.byPrinter",
    panel: { kind: "by_printer", measure: "success_rate", width: 1 },
  },
  {
    key: "failure-causes",
    topic: "quality",
    note: "dashboards.note.failureCauses",
    panel: { kind: "failure_causes", printer_id: null, width: 1 },
  },
  {
    key: "success-trend",
    topic: "quality",
    note: "dashboards.note.successTrend",
    panel: {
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
    note: "dashboards.note.againstBefore",
    panel: { kind: "figure", measure: "failed_prints", printer_id: null, width: 1 },
  },
  {
    key: "cost-trend",
    topic: "cost",
    note: "dashboards.note.costTrend",
    panel: {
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
    note: "dashboards.note.againstBefore",
    panel: { kind: "figure", measure: "print_cost", printer_id: null, width: 1 },
  },
  {
    key: "cost-by-printer",
    topic: "cost",
    note: "dashboards.note.byPrinter",
    panel: { kind: "by_printer", measure: "print_cost", width: 1 },
  },
  {
    key: "materials",
    topic: "materials",
    note: "dashboards.note.materials",
    panel: { kind: "materials", printer_id: null, width: 1 },
  },
  {
    key: "filament-trend",
    topic: "materials",
    note: "dashboards.note.filamentTrend",
    panel: {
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
    note: "dashboards.note.byPrinter",
    panel: { kind: "by_printer", measure: "filament_kg", width: 1 },
  },
];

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
