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

export function changesDestination(draft: QueueEditDraft, job: PrintJobRead): boolean {
  if (draft.strategy !== job.routing_strategy) return true;
  return draft.strategy === "manual"
    ? Number(draft.printerId) !== job.printer_id
    : (draft.targetGroup.trim() || null) !== (job.target_group ?? null);
}
