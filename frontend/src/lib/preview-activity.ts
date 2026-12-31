import { uiMessage } from "@/lib/locale";

import type { PreviewActivity } from "@/types";

/** Library-wide preview tasks that were already settled when a run was observed. */
export type SettledPreviews = Pick<PreviewActivity, "completed" | "skipped" | "failed">;

export function settledPreviews({ completed, skipped, failed }: PreviewActivity): SettledPreviews {
  return { completed, skipped, failed };
}

/**
 * Lower the baseline to what is still settled. Rebuilding previews or retrying a
 * failure returns settled work to the queue, and that work belongs to the run.
 */
export function lowerBaseline(
  baseline: SettledPreviews,
  activity: PreviewActivity,
): SettledPreviews {
  return {
    completed: Math.min(baseline.completed, activity.completed),
    skipped: Math.min(baseline.skipped, activity.skipped),
    failed: Math.min(baseline.failed, activity.failed),
  };
}

/**
 * The server counts the whole library. A run reports only the work settled since
 * its baseline plus the work still remaining, so an import of a few files does
 * not read as preparing every preview again. `baseline` must already be lowered
 * against `activity`.
 */
export function previewRunActivity(
  activity: PreviewActivity,
  baseline: SettledPreviews,
): PreviewActivity {
  const completed = activity.completed - baseline.completed;
  const skipped = activity.skipped - baseline.skipped;
  const failed = activity.failed - baseline.failed;
  if (completed < 0 || skipped < 0 || failed < 0)
    throw new Error("Preview run baseline exceeds the observed counts");
  return {
    ...activity,
    total: activity.remaining + completed + skipped + failed,
    completed,
    skipped,
    failed,
  };
}

export function previewProgress(activity: PreviewActivity) {
  const processed = activity.total - activity.remaining;
  return {
    total: activity.total,
    processed,
    succeeded: activity.completed,
    failed: activity.failed,
    skipped: activity.skipped,
    progress: activity.total === 0 ? 100 : (processed / activity.total) * 100,
    detail: uiMessage(
      "{total} preview tasks · {completed} done · {remaining} remaining · {skipped} skipped · {failed} failed",
      {
        total: activity.total,
        completed: activity.completed,
        remaining: activity.remaining,
        skipped: activity.skipped,
        failed: activity.failed,
      },
    ),
  };
}
