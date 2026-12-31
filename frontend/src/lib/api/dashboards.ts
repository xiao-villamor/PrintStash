import type { JsonValue } from "@/types/json";
import { getJson, requestApi, sendAction, sendJson, type GetJsonOptions } from "@/lib/api/request";

/** What a trend or a figure counts. */
export type DashboardMeasure =
  | "completed_prints"
  | "failed_prints"
  | "success_rate"
  | "print_hours"
  | "filament_kg"
  | "print_cost";
/** The measures the catalog totals per printer; print hours are not among them. */
export type PrinterMeasure = Exclude<DashboardMeasure, "print_hours">;
export type PanelWidth = 1 | 2 | 3;
export type TrendStep = "day" | "week" | "month";

/** Catalog metrics without a dedicated panel kind; each is drawn by `lib/catalog-panels`. */
export type CatalogMetric =
  | "cost_per_completed_print"
  | "effective_cost_per_kg"
  | "failed_waste"
  | "duration_accuracy"
  | "filament_accuracy"
  | "queue_wait"
  | "dispatch_retries"
  | "between_failures"
  | "printer_utilization"
  | "since_maintenance"
  | "top_models"
  | "reprint_rate"
  | "unprinted_models"
  | "printed_revisions"
  | "collection_totals"
  | "library_growth"
  | "spool_consumption"
  | "thermal_stability"
  | "thermal_deviation"
  | "heatup_time";

/** How a list panel orders its rows. */
export interface ListOrder {
  sort_by: "value" | "name";
  direction: "asc" | "desc";
}

interface PanelLayout {
  id: string;
  /** Columns of the three-column grid. */
  width: PanelWidth;
}

interface PanelBase extends PanelLayout {
  collection_id: number | null;
  material_type: string | null;
}
export interface TrendPanel extends PanelBase {
  kind: "trend";
  measure: DashboardMeasure;
  step: TrendStep;
  chart: "line" | "bars";
  printer_id: number | null;
}
export interface FigurePanel extends PanelBase {
  kind: "figure";
  measure: DashboardMeasure;
  printer_id: number | null;
}
export interface PrinterPanel extends PanelBase, ListOrder {
  kind: "by_printer";
  measure: PrinterMeasure;
}
export interface FailureCausesPanel extends PanelBase, ListOrder {
  kind: "failure_causes";
  printer_id: number | null;
}
export interface MaterialsPanel extends PanelBase, ListOrder {
  kind: "materials";
  printer_id: number | null;
}
/** The period's headline figures in one strip. */
export interface SummaryPanel extends PanelBase {
  kind: "summary";
  printer_id: number | null;
}
/** Every printer against the fleet's success rate. */
export interface FleetPanel extends PanelBase {
  kind: "printers";
}
export interface CatalogPanel extends PanelBase, ListOrder {
  kind: "catalog";
  metric: CatalogMetric;
  printer_id: number | null;
}
export type AnalyticsPanel =
  | TrendPanel
  | FigurePanel
  | PrinterPanel
  | FailureCausesPanel
  | MaterialsPanel
  | SummaryPanel
  | FleetPanel
  | CatalogPanel;

export const COST_REPORT_METRICS = [
  "attempt_energy",
  "manufacturing",
  "loss",
  "delivery",
  "period_expenses",
] as const;
export type CostReportMetric = (typeof COST_REPORT_METRICS)[number];

export interface CostReportPanel extends PanelLayout {
  kind: "cost_report";
  metric: CostReportMetric;
  scope: "global";
  days: number;
  currency: string;
  timezone: string;
}

export type DashboardPanel = AnalyticsPanel | CostReportPanel;

export interface Dashboard {
  id: number;
  name: string;
  panels: DashboardPanel[];
  created_at: string;
  updated_at: string;
}

const URL = "/api/v1/analytics/dashboards";

export const listDashboards = (options?: GetJsonOptions) => getJson<Dashboard[]>(URL, options);
export const createDashboard = (name: string, panels: DashboardPanel[] = []) =>
  sendJson<Dashboard>(URL, "POST", { name, panels });
export const updateDashboard = (
  id: number,
  change: { name: string } | { panels: DashboardPanel[]; expected_updated_at: string },
) => sendJson<Dashboard>(`${URL}/${id}`, "PATCH", change);
export const deleteDashboard = (id: number) => sendAction(`${URL}/${id}`, "DELETE");

/** A printer or collection a file's panels read, and the one here it most likely means. */
export interface SubjectPreview {
  id: number;
  name: string | null;
  match: { id: number; name: string } | null;
}
export interface DashboardImportPreview {
  name: string;
  panels: DashboardPanel[];
  printers: SubjectPreview[];
  collections: SubjectPreview[];
}
/** What a subject of the file becomes; null reads every one of its kind. */
export interface SubjectChoice {
  source: number;
  target: number | null;
}

/** A dashboard as the server writes it to a file; only its name is read here. */
export interface DashboardFile {
  [field: string]: JsonValue;
  name: string;
}

export const exportDashboard = (id: number | "overview") =>
  getJson<DashboardFile>(`${URL}/${id}/export`);
/** `file` is whatever a person picked; the server decides whether it is a dashboard. */
export const previewDashboardImport = (file: JsonValue) =>
  sendJson<DashboardImportPreview>(`${URL}/import/preview`, "POST", file);
export const importDashboard = (request: {
  file: JsonValue;
  name: string;
  printers: SubjectChoice[];
  collections: SubjectChoice[];
}) => sendJson<Dashboard>(`${URL}/import`, "POST", request);

/** The user's overview: their own panels, or the default ones until they change it. */
export interface Overview {
  panels: DashboardPanel[];
  customized: boolean;
}

const OVERVIEW = `${URL}/overview`;

export const getOverview = (options?: GetJsonOptions) => getJson<Overview>(OVERVIEW, options);
export const saveOverview = (panels: DashboardPanel[]) =>
  sendJson<Overview>(OVERVIEW, "PUT", { panels });
/** Forget the user's arrangement; answers with the default overview. */
export const resetOverview = () => requestApi<Overview>(OVERVIEW, { method: "DELETE" });
