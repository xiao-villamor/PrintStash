import { uploadedModelForJobs, type UploadedModelResult } from "@/lib/model-upload-result";
/** Session-bound execution of accepted model uploads; modal disposal does not own this work. */
import { getModel } from "@/lib/api/models";
import {
  cancelArtifactUpload,
  resumeArtifactUpload,
  uploadArtifact,
  type ArtifactUploadProgress,
} from "@/lib/artifact-upload";
import { bulkTargetCollection, type BulkItem } from "@/lib/bulk-upload";
import { ApiError } from "@/lib/errors";
import { fileDigest, type ConfirmedFiles } from "@/lib/known-files";
import { uiMessage, type MessageDescriptor } from "@/lib/locale";
import { refreshVaultAfterIngest } from "@/lib/library-changes";
import { getSessionVersion, requireSessionVersion } from "@/lib/session-transport";
import {
  createTask,
  linkTaskToJob,
  updateTask,
  waitForImportJob,
  type TaskItem,
} from "@/lib/task-center";
import { tagFormValue } from "@/lib/tag-names";
import { toast } from "@/lib/toast";
import { releaseTaskUpload, stopTaskUpload, taskUploadController } from "@/lib/upload-activity";
import { createUploadRetry } from "@/lib/upload-retry";
import type { JobStatus } from "@/types";

type ModelUpload = {
  name: string;
  collection: string;
  tagsForUpload: string[];
  libraryId: number | "";
  confirmed?: ConfirmedFiles;
  refreshAfter?: boolean;
} & ModelUploadFiles;

export type ModelUploadFiles = { mesh: File; gcode: File | null } | { mesh: null; gcode: File };

async function waitForJob(
  session: number,
  jid: string,
  taskId: string,
  {
    progressEnd,
    completedDetail,
    completeTask,
  }: {
    progressEnd: number;
    completedDetail: MessageDescriptor;
    completeTask: boolean;
  },
): Promise<JobStatus> {
  requireSessionVersion(session);
  const status = await waitForImportJob(jid);
  requireSessionVersion(session);
  if (status.state === "failed" || status.state === "cancelled") {
    throw new Error(status.error || "Ingestion job failed");
  }
  updateTask(taskId, {
    status: completeTask ? "completed" : "running",
    progress: completeTask ? 100 : progressEnd,
    detail:
      completeTask && status.result?.deduplicated
        ? uiMessage("uploads.known.nothingAdded")
        : completedDetail,
  });
  return status;
}

type Uploaded = (result?: UploadedModelResult) => Promise<void>;

async function publishUpload(
  session: number,
  onUploaded: Uploaded,
  result?: UploadedModelResult,
): Promise<void> {
  await refreshVaultAfterIngest();
  if (session === getSessionVersion()) await onUploaded(result);
}

const WAITING_FOR_CONNECTION = {
  detail: uiMessage("uploads.waitingForConnection"),
  status: "running",
  uploadWaiting: true,
  uploadPaused: false,
} as const;

function reportUpload(taskId: string, progress: ArtifactUploadProgress): void {
  if (progress.phase === "waiting") {
    updateTask(taskId, WAITING_FOR_CONNECTION);
    return;
  }
  const ratio = progress.totalBytes ? progress.transferredBytes / progress.totalBytes : 0;
  const phase = {
    hashing: { detail: uiMessage("Hashing file"), progress: 8 },
    transferring: {
      detail: uiMessage("Transferring file"),
      progress: 10 + Math.round(ratio * 55),
    },
    verifying: { detail: uiMessage("Verifying upload"), progress: 72 },
    ingesting: { detail: uiMessage("Processing upload"), progress: 80 },
    completed: { detail: uiMessage("Upload processed"), progress: 100 },
  }[progress.phase];
  updateTask(taskId, {
    ...phase,
    status: phase.progress === 100 ? "completed" : "running",
    uploadWaiting: false,
    uploadPaused: false,
  });
}

const thrownError = (cause: unknown): Error =>
  cause instanceof Error || cause instanceof DOMException ? cause : new Error(String(cause));

function reportUploadFailure(taskId: string, error: Error): void {
  if (error instanceof DOMException && error.name === "AbortError") {
    updateTask(taskId, {
      status: "running",
      uploadPaused: true,
      uploadWaiting: false,
      retryable: true,
      detail: uiMessage("Paused"),
    });
    return;
  }
  const expired = error instanceof ApiError && error.code === "artifact_upload_expired";
  updateTask(taskId, {
    status: "failed",
    progress: 100,
    detail: error instanceof ApiError ? error.code : error.message,
    uploadWaiting: false,
    ...(expired && { uploadSessionId: undefined, retryable: false }),
  });
}

function reportUploadCancelled(taskId: string): void {
  updateTask(taskId, {
    status: "failed",
    progress: 100,
    detail: uiMessage("Upload cancelled"),
    retryable: false,
    uploadPaused: false,
    uploadWaiting: false,
    uploadSessionId: undefined,
  });
}

export async function resumeModelUpload(
  task: Pick<TaskItem, "id"> & { uploadSessionId: string },
  file: File,
): Promise<void> {
  const controller = taskUploadController(task.id);
  updateTask(task.id, {
    status: "running",
    detail: uiMessage("Transferring file"),
    uploadPaused: false,
  });
  try {
    const result = await resumeArtifactUpload(task.uploadSessionId, file, {
      signal: controller.signal,
      onProgress: (progress) => reportUpload(task.id, progress),
    });
    if (result.job_id) linkTaskToJob(task.id, result.job_id);
  } catch (error) {
    if (controller.signal.aborted) return;
    reportUploadFailure(task.id, thrownError(error));
  } finally {
    releaseTaskUpload(task.id);
  }
}

/** Stop a running or queued upload. Without a connection the server is told once it returns. */
export async function cancelModelUpload(
  task: Pick<TaskItem, "id" | "uploadSessionId">,
): Promise<void> {
  stopTaskUpload(task.id, new DOMException("Upload cancelled", "AbortError"));
  if (task.uploadSessionId === undefined) {
    reportUploadCancelled(task.id);
    return;
  }
  const session = getSessionVersion();
  try {
    const upload = await cancelArtifactUpload(task.uploadSessionId, {
      onWaiting: () => reportUploadCancelled(task.id),
    });
    if (!upload.job_id) {
      reportUploadCancelled(task.id);
      return;
    }
    updateTask(task.id, {
      status: "running",
      progress: 80,
      detail: uiMessage("Processing upload"),
      uploadWaiting: false,
    });
    linkTaskToJob(task.id, upload.job_id);
  } catch (error) {
    if (session !== getSessionVersion()) return;
    reportUploadFailure(task.id, thrownError(error));
  }
}

function agreedModel({ model_id, result }: JobStatus, confirmed: boolean): number {
  if (model_id == null) throw new Error("Mesh job completed but no model_id returned");
  if (result?.deduplicated && !confirmed) throw new Error("upload_destination_changed");
  return model_id;
}

export async function runModelUpload(
  {
    taskId,
    mesh,
    gcode,
    name,
    collection,
    tagsForUpload,
    libraryId,
    confirmed,
    refreshAfter = true,
  }: ModelUpload & { taskId: string },
  onUploaded: (result?: UploadedModelResult) => Promise<void>,
  session = getSessionVersion(),
) {
  const controller = taskUploadController(taskId);
  const reportProgress = (progress: ArtifactUploadProgress) => {
    if (session === getSessionVersion()) reportUpload(taskId, progress);
  };
  const durableUpload = (file: File, purpose: "model" | "gcode", sourceHash?: string) =>
    uploadArtifact(
      file,
      {
        purpose,
        target_role: "new_model",
        model_name: name || file.name,
        collection: collection || undefined,
        tags: tagFormValue(tagsForUpload),
        source_hash: sourceHash,
        target_library_id: libraryId === "" ? undefined : libraryId,
        ...confirmed?.get(file),
      },
      {
        digest: fileDigest,
        signal: controller.signal,
        onProgress: reportProgress,
        onSession: (uploadSessionId) =>
          updateTask(taskId, {
            uploadSessionId,
            uploadPaused: false,
            retryable: true,
          }),
      },
    );
  try {
    requireSessionVersion(session);
    if (mesh) {
      updateTask(taskId, {
        detail: uiMessage("Uploading {value1}", { value1: String(mesh.name) }),
        status: "running",
        progress: 15,
      });
      const meshRes = await durableUpload(mesh, "model");
      requireSessionVersion(session);
      if (!meshRes.job_id) throw new Error("Upload completed without an ingestion job");
      linkTaskToJob(taskId, meshRes.job_id);

      updateTask(taskId, {
        detail: uiMessage("Processing mesh and thumbnail"),
        status: "running",
        progress: 35,
      });
      const meshStatus = await waitForJob(session, meshRes.job_id, taskId, {
        progressEnd: gcode ? 55 : 100,
        completedDetail: uiMessage(gcode ? "Mesh processed; linking G-code" : "Upload processed"),
        completeTask: !gcode,
      });

      const meshResult = uploadedModelForJobs([meshStatus]);
      updateTask(taskId, { uploadedModel: meshResult, uploadSessionId: undefined });

      if (!gcode) {
        requireSessionVersion(session);
        if (refreshAfter) await publishUpload(session, onUploaded, meshResult);
        return;
      }

      const modelId = agreedModel(meshStatus, confirmed?.has(mesh) ?? false);
      requireSessionVersion(session);
      const connection = createUploadRetry({
        signal: controller.signal,
        onWaiting: () => updateTask(taskId, WAITING_FOR_CONNECTION),
      });
      const full = await connection.run(() => getModel(modelId));
      requireSessionVersion(session);
      updateTask(taskId, {
        detail: uiMessage("Uploading {value1}", { value1: String(gcode.name) }),
        status: "running",
        progress: 60,
        uploadWaiting: false,
      });
      const gcodeRes = await durableUpload(
        gcode,
        "gcode",
        confirmed?.has(gcode) ? undefined : full.hash,
      );
      requireSessionVersion(session);
      if (!gcodeRes.job_id) throw new Error("Upload completed without an ingestion job");
      linkTaskToJob(taskId, gcodeRes.job_id);
      const gcodeStatus = await waitForJob(session, gcodeRes.job_id, taskId, {
        progressEnd: 100,
        completedDetail: uiMessage("Upload processed"),
        completeTask: true,
      });
      requireSessionVersion(session);
      const result = uploadedModelForJobs([meshStatus, gcodeStatus]);
      updateTask(taskId, { uploadedModel: result });
      if (refreshAfter) await publishUpload(session, onUploaded, result);
      return;
    }

    if (gcode) {
      updateTask(taskId, {
        detail: uiMessage("Uploading {value1}", { value1: String(gcode.name) }),
        status: "running",
        progress: 25,
      });
      const res = await durableUpload(gcode, "gcode");
      requireSessionVersion(session);
      if (!res.job_id) throw new Error("Upload completed without an ingestion job");
      linkTaskToJob(taskId, res.job_id);
      const status = await waitForJob(session, res.job_id, taskId, {
        progressEnd: 100,
        completedDetail: uiMessage("Upload processed"),
        completeTask: true,
      });
      requireSessionVersion(session);
      const result = uploadedModelForJobs([status]);
      updateTask(taskId, { uploadedModel: result });
      if (refreshAfter) await publishUpload(session, onUploaded, result);
    }
  } catch (err: unknown) {
    if (session !== getSessionVersion() || controller.signal.aborted) return;
    reportUploadFailure(taskId, thrownError(err));
    if (!(err instanceof DOMException && err.name === "AbortError")) toast.error(err);
  } finally {
    releaseTaskUpload(taskId);
  }
}

// Bulk: create one task per mesh upfront (so the whole queue is visible in
// the task center), then process sequentially to avoid hammering the vault
// with concurrent uploads. Each file becomes its own model — no G-code
// linking, which is what keeps this distinct from the "Files" tab.
/** Start one upload under a task of its own, and name that task. */
export function startModelUpload(
  upload: ModelUpload,
  onUploaded: (result?: UploadedModelResult) => Promise<void>,
): string {
  const { mesh, gcode, name } = upload;
  const taskId = createTask({
    title: uiMessage("Upload {value1}", { value1: name || mesh?.name || gcode?.name || "model" }),
    detail: uiMessage("Preparing upload"),
    status: "running",
    progress: 5,
    expectedJobCount: mesh && gcode ? 2 : 1,
  });
  void runModelUpload({ taskId, ...upload }, onUploaded);
  return taskId;
}

export async function runBulkModelUpload(
  {
    files,
    collection,
    tagsForUpload,
    libraryId,
    confirmed,
  }: {
    files: BulkItem[];
    collection: string;
    tagsForUpload: string[];
    libraryId: number | "";
    confirmed?: ConfirmedFiles;
  },
  onUploaded: (result?: UploadedModelResult) => Promise<void>,
) {
  const session = getSessionVersion();
  const queue = files.map((item) => {
    const taskId = createTask({
      title: uiMessage("Upload {value1}{value2}", {
        value1: String(item.relPath ? `${item.relPath}/` : ""),
        value2: String(item.file.name),
      }),
      detail: uiMessage("Queued"),
      status: "pending" as const,
      progress: 0,
      expectedJobCount: 1,
    });
    return { item, taskId, controller: taskUploadController(taskId) };
  });
  try {
    for (const { item, taskId, controller } of queue) {
      if (session !== getSessionVersion()) return;
      if (controller.signal.aborted) continue;
      // Mirror the file's source folder into a nested collection under the
      // chosen base — the backend auto-creates intermediate collections.
      const targetCollection = bulkTargetCollection(collection, item.relPath);
      // runModelUpload owns its own error handling and marks the task failed,
      // so one bad file doesn't abort the rest of the queue.
      await runModelUpload(
        {
          taskId,
          mesh: item.file,
          gcode: null,
          name: item.file.name.replace(/\.[^/.]+$/, ""),
          collection: targetCollection,
          tagsForUpload,
          libraryId,
          confirmed,
          refreshAfter: false,
        },
        onUploaded,
        session,
      );
    }
  } finally {
    for (const { taskId } of queue) releaseTaskUpload(taskId);
    // One invalidation after the entire queue, including partial failures.
    if (session === getSessionVersion()) {
      try {
        await publishUpload(session, onUploaded);
      } catch (error) {
        if (session === getSessionVersion()) toast.error(error);
      }
    }
  }
}
