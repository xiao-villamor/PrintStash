import { useState } from "react";
import { queryOptions, useQueryClient } from "@tanstack/react-query";
import type { BackupRestoreResult } from "@/lib/api/backup";
import {
  createSnapshotPassword,
  disconnectSnapshotRepository,
  downloadSnapshotExport,
  enrollSnapshotRepository,
  getSnapshotOverview,
  listPreparedSnapshots,
  listSnapshotEntries,
  restoreSnapshotExport,
  startSnapshotAction,
  unlockSnapshotRepository,
  updateSnapshotRepository,
  type SnapshotAction,
  type SnapshotActionRequest,
  type SnapshotEnrollment,
  type SnapshotOverview,
  type SnapshotRepository,
  type SnapshotRepositoryUpdate,
} from "@/lib/api/snapshots";
import { useAuth } from "@/lib/auth-context";
import { ApiError } from "@/lib/errors";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import { waitForImportJob } from "@/lib/task-center";
import { useCommandLifecycle } from "@/lib/use-command-lifecycle";
import { useLatest } from "@/lib/use-latest";
import type { JobAccepted, JobStatus } from "@/types";

export const SNAPSHOT_PAGE_SIZE = 25;
const JOB_WAIT_MS = 24 * 60 * 60_000;
const BUSY_REFRESH_MS = 5_000;

export const snapshotKeys = {
  all: ["snapshots"] as const,
  overview: ["snapshots", "overview"] as const,
  prepared: ["snapshots", "prepared"] as const,
  entries: (repositoryId: string) => ["snapshots", "entries", repositoryId] as const,
};

export function repositoryIsBusy({ latest_outcome }: SnapshotRepository): boolean {
  return latest_outcome === "queued" || latest_outcome === "publishing";
}

export function snapshotOverviewOptions() {
  return queryOptions({
    queryKey: snapshotKeys.overview,
    queryFn: ({ signal }) => getSnapshotOverview({ signal }),
    refetchInterval: ({ state }) =>
      state.data?.repositories.some(repositoryIsBusy) ? BUSY_REFRESH_MS : false,
    retry: false,
    staleTime: 0,
  });
}

export function preparedSnapshotsOptions() {
  return queryOptions({
    queryKey: snapshotKeys.prepared,
    queryFn: ({ signal }) => listPreparedSnapshots({ signal }),
    retry: false,
    staleTime: 0,
  });
}

export function snapshotEntriesOptions(repository: SnapshotRepository | null, offset: number) {
  const repositoryId = repository?.id ?? "";
  const settledJob =
    repository === null || repositoryIsBusy(repository) ? null : repository.latest_job_id;
  return queryOptions({
    queryKey: [...snapshotKeys.entries(repositoryId), offset, settledJob],
    queryFn: ({ signal }) =>
      listSnapshotEntries(repositoryId, { offset, limit: SNAPSHOT_PAGE_SIZE }, { signal }),
    placeholderData: (previous, query) =>
      query?.queryKey[2] === repositoryId ? previous : undefined,
    retry: false,
    staleTime: 0,
  });
}

export type SnapshotCommand =
  | { kind: "password" | "enroll" }
  | { kind: "update" | "unlock" | "disconnect"; repositoryId: string }
  | { kind: "action"; action: SnapshotAction; repositoryId: string; snapshotId: string | null }
  | { kind: "download" | "restore"; exportId: string };

interface CommandScope {
  signal: AbortSignal;
  assertCurrent: () => void;
}

function useSnapshotCommandScope() {
  const { user } = useAuth();
  const admin = useLatest(!!user?.is_superuser);
  const [pending, setPending] = useState<SnapshotCommand | null>(null);
  const lifecycle = useCommandLifecycle({ onSessionChange: () => setPending(null) });

  async function run<T>(
    command: SnapshotCommand,
    work: (scope: CommandScope) => Promise<T>,
  ): Promise<T> {
    const session = getSessionVersion();
    if (!admin.current) throw new ApiError(403, "forbidden", "forbidden");
    const controller = lifecycle.begin();
    setPending(command);
    function assertCurrent() {
      requireSessionVersion(session);
      controller.signal.throwIfAborted();
      if (!admin.current) throw new ApiError(403, "forbidden", "forbidden");
    }
    try {
      const result = await work({ signal: controller.signal, assertCurrent });
      assertCurrent();
      return result;
    } finally {
      if (lifecycle.end(controller)) setPending(null);
    }
  }

  return { pending, run };
}

export function useSnapshotCommands() {
  const client = useQueryClient();
  const { pending, run } = useSnapshotCommandScope();

  async function follow(
    accepted: JobAccepted,
    title: string,
    scope: CommandScope,
  ): Promise<JobStatus> {
    const finished = waitForImportJob(accepted.job_id, title, JOB_WAIT_MS);
    void client.invalidateQueries({ queryKey: snapshotKeys.overview });
    const job = await finished;
    scope.assertCurrent();
    await client.invalidateQueries({ queryKey: snapshotKeys.all });
    scope.assertCurrent();
    if (job.state !== "completed") throw new Error(job.error ?? "rustic_interrupted");
    return job;
  }

  async function refreshAfterFailure<T>(work: Promise<T>): Promise<T> {
    try {
      return await work;
    } catch (error) {
      void client.invalidateQueries({ queryKey: snapshotKeys.all });
      throw error;
    }
  }

  function start(
    repository: SnapshotRepository,
    action: SnapshotAction,
    title: string,
    snapshotId: string | null = null,
  ): Promise<JobStatus> {
    const body: SnapshotActionRequest = { revision: repository.revision };
    if (snapshotId !== null) body.snapshot_id = snapshotId;
    return run({ kind: "action", action, repositoryId: repository.id, snapshotId }, (scope) =>
      refreshAfterFailure(
        startSnapshotAction(repository.id, action, body, scope).then((accepted) =>
          follow(accepted, title, scope),
        ),
      ),
    );
  }

  async function enroll(
    body: SnapshotEnrollment,
    title: string,
    scope: CommandScope,
  ): Promise<JobStatus> {
    const known = client.getQueryData<SnapshotOverview>(snapshotKeys.overview)?.repositories ?? [];
    const failed = known.find(
      (row) =>
        row.state === "failed" &&
        row.rustic_id === null &&
        row.location === body.location &&
        row.connection_id === body.connection_id,
    );
    if (failed) {
      await disconnectSnapshotRepository(failed.id, failed.revision, scope);
      scope.assertCurrent();
    }
    return follow(await enrollSnapshotRepository(body, scope), title, scope);
  }

  return {
    pending,
    createPassword: (): Promise<string> => run({ kind: "password" }, createSnapshotPassword),
    enroll: (body: SnapshotEnrollment, title: string): Promise<JobStatus> =>
      run({ kind: "enroll" }, (scope) => refreshAfterFailure(enroll(body, title, scope))),
    start,
    isCopying: (repositoryId: string): boolean =>
      client
        .getQueryData<SnapshotOverview>(snapshotKeys.overview)
        ?.repositories.some((row) => row.primary_id === repositoryId && repositoryIsBusy(row)) ??
      false,
    unlock: (repository: SnapshotRepository, password: string, title: string): Promise<JobStatus> =>
      run({ kind: "unlock", repositoryId: repository.id }, (scope) =>
        refreshAfterFailure(
          unlockSnapshotRepository(
            repository.id,
            { revision: repository.revision, password },
            scope,
          ).then((accepted) => follow(accepted, title, scope)),
        ),
      ),
    prepare: async (
      repository: SnapshotRepository,
      snapshotId: string,
      title: string,
    ): Promise<string> => {
      const job = await start(repository, "export", title, snapshotId);
      const exportId = job.result?.export_id;
      if (exportId === undefined) throw new Error("rustic_export_missing");
      return exportId;
    },
    update: (id: string, body: SnapshotRepositoryUpdate): Promise<SnapshotRepository> =>
      run({ kind: "update", repositoryId: id }, (scope) =>
        refreshAfterFailure(
          updateSnapshotRepository(id, body, scope).then(async (saved) => {
            await client.cancelQueries({ queryKey: snapshotKeys.overview });
            scope.assertCurrent();
            client.setQueryData<SnapshotOverview>(
              snapshotKeys.overview,
              (current) =>
                current && {
                  ...current,
                  repositories: current.repositories.map((row) => (row.id === id ? saved : row)),
                },
            );
            void client.invalidateQueries({ queryKey: snapshotKeys.overview });
            return saved;
          }),
        ),
      ),
    disconnect: (repository: SnapshotRepository): Promise<void> =>
      run({ kind: "disconnect", repositoryId: repository.id }, (scope) =>
        refreshAfterFailure(
          disconnectSnapshotRepository(repository.id, repository.revision, scope).then(async () => {
            scope.assertCurrent();
            client.removeQueries({ queryKey: snapshotKeys.entries(repository.id) });
            await client.invalidateQueries({ queryKey: snapshotKeys.overview });
          }),
        ),
      ),
    download: (exportId: string): Promise<void> =>
      run({ kind: "download", exportId }, () =>
        refreshAfterFailure(downloadSnapshotExport(exportId)),
      ),
    restore: (exportId: string): Promise<BackupRestoreResult> =>
      run({ kind: "restore", exportId }, (scope) =>
        refreshAfterFailure(restoreSnapshotExport(exportId, scope)),
      ),
  };
}
