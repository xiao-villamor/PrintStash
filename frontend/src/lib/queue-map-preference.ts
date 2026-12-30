const QUEUE_VIEW_STORAGE_KEY = "printstash.queue.view";

export type QueueOverview = "map" | "table";

/** The view the user last chose, or null while they have not chosen one. */
export function readQueueOverview(): QueueOverview | null {
  try {
    const stored = window.localStorage.getItem(QUEUE_VIEW_STORAGE_KEY);
    return stored === "map" || stored === "table" ? stored : null;
  } catch {
    return null;
  }
}

export function rememberQueueOverview(view: QueueOverview): void {
  try {
    window.localStorage.setItem(QUEUE_VIEW_STORAGE_KEY, view);
  } catch {}
}
