import { getJson, sendAction, sendJson, type GetJsonOptions } from "@/lib/api/request";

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

interface PanelBase {
  id: string;
  /** Columns of the three-column grid. */
  width: PanelWidth;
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
export interface PrinterPanel extends PanelBase {
  kind: "by_printer";
  measure: PrinterMeasure;
}
export interface FailureCausesPanel extends PanelBase {
  kind: "failure_causes";
  printer_id: number | null;
}
export interface MaterialsPanel extends PanelBase {
  kind: "materials";
  printer_id: number | null;
}
export type DashboardPanel =
  | TrendPanel
  | FigurePanel
  | PrinterPanel
  | FailureCausesPanel
  | MaterialsPanel;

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
  change: { name: string } | { panels: DashboardPanel[] },
) => sendJson<Dashboard>(`${URL}/${id}`, "PATCH", change);
export const deleteDashboard = (id: number) => sendAction(`${URL}/${id}`, "DELETE");
