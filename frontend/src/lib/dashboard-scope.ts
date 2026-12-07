/** What a dashboard panel is narrowed to, as catalog query filters. */
import type { DashboardPanel } from "@/lib/api/dashboards";

/** Null reads every printer, collection or material. */
export interface PanelScope {
  printer: number | null;
  collection: number | null;
  material: string | null;
}

export const UNSCOPED: PanelScope = { printer: null, collection: null, material: null };

export function panelScope(panel: DashboardPanel): PanelScope {
  return {
    printer: panel.kind === "by_printer" || panel.kind === "printers" ? null : panel.printer_id,
    collection: panel.collection_id,
    material: panel.material_type,
  };
}

export function scopeFilters(scope: PanelScope) {
  return {
    printer: scope.printer === null ? undefined : String(scope.printer),
    collection: scope.collection === null ? undefined : String(scope.collection),
    material: scope.material ?? undefined,
  };
}
