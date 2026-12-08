export interface PlannedSpoolSelection {
  spool_id: number;
  tool_key: string | null;
  slot_key?: string | null;
  name?: string | null;
  material?: string | null;
  color_hex?: string | null;
}

export interface PrintSpoolSnapshot extends Omit<PlannedSpoolSelection, "tool_key"> {
  tool_key?: string | null;
  catalog_key?: string | null;
}

export interface ReportedPrintSpool extends PrintSpoolSnapshot {
  provider: "spoolman" | "filaman";
}

export interface PrintSpoolHistory {
  planned_spools?: PrintSpoolSnapshot[] | null;
  reported_spools?: ReportedPrintSpool[] | null;
}
