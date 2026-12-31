import { jsonHeaders, requestApi, type GetJsonOptions } from "@/lib/api/request";
import type { IngestJobResult, JobAccepted, JobStatus } from "@/types";

/** How long the server waits after a removal before it returns the space. */
export const PRUNE_DELAY_HOURS = 24;

export type RetentionCleanup = "forget" | "prune";

export interface RetentionPolicy {
  daily: number;
  weekly: number;
  monthly: number;
}

export interface RetentionCandidate {
  snapshot_id: string;
  created_at: string;
}

/** Exact when read. Rustic does not report in advance how much more data it will mark. */
export interface PruneReview {
  status: "ready";
  token: string;
  stored_packs: number;
  stored_bytes: number;
  marked_packs: number;
  marked_bytes: number;
}

export type PrunePreview =
  | PruneReview
  | { status: "waiting"; ready_at: string }
  | { status: "nothing_removed" }
  | { status: "check_required" };

export interface RetentionPreview {
  expires_at: string;
  protected_count: number;
  forget: { token: string; candidates: RetentionCandidate[] };
  prune: PrunePreview;
}

interface PreviewRequest extends RetentionPolicy {
  revision: number;
  action: "preview";
}

interface CleanupRequest extends RetentionPolicy {
  revision: number;
  action: RetentionCleanup;
  token: string;
  confirmed: true;
}

export type RetentionRequest = PreviewRequest | CleanupRequest;

type RetentionJobResult = IngestJobResult &
  Partial<RetentionPreview & { removed: number; marked_bytes: number }>;

export function startSnapshotRetention(
  repositoryId: string,
  body: RetentionRequest,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<JobAccepted> {
  return requestApi<JobAccepted>(
    `/api/v1/snapshots/repositories/${encodeURIComponent(repositoryId)}/retention`,
    {
      method: "POST",
      headers: jsonHeaders(),
      body: JSON.stringify(body),
      signal: options.signal,
    },
  );
}

export function retentionPreviewOf(job: JobStatus): RetentionPreview {
  const result: RetentionJobResult = job.result ?? {};
  const { expires_at, protected_count, forget, prune } = result;
  if (
    expires_at === undefined ||
    protected_count === undefined ||
    !forget?.token ||
    prune === undefined ||
    (prune.status === "ready" && !prune.token)
  )
    throw new Error("rustic_retention_result_invalid");
  return { expires_at, protected_count, forget, prune };
}

export function removedSnapshotsOf(job: JobStatus): number {
  const result: RetentionJobResult = job.result ?? {};
  if (result.removed === undefined) throw new Error("rustic_retention_result_invalid");
  return result.removed;
}

/** What a finished prune left marked, for a later one to delete. */
export function markedBytesOf(job: JobStatus): number {
  const result: RetentionJobResult = job.result ?? {};
  if (result.marked_bytes === undefined) throw new Error("rustic_retention_result_invalid");
  return result.marked_bytes;
}
