import { failureCategoryLabel } from "@/lib/failure-categories";
import type { MessageKey } from "@/lib/i18n";
import { uiText } from "@/lib/locale";
import { hasUnknownOutcome } from "@/lib/print-outcome";
import type { FailureCategory, PrintJobState, PrintReviewRead, PrintVerdict } from "@/types";

/** The camera photo kept when a print ended. */
export interface FinishPhoto {
  path: string;
  title: string;
  finishedAt: string | null;
}

/** The photo of a listed print, or null when it has none to show. */
export function finishPhotoOf(
  job: { id: number; finish_photo_id?: number | null; finished_at: string | null },
  printerId: number | null,
  title: string,
): FinishPhoto | null {
  if (job.finish_photo_id == null || printerId === null) return null;
  return {
    path: `/api/v1/printers/${printerId}/jobs/${job.id}/photos/${job.finish_photo_id}`,
    title,
    finishedAt: job.finished_at,
  };
}

interface JudgedPrint {
  state: PrintJobState;
  review?: PrintReviewRead | null;
}

/** A person's answer decides; without one, what the printer reported. */
export function cameOutWell({ state, review }: JudgedPrint): boolean {
  return review ? review.verdict === "good" : state === "completed";
}

/** How a print ended: a person's answer first, then what the printer reported. */
export function judgedState(job: JudgedPrint): PrintJobState {
  if (cameOutWell(job)) return "completed";
  return job.state === "completed" ? "failed" : job.state;
}

export const OUTCOME_LABELS = {
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
  unknown: "Print outcome unknown",
  sent: "printer.outcome.sent",
  printing: "Printing",
  paused: "Paused",
  started: "Started",
  uploading: "Uploading",
  queued: "Queued",
} as const satisfies Record<PrintJobState | "unknown" | "sent", MessageKey>;

/** What a list says of a job: `sent` when only its file arrived, `unknown` when nobody saw it end. */
export type ShownOutcome = keyof typeof OUTCOME_LABELS;

type ListedJob = JudgedPrint & { error: string | null; is_print: boolean };

export function shownOutcome(job: ListedJob): ShownOutcome {
  if (!job.is_print && job.state === "completed") return "sent";
  return !job.review && hasUnknownOutcome(job) ? "unknown" : judgedState(job);
}

/** What the printer said, when a person's answer decided otherwise. */
export function overruledReport(job: ListedJob): string | null {
  if (!job.review || judgedState(job) === job.state) return null;
  if (hasUnknownOutcome(job)) return uiText("printer.outcome.unreported");
  return uiText("printer.outcome.reported", { state: uiText(OUTCOME_LABELS[job.state]) });
}

/** The answer a question starts from. A failed or stopped print seldom left a good part. */
export function suggestedVerdict({
  state,
  error = null,
  review,
}: JudgedPrint & { error?: string | null }): PrintVerdict | null {
  if (review) return review.verdict;
  if (hasUnknownOutcome({ state, error })) return null;
  return state === "failed" || state === "cancelled" ? "bad" : null;
}

/** The cause an answer starts from: the one given before, or what the printer reported. */
export function suggestedCause({
  review,
  failure_category: reported,
}: {
  review?: PrintReviewRead | null;
  failure_category?: FailureCategory | null;
}): FailureCategory | null {
  if (review) return review.failure_category;
  return reported === undefined || reported === "unknown" ? null : reported;
}

/** What a person said about a print. */
export function printReviewLabel({ verdict, failure_category: category }: PrintReviewRead) {
  if (verdict === "good") return uiText("Came out well");
  const cause = category === null ? null : failureCategoryLabel(category);
  return cause === null ? uiText("Came out badly") : `${uiText("Came out badly")} · ${cause}`;
}
