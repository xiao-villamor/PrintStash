/** A print attempt's planned and printer-reported spools (`/schemas/print_spools.py`). */

/** One planned spool. `tool_index: null` is one spool for the whole print. */
export interface PlannedSpoolRead {
  tool_index: number | null;
  spool_id: number;
  spool_name: string | null;
  spool_filament_id: number | null;
}

/** A spool a printer-side provider tracked during the run. Never tool-attributed. */
export interface ReportedSpoolRead {
  provider: string;
  spool_id: number;
  spool_name: string | null;
  spool_filament_id: number | null;
}

export interface PrintJobSpoolsRead {
  selection_target?: string | null;
  planned: PlannedSpoolRead[];
  reported: ReportedSpoolRead[];
}

export interface PlannedSpoolWrite {
  tool_index: number | null;
  spool_id: number;
  spool_name: string | null;
  spool_filament_id: number | null;
}
