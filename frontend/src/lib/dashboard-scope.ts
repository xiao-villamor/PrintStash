/** What a dashboard panel is narrowed to, as catalog query filters. */
import type { AnalyticsPanel, CostReportPanel } from "@/lib/api/dashboards";
import type { ReportFilters } from "@/lib/api/cost-reports";

/** Null reads every printer, collection or material. */
export interface PanelScope {
  printer: number | null;
  collection: number | null;
  material: string | null;
}

export const UNSCOPED: PanelScope = { printer: null, collection: null, material: null };

export function panelScope(panel: AnalyticsPanel): PanelScope {
  return {
    printer: panel.kind === "by_printer" || panel.kind === "printers" ? null : panel.printer_id,
    collection: panel.collection_id,
    material: panel.material_type,
  };
}

export function costReportFilters(
  { days, currency, timezone }: CostReportPanel,
  end: Date,
): ReportFilters {
  return {
    currency,
    timezone,
    start: new Date(end.getTime() - days * 86_400_000).toISOString(),
    end: end.toISOString(),
  };
}

export function scopeFilters(scope: PanelScope) {
  return {
    printer: scope.printer === null ? undefined : String(scope.printer),
    collection: scope.collection === null ? undefined : String(scope.collection),
    material: scope.material ?? undefined,
  };
}
