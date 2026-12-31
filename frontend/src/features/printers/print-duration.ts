import { parseApiInstant } from "@/lib/format";

/** How long a run took: what was measured, or else the time between its start and its end. */
export function printDuration(run: {
  actual_duration_s?: number | null;
  started_at: string | null;
  finished_at: string | null;
}): number | null {
  if (run.actual_duration_s != null) return run.actual_duration_s;
  const start = parseApiInstant(run.started_at);
  const end = parseApiInstant(run.finished_at);
  if (!start || !end) return null;
  const seconds = (end.getTime() - start.getTime()) / 1000;
  return seconds >= 0 ? seconds : null;
}
