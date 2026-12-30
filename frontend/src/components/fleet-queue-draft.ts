import { jobStartDraft, type StartDraft } from "@/features/printers/start-schedule";
import type { CompatibilityPolicy, JobPriority, PrintJobRead, RoutingStrategy } from "@/types";

export interface QueueEditDraft {
  start: StartDraft;
  strategy: RoutingStrategy;
  printerId: string;
  priority: JobPriority;
  targetGroup: string;
  compatibilityPolicy: CompatibilityPolicy;
  reselectedOverride?: boolean;
  queuePosition: string;
  /** The place it had when the edit began. Saving it unchanged moves nothing. */
  startedAt: number;
}

export function editDraft(job: PrintJobRead, position: number): QueueEditDraft {
  return {
    start: jobStartDraft(job),
    strategy: job.routing_strategy,
    printerId: job.printer_id == null ? "" : String(job.printer_id),
    priority: job.priority ?? "normal",
    targetGroup: job.target_group ?? "",
    compatibilityPolicy: job.compatibility_policy ?? "safe",
    queuePosition: String(position),
    startedAt: position,
  };
}
