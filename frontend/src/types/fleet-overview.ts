import type { PrintJobState, PrinterStatus } from "./printers";

interface WorkshopPrinter {
  id: number;
  name: string;
}

interface WorkshopJob {
  id: number;
  state: PrintJobState;
  model: { id: number; name: string; thumbnail_url: string | null } | null;
  start_at?: string | null;
}

export interface WorkshopIncident {
  kind:
    | "failure_suspected"
    | "dispatch_outcome_unknown"
    | "paused"
    | "error"
    | "pending_release"
    | "blocked";
  updated_at: string;
  printer: WorkshopPrinter | null;
  job: WorkshopJob | null;
}

export interface WorkshopRun {
  printer: WorkshopPrinter;
  status: PrinterStatus;
  progress: number | null;
  observed_at: string | null;
  estimated_finish_at: string | null;
  current_job: WorkshopJob | null;
  next_job: WorkshopJob | null;
}

export interface WorkshopFleet {
  has_printers: boolean;
  attention: WorkshopIncident[];
  running: WorkshopRun[];
}
