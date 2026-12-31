import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  markedBytesOf,
  removedSnapshotsOf,
  retentionPreviewOf,
  startSnapshotRetention,
  type RetentionCleanup,
  type RetentionPolicy,
  type RetentionPreview,
  type RetentionRequest,
} from "@/lib/api/snapshot-retention";
import type { SnapshotRepository } from "@/lib/api/snapshots";
import { useAuth } from "@/lib/auth-context";
import { ApiError } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { snapshotKeys } from "@/lib/queries/settings-snapshots";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { waitForImportJob } from "@/lib/task-center";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import { useLatest } from "@/lib/use-latest";
import type { JobStatus } from "@/types";

const JOB_WAIT_MS = 24 * 60 * 60_000;

export interface RetentionPlan {
  repositoryId: string;
  revision: number;
  policy: RetentionPolicy;
  preview: RetentionPreview;
  validUntil: number;
}

function validUntil(job: JobStatus, preview: RetentionPreview): number {
  const madeAt = parseApiInstant(job.finished_at ?? job.updated_at);
  const expiresAt = parseApiInstant(preview.expires_at);
  if (madeAt === null || expiresAt === null) throw new Error("rustic_retention_result_invalid");
  return Date.now() + expiresAt.getTime() - madeAt.getTime();
}

export function useRetentionCommands() {
  const client = useQueryClient();
  const { user } = useAuth();
  const admin = useLatest(!!user?.is_superuser);
  const [pending, setPending] = useState<RetentionRequest["action"] | null>(null);
  const lifecycle = useCommandLifecycle({ onSessionChange: () => setPending(null) });

  async function run(
    repositoryId: string,
    body: RetentionRequest,
    title: string,
  ): Promise<JobStatus> {
    const session = getSessionVersion();
    const controller = lifecycle.begin();
    setPending(body.action);
    function assertCurrent() {
      requireSessionVersion(session);
      controller.signal.throwIfAborted();
      if (!admin.current) throw new ApiError(403, "forbidden", "forbidden");
    }
    try {
      assertCurrent();
      const accepted = await startSnapshotRetention(repositoryId, body, controller);
      assertCurrent();
      const finished = waitForImportJob(accepted.job_id, title, JOB_WAIT_MS);
      void client.invalidateQueries({ queryKey: snapshotKeys.overview });
      const job = await finished;
      assertCurrent();
      if (job.state !== "completed") throw new Error(job.error ?? "rustic_interrupted");
      return job;
    } finally {
      void client.invalidateQueries({ queryKey: snapshotKeys.all });
      if (lifecycle.end(controller)) setPending(null);
    }
  }

  async function cleanUp(plan: RetentionPlan, action: RetentionCleanup, title: string) {
    const { repositoryId, revision, policy } = plan;
    const { forget, prune } = plan.preview;
    const review = action === "forget" ? forget : prune.status === "ready" ? prune : null;
    if (review === null) throw new Error("rustic_retention_prune_not_ready");
    return run(
      repositoryId,
      { revision, action, ...policy, token: review.token, confirmed: true },
      title,
    );
  }

  return {
    pending,
    preview: async (
      { id: repositoryId, revision }: SnapshotRepository,
      policy: RetentionPolicy,
      title: string,
    ): Promise<RetentionPlan> => {
      const job = await run(repositoryId, { revision, action: "preview", ...policy }, title);
      const preview = retentionPreviewOf(job);
      return { repositoryId, revision, policy, preview, validUntil: validUntil(job, preview) };
    },
    forget: async (plan: RetentionPlan, title: string): Promise<number> =>
      removedSnapshotsOf(await cleanUp(plan, "forget", title)),
    prune: async (plan: RetentionPlan, title: string): Promise<number> =>
      markedBytesOf(await cleanUp(plan, "prune", title)),
  };
}
