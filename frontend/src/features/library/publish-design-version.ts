import { uploadArtifact, type ArtifactUploadProgress } from "@/lib/artifact-upload";
import { waitForImportJob } from "@/lib/task-center";

export interface DesignVersionDraft {
  file: File;
  parentIds: number[];
  label: string;
  notes: string;
}

/**
 * Publish geometry as a new version through the resumable upload. The server
 * revalidates permission and parents when the upload is applied, and the
 * version appears only once its file is stored.
 */
export async function publishDesignVersion(
  modelId: number,
  draft: DesignVersionDraft,
  onProgress?: (progress: ArtifactUploadProgress) => void,
): Promise<void> {
  const status = await uploadArtifact(
    draft.file,
    {
      purpose: "design_version",
      target_role: "model_design_version",
      target_id: String(modelId),
      parent_version_ids: draft.parentIds,
      version_label: draft.label.trim() || undefined,
      version_notes: draft.notes.trim() || undefined,
    },
    { onProgress },
  );
  if (status.state === "failed") throw new Error(status.error_code ?? "upload_failed");
  if (status.state === "completed" || !status.job_id) return;
  const job = await waitForImportJob(status.job_id);
  if (job.state === "failed" || job.state === "cancelled") {
    throw new Error(job.error || "design_version_failed");
  }
}
