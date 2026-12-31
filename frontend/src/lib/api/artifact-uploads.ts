import { authHeaders, getJson, requestApi, jsonHeaders } from "@/lib/api/request";

export type ArtifactUploadMode = "api_chunks" | "native_parts" | "simple";
export type ArtifactUploadState =
  | "created"
  | "uploading"
  | "verifying"
  | "ingesting"
  | "completed"
  | "failed"
  | "aborted"
  | "expired";

export interface ArtifactUploadPart {
  index: number;
  offset: number;
  size_bytes: number;
  sha256: string;
}

export interface ArtifactUploadStatus {
  id: string;
  purpose: string;
  target_role: string;
  target_id: string | null;
  filename: string;
  media_type: string;
  size_bytes: number;
  state: ArtifactUploadState;
  mode: ArtifactUploadMode;
  received_bytes: number;
  verified_size: number | null;
  verified_sha256: string | null;
  job_id: string | null;
  retryable: boolean;
  error_code: string | null;
  created_at: string;
  updated_at: string;
  expires_at: string;
  parts: ArtifactUploadPart[];
}

export interface ArtifactUploadCreate {
  purpose: "model" | "gcode" | "revision" | "design_version" | "slicer" | "external_writeback";
  target_role: string;
  target_id?: string | null;
  filename: string;
  media_type: string;
  size_bytes: number;
  sha256: string;
  model_name?: string;
  collection?: string;
  tags?: string;
  source_hash?: string;
  target_library_id?: number;
  existing_model_id?: number;
  restore_existing?: boolean;
  parent_version_ids?: number[];
  version_label?: string;
  version_notes?: string;
}

/** Bytes the library already holds, in a Model the reader may edit. */
export interface KnownFile {
  sha256: string;
  state: "live" | "file_trashed" | "model_trashed" | "file_missing";
  model_id: number;
  model_name: string;
  collection_label: string | null;
  original_filename: string | null;
}

/** An entry of a reviewed ZIP whose bytes belong to something in the Trash. */
export interface TrashedArchiveEntry extends KnownFile {
  entry_name: string;
}

export function listTrashedArchiveEntries(
  archiveId: string,
  signal?: AbortSignal,
): Promise<{ matches: TrashedArchiveEntry[] }> {
  return requestApi(`/api/v1/ingest/archive/${encodeURIComponent(archiveId)}/trashed-files`, {
    headers: authHeaders(),
    cache: "no-store",
    signal,
  });
}

/** The existing Model a person agreed to use for identical bytes. */
export type KnownFileConfirmation = Required<
  Pick<ArtifactUploadCreate, "existing_model_id" | "restore_existing">
>;

export interface ArtifactUploadPlan {
  session_id: string;
  mode: ArtifactUploadMode;
  chunk_size: number;
  max_parallel: number;
  upload_path: string;
  uploaded_parts: ArtifactUploadPart[];
  expires_at: string;
}

type ArtifactUploadJsonBody =
  | ArtifactUploadCreate
  | { sha256: string[] }
  | { checksum_sha256: string }
  | { size_bytes: number; checksum_sha256: string; etag: string };

async function jsonRequest<T>(
  path: string,
  method: "POST",
  body?: ArtifactUploadJsonBody,
  signal?: AbortSignal,
): Promise<T> {
  return requestApi<T>(path, {
    method,
    headers: body === undefined ? authHeaders() : jsonHeaders(),
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
    signal,
  });
}

export function findKnownFiles(
  sha256: string[],
  signal?: AbortSignal,
): Promise<{ matches: KnownFile[] }> {
  return jsonRequest("/api/v1/ingest/known-files", "POST", { sha256 }, signal);
}

export function createArtifactUpload(
  body: ArtifactUploadCreate,
  signal?: AbortSignal,
): Promise<ArtifactUploadStatus> {
  return requestApi<ArtifactUploadStatus>("/api/v1/artifact-uploads", {
    method: "POST",
    headers: {
      ...jsonHeaders(),
      "Idempotency-Key": `artifact-upload:${body.sha256}`,
    },
    body: JSON.stringify(body),
    cache: "no-store",
    signal,
  });
}

export function getArtifactUpload(id: string, signal?: AbortSignal): Promise<ArtifactUploadStatus> {
  return getJson(`/api/v1/artifact-uploads/${id}`, { signal });
}

export function getArtifactUploadPlan(
  id: string,
  signal?: AbortSignal,
): Promise<ArtifactUploadPlan> {
  return getJson(`/api/v1/artifact-uploads/${id}/plan`, { signal });
}

export async function putArtifactUploadChunk(
  id: string,
  index: number,
  offset: number,
  bytes: Blob,
  sha256: string,
  signal?: AbortSignal,
): Promise<ArtifactUploadStatus> {
  const query = new URLSearchParams({
    offset: String(offset),
    length: String(bytes.size),
    sha256,
  });
  const result = await requestApi<{ session: ArtifactUploadStatus }>(
    `/api/v1/artifact-uploads/${id}/chunks/${index}?${query}`,
    {
      method: "PUT",
      headers: authHeaders(),
      body: bytes,
      signal,
    },
  );
  return result.session;
}

export function signArtifactUploadPart(
  id: string,
  partNumber: number,
  checksumSha256: string,
  signal?: AbortSignal,
): Promise<{ url: string; method: "PUT"; headers: Record<string, string>; expires_at: string }> {
  return jsonRequest(
    `/api/v1/artifact-uploads/${id}/parts/${partNumber}/sign`,
    "POST",
    {
      checksum_sha256: checksumSha256,
    },
    signal,
  );
}

export function recordArtifactUploadPart(
  id: string,
  partNumber: number,
  body: { size_bytes: number; checksum_sha256: string; etag: string },
  signal?: AbortSignal,
): Promise<{ session: ArtifactUploadStatus; part: ArtifactUploadPart }> {
  return jsonRequest(`/api/v1/artifact-uploads/${id}/parts/${partNumber}`, "POST", body, signal);
}

export function finalizeArtifactUpload(
  id: string,
  signal?: AbortSignal,
): Promise<ArtifactUploadStatus> {
  return jsonRequest(`/api/v1/artifact-uploads/${id}/finalize`, "POST", undefined, signal);
}

export async function abortArtifactUpload(id: string): Promise<ArtifactUploadStatus> {
  return requestApi(`/api/v1/artifact-uploads/${id}`, { method: "DELETE" });
}
