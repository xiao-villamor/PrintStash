import type { Bed, BedPrint } from "@/lib/api/bed-labels";

/** What a person in front of the printer can be told, and whether there is a bed to confirm. */
export type BedView =
  | { kind: "waiting"; prints: BedPrint[] }
  | { kind: "busy"; reported: "printing" | "paused" | "silent" }
  | { kind: "free" };

function busyState({ status, has_current_print }: Bed) {
  if (status === "printing" || status === "paused") return status;
  if (!has_current_print) return null;
  return status === "offline" ? "silent" : "printing";
}

/** A printer that prints again has a free bed, whatever print was left unconfirmed. */
export function bedView(bed: Bed): BedView {
  const reported = busyState(bed);
  if (reported) return { kind: "busy", reported };
  return bed.prints.length > 0 ? { kind: "waiting", prints: bed.prints } : { kind: "free" };
}

/** What the queue does with this printer once its bed is confirmed. */
export type NextStart =
  | { kind: "none" | "drained" | "maintenance" | "ready" | "offline" | "error" }
  | { kind: "scheduled"; at: string }
  | { kind: "held" | "blocked"; code: string };

const SETTLED_BY_THE_NEXT_PASS: ReadonlySet<string> = new Set([
  "bed_release_required",
  "printer_unavailable",
]);

export function nextStart({ status, paused_queue, maintenance, next_print }: Bed): NextStart {
  if (paused_queue) return { kind: "drained" };
  if (maintenance) return { kind: "maintenance" };
  if (next_print === null) return { kind: "none" };
  const { hold_reason, start_at, blocked_reason } = next_print;
  if (hold_reason) return { kind: "held", code: hold_reason };
  if (start_at) return { kind: "scheduled", at: start_at };
  if (status === "offline" || status === "error") return { kind: status };
  if (blocked_reason && !SETTLED_BY_THE_NEXT_PASS.has(blocked_reason))
    return { kind: "blocked", code: blocked_reason };
  return { kind: "ready" };
}

/** The name without the extension a printer needs and a person does not. */
export function printTitle(name: string): string {
  return name.replace(/(?:\.gcode)?\.(?:gcode|bgcode|gco|g|3mf|ufp)$/i, "") || name;
}
