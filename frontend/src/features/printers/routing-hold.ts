import { startTime } from "@/features/printers/start-schedule";
import { parseApiInstant } from "@/lib/format";
import { knownUiText, uiText } from "@/lib/locale";
import type { PrintJobRead } from "@/types";

export const MANUAL_SOFT_DRAIN = "Manual soft drain";
const COMMAND_REFUSALS = new Set(["bambu_commands_unauthorized", "bambu_command_not_accepted"]);

/** Who or what stopped new jobs on a printer. */
export function drainReasonText(reason: string | null): string {
  if (!reason) return uiText("printers.hold.noNewJobs");
  if (reason === MANUAL_SOFT_DRAIN) return uiText("fleet.manualSoftDrain");
  if (COMMAND_REFUSALS.has(reason)) return knownUiText(reason);
  const hold = /^Operator hold after job ([1-9]\d*)$/.exec(reason);
  return hold ? uiText("fleet.operatorHoldAfterJob", { jobId: hold[1] }) : reason;
}

/** Why a queued job waits. A busy printer and one that is away need different words. */
export function blockedReasonText(reason: string, status: string | undefined): string {
  if (reason === "printer_unavailable") {
    if (status === "offline") return uiText("queue.waitingOffline");
    if (status === "printing" || status === "paused") return uiText("queue.waitingPrint");
  }
  return knownUiText(reason);
}

const MAINTENANCE_REFUSALS = new Set([
  null,
  "printer_unavailable",
  "default_printer_unavailable",
  "no_eligible_printer",
  "no_machine_compatible_printer",
]);

/** The printer a job waits for by name, when that printer is away, busy or in maintenance. */
export function waitingForPrinter(
  reason: string | null,
  printer: { name: string; status?: string } | undefined,
  maintenanceUntil?: string | null,
): { title: string; detail: string } | null {
  if (!printer) return null;
  const title = uiText("queue.waitingFor", { printer: printer.name });
  const ends = parseApiInstant(maintenanceUntil);
  if (ends && MAINTENANCE_REFUSALS.has(reason))
    return { title, detail: uiText("queue.maintenanceUntil", { when: startTime(ends) }) };
  if (reason !== "printer_unavailable") return null;
  if (printer.status === "offline") return { title, detail: uiText("queue.printerAway") };
  if (printer.status === "printing" || printer.status === "paused")
    return { title, detail: uiText("queue.printerBusy") };
  return null;
}

/** What a queued job waits for: its printer, or the group any of whose printers may take it. */
export function queuedWait(
  job: Pick<PrintJobRead, "blocked_reason" | "target_group" | "waits_for_maintenance_until">,
  printer: { name: string; status: string } | undefined,
) {
  const until = job.waits_for_maintenance_until;
  const group = until && job.target_group ? { name: job.target_group } : undefined;
  return waitingForPrinter(job.blocked_reason, printer ?? group, until);
}

/** The short name of what keeps the queue off a printer, the same on every screen. */
export function routingHold(printer: {
  maintenance?: boolean;
  pending_operator_release?: boolean;
  drain_mode?: boolean;
}): string | null {
  if (printer.maintenance) return uiText("Maintenance");
  if (printer.pending_operator_release) return uiText("printers.hold.part");
  if (printer.drain_mode) return uiText("printers.hold.noNewJobs");
  return null;
}
