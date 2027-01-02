import type { PrintJobRead } from "@/types";

const UNSEEN_ENDS: ReadonlySet<string> = new Set([
  "dispatch_outcome_unknown",
  "provider_job_disappeared",
  "print_end_unexplained",
]);

/** Whether a job is stored as failed only because nobody saw how it ended. */
export function hasUnknownOutcome({ state, error }: Pick<PrintJobRead, "state" | "error">) {
  return state === "failed" && error !== null && UNSEEN_ENDS.has(error);
}
