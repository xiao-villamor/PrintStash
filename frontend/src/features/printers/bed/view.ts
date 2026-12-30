import type { FleetSummary, PrintJobRead } from "@/types";

export type FleetRow = FleetSummary["printers"][number];

/** What a person in front of the printer can be told, and whether there is a bed to confirm. */
export type BedView =
  | { kind: "waiting"; prints: PrintJobRead[] }
  | { kind: "busy"; reported: "printing" | "paused" | "silent" }
  | { kind: "free" };

function busyState({ status, current_job_id }: FleetRow) {
  if (status === "printing" || status === "paused") return status;
  if (current_job_id === null) return null;
  return status === "offline" ? "silent" : "printing";
}

/** A printer that prints again has a free bed, whatever print was left unconfirmed. */
export function bedView(row: FleetRow, jobs: readonly PrintJobRead[]): BedView {
  const reported = busyState(row);
  if (reported) return { kind: "busy", reported };
  const prints = jobs.filter(
    (job) => job.printer_id === row.printer_id && job.operator_gate_state === "pending",
  );
  return prints.length > 0 ? { kind: "waiting", prints } : { kind: "free" };
}

/** What the queue does with this printer once its bed is confirmed. */
export type NextPrint =
  | { kind: "none" | "drained" | "maintenance" }
  | { kind: "ready" | "offline" | "error"; name: string }
  | { kind: "scheduled"; name: string; at: string }
  | { kind: "held" | "blocked"; name: string; code: string };

const SETTLED_BY_THE_NEXT_PASS: ReadonlySet<string> = new Set([
  "bed_release_required",
  "printer_unavailable",
]);

export function nextPrint(row: FleetRow, jobs: readonly PrintJobRead[]): NextPrint {
  if (row.drain_mode) return { kind: "drained" };
  if (row.maintenance) return { kind: "maintenance" };
  if (row.next_job_id === null || row.next_job_name === null) return { kind: "none" };
  const name = row.next_job_name;
  const job = jobs.find(({ id }) => id === row.next_job_id);
  if (job?.hold_reason) return { kind: "held", name, code: job.hold_reason };
  if (row.next_start_at) return { kind: "scheduled", name, at: row.next_start_at };
  if (row.status === "offline" || row.status === "error") return { kind: row.status, name };
  if (job?.blocked_reason && !SETTLED_BY_THE_NEXT_PASS.has(job.blocked_reason))
    return { kind: "blocked", name, code: job.blocked_reason };
  return { kind: "ready", name };
}
