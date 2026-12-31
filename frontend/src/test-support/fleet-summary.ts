import type { FleetSummary, PrinterRead } from "@/types";

export type FleetRow = FleetSummary["printers"][number];

/** The row `GET /api/v1/fleet/summary` reports for a printer with nothing assigned. */
export function aFleetRow(printer: PrinterRead, override: Partial<FleetRow> = {}): FleetRow {
  return {
    printer_id: printer.id,
    name: printer.name,
    status: printer.status,
    progress: null,
    remaining_minutes: null,
    group: printer.group,
    loaded_slots: [],
    loaded_material_slots: [],
    telemetry: null,
    power: null,
    nozzle_diameter_mm: null,
    current_job_id: null,
    current_job_name: null,
    current_priority: null,
    next_job_id: null,
    next_job_name: null,
    next_priority: null,
    next_start_at: null,
    drain_mode: printer.drain_mode ?? false,
    maintenance: false,
    pending_operator_release: false,
    failure_suspected: false,
    ...override,
  };
}

export function aFleetSummary(rows: FleetRow[]): FleetSummary {
  return {
    total_printers: rows.length,
    queued_jobs: 0,
    active_jobs: 0,
    draining_printers: rows.filter((row) => row.drain_mode).length,
    maintenance_printers: rows.filter((row) => row.maintenance).length,
    attention_jobs: 0,
    printers: rows,
  };
}
