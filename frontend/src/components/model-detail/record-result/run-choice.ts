import { hasUnknownOutcome } from "@/lib/print-outcome";
import type { ModelPrintJobRead, PrintJobState } from "@/types";

import { jobInstant } from "../presentation";

/** The recorded print a result is about, or one PrintStash never recorded. */
export type RunChoice = number | "unlisted";

const ENDED: ReadonlySet<PrintJobState> = new Set(["completed", "failed", "cancelled"]);

/** The prints of one revision that ran and ended, the newest first. */
export function recordedRuns(jobs: readonly ModelPrintJobRead[], fileId: number | null) {
  return jobs
    .filter(
      (job) =>
        job.file_id === fileId &&
        ENDED.has(job.state) &&
        (job.can_review || job.started_at !== null || job.source === "manual"),
    )
    .sort((a, b) => Date.parse(jobInstant(b)) - Date.parse(jobInstant(a)));
}

/**
 * What the dialog starts from: the one print still without an answer, if there is only one.
 * A failed print already says how it came out, so it waits for nobody, unless nobody saw it end.
 */
export function defaultRunChoice(runs: readonly ModelPrintJobRead[]): RunChoice | null {
  const answerable = runs.filter((run) => run.can_review);
  if (answerable.length === 0) return "unlisted";
  const unanswered = answerable.filter(
    (run) => !run.review && (run.state !== "failed" || hasUnknownOutcome(run)),
  );
  return unanswered.length === 1 ? unanswered[0].id : null;
}
