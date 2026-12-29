import { failureCategoryLabel } from "@/lib/failure-categories";
import { uiText } from "@/lib/locale";
import type { PrintReviewRead } from "@/types";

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

/** What a person said about a print. */
export function printReviewLabel({ verdict, failure_category: category }: PrintReviewRead) {
  if (verdict === "good") return uiText("Came out well");
  const cause = category === null ? null : failureCategoryLabel(category);
  return cause === null ? uiText("Came out badly") : `${uiText("Came out badly")} · ${cause}`;
}
