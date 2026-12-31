import { useEffect, useSyncExternalStore } from "react";

import { startImportJobSync, subscribeTasks, taskForJob, type TaskItem } from "@/lib/task-center";

/** The background task that builds an export, followed while the view is open. */
export function useExportTask(jobId: string): TaskItem | undefined {
  useEffect(() => startImportJobSync(), []);
  return useSyncExternalStore(subscribeTasks, () => taskForJob(jobId));
}
