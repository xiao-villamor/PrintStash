import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { getPreviewActivity } from "@/lib/api/work";
import { derivativeFailureCause, derivativeFailureDetail } from "@/lib/derivative-failures";
import { queryKeys } from "@/lib/query-client";
import {
  lowerBaseline,
  previewProgress,
  previewRunActivity,
  settledPreviews,
  type SettledPreviews,
} from "@/lib/preview-activity";
import { uiMessage } from "@/lib/locale";
import { useLibraryStartup } from "@/lib/library-startup-context";
import { createTask, updateTask } from "@/lib/task-center";

const BUSY_MS = 4_000;
const IDLE_MS = 30_000;

/**
 * Shows image preparation across the library (covers and multi-angle sets)
 * as one Task, so an import or a scan that leaves hundreds of them behind is not
 * silent. Counts include the backlog before Jobs enter the bounded queue, and
 * cover only this run: previews that were settled when it began are left out.
 * The Task is ambient: it is not kept across a reload, since nothing could
 * resume it.
 */
export function PreviewActivityTracker({ enabled }: { enabled: boolean }) {
  const startup = useLibraryStartup();
  const jobs = useQuery({
    queryKey: queryKeys.previewActivity,
    queryFn: ({ signal }) => getPreviewActivity({ signal }),
    enabled: enabled && startup.canLoad("activity"),
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: (query) =>
      query.state.data !== undefined && query.state.data.remaining > 0 ? BUSY_MS : IDLE_MS,
  });
  const run = useRef<{
    id: string;
    failureBaseline: number | null;
    baseline: SettledPreviews;
  } | null>(null);
  // The settled counts from the last idle poll, which a run that starts next is measured from.
  const idle = useRef<SettledPreviews | null>(null);
  const lastObservedFailureAt = useRef<number | null | undefined>(undefined);

  useEffect(() => {
    if (!enabled || jobs.data === undefined) return;
    const { remaining, latest_failure: failure } = jobs.data;
    const failureAt = failure ? Date.parse(failure.at) : null;
    const previouslyObservedFailureAt = lastObservedFailureAt.current;
    lastObservedFailureAt.current = failureAt;
    if (remaining > 0) {
      // A run first seen mid-way, such as after a reload, starts from what is settled now.
      const baseline = lowerBaseline(
        run.current?.baseline ?? idle.current ?? settledPreviews(jobs.data),
        jobs.data,
      );
      const patch = {
        status: "running",
        ...previewProgress(previewRunActivity(jobs.data, baseline)),
      } as const;
      if (run.current === null) {
        run.current = {
          id: createTask({
            title: uiMessage("Preparing previews"),
            ambient: true,
            ...patch,
          }),
          // The failure stamp covers the entire library, including earlier runs.
          failureBaseline:
            previouslyObservedFailureAt === undefined ? failureAt : previouslyObservedFailureAt,
          baseline,
        };
      } else {
        run.current.baseline = baseline;
        updateTask(run.current.id, patch);
      }
    } else if (run.current !== null) {
      const { failureBaseline } = run.current;
      const progress = previewProgress(
        previewRunActivity(jobs.data, lowerBaseline(run.current.baseline, jobs.data)),
      );
      const newFailure =
        failureAt !== null && (failureBaseline === null || failureAt > failureBaseline)
          ? failure
          : null;
      updateTask(run.current.id, {
        ...progress,
        status: newFailure ? "failed" : "completed",
        detail: newFailure
          ? derivativeFailureDetail(derivativeFailureCause(newFailure.reason))
          : progress.detail,
      });
      run.current = null;
    }
    if (remaining === 0) idle.current = settledPreviews(jobs.data);
  }, [enabled, jobs.data]);

  return null;
}
