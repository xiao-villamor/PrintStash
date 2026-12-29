import { startTime } from "@/features/printers/start-schedule";
import { finiteReading } from "@/features/printers/telemetry";
import { currentLocale } from "@/lib/locale";
import type { FleetSummary } from "@/types";

const MINUTE = 60_000;
type FleetRow = FleetSummary["printers"][number];

/** “14:30” today, “Tue 02:00” on another day. Null while the printer names no end. */
export function finishTime(
  remainingMinutes: number | null | undefined,
  now = new Date(),
): string | null {
  const minutes = finiteReading(remainingMinutes);
  if (minutes === null || minutes <= 0) return null;
  const end = new Date(now.getTime() + minutes * MINUTE);
  if (end.toDateString() !== now.toDateString()) return startTime(end, now);
  return new Intl.DateTimeFormat(currentLocale(), {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(end);
}

function canBeFree(row: FleetRow): boolean {
  return !row.drain_mode && !row.maintenance && !row.pending_operator_release;
}

/** The printer that frees up first with nothing queued for it. Null while one is free now. */
export function nextFreePrinter(rows: readonly FleetRow[]): FleetRow | null {
  const usable = rows.filter(canBeFree);
  if (usable.some((row) => row.status === "ready" && row.current_job_id === null)) return null;
  return usable
    .filter(
      (row) =>
        row.status === "printing" && row.next_job_id === null && (row.remaining_minutes ?? 0) > 0,
    )
    .reduce<FleetRow | null>(
      (first, row) =>
        first === null || (row.remaining_minutes ?? 0) < (first.remaining_minutes ?? 0)
          ? row
          : first,
      null,
    );
}
