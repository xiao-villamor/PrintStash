import { ApiError } from "@/lib/errors";
import { withSessionRequest, type SessionRequest } from "@/lib/session-transport";
import {
  pauseArtifactUpload,
  registerArtifactTransfer,
  releaseArtifactTransfer,
} from "@/lib/upload-activity";
import { createUploadRetry, type UploadPause, type UploadRetry } from "@/lib/upload-retry";
import { sha256 } from "@noble/hashes/sha2.js";

import {
  abortArtifactUpload,
  createArtifactUpload,
  finalizeArtifactUpload,
  getArtifactUpload,
  getArtifactUploadPlan,
  putArtifactUploadChunk,
  recordArtifactUploadPart,
  signArtifactUploadPart,
  type ArtifactUploadCreate,
  type ArtifactUploadPlan,
  type ArtifactUploadStatus,
} from "@/lib/api/artifact-uploads";

export type ArtifactUploadPhase =
  | "hashing"
  | "transferring"
  | "waiting"
  | "verifying"
  | "ingesting"
  | "completed";

export interface ArtifactUploadProgress {
  phase: ArtifactUploadPhase;
  transferredBytes: number;
  totalBytes: number;
}

const STORAGE_KEY = "printstash.artifact-upload-session-ids";

function readIds(): string[] {
  if (!("localStorage" in globalThis)) return [];
  return (localStorage.getItem(STORAGE_KEY) ?? "").split("\n").filter(Boolean).slice(-50);
}

function writeIds(ids: string[]): void {
  if (!("localStorage" in globalThis)) return;
  localStorage.setItem(STORAGE_KEY, [...new Set(ids)].slice(-50).join("\n"));
}

export function rememberArtifactUpload(id: string): void {
  writeIds([...readIds(), id]);
}

export function forgetArtifactUpload(id: string): void {
  writeIds(readIds().filter((candidate) => candidate !== id));
}

export function rememberedArtifactUploads(): string[] {
  return readIds();
}

function toHex(bytes: ArrayBuffer | Uint8Array): string {
  return Array.from(new Uint8Array(bytes), (value) => value.toString(16).padStart(2, "0")).join("");
}

const FALLBACK_HASH_CHUNK_BYTES = 8 * 1024 * 1024;

// `crypto.subtle` only exists in secure contexts, so a self-hosted Vault opened over
// plain HTTP on a LAN address (http://192.168.x.x:3000) has none. Hash in JS there,
// streaming the Blob so a large mesh is never held twice.
export async function sha256Blob(blob: Blob): Promise<string> {
  const subtle = globalThis.crypto?.subtle;
  if (subtle) return toHex(await subtle.digest("SHA-256", await blob.arrayBuffer()));
  const hash = sha256.create();
  for (let offset = 0; offset < blob.size; offset += FALLBACK_HASH_CHUNK_BYTES) {
    const chunk = blob.slice(offset, offset + FALLBACK_HASH_CHUNK_BYTES);
    hash.update(new Uint8Array(await chunk.arrayBuffer()));
  }
  return toHex(hash.digest());
}

export interface UploadOptions {
  signal?: AbortSignal;
  onProgress?: (progress: ArtifactUploadProgress) => void;
  onSession?: (id: string) => void;
  digest?: (blob: Blob) => Promise<string>;
  api?: ArtifactUploadApi;
  pause?: UploadPause;
}

function controlledOptions(id: string, options: UploadOptions, parent: AbortSignal): UploadOptions {
  const controller = new AbortController();
  parent.addEventListener("abort", () => controller.abort(parent.reason), {
    once: true,
    signal: controller.signal,
  });
  registerArtifactTransfer(id, controller);
  return { ...options, signal: controller.signal };
}

export interface ArtifactUploadApi {
  abortArtifactUpload: typeof abortArtifactUpload;
  createArtifactUpload: typeof createArtifactUpload;
  finalizeArtifactUpload: typeof finalizeArtifactUpload;
  getArtifactUpload: typeof getArtifactUpload;
  getArtifactUploadPlan: typeof getArtifactUploadPlan;
  putArtifactUploadChunk: typeof putArtifactUploadChunk;
  recordArtifactUploadPart: typeof recordArtifactUploadPart;
  signArtifactUploadPart: typeof signArtifactUploadPart;
}

export const defaultArtifactUploadApi: ArtifactUploadApi = {
  abortArtifactUpload,
  createArtifactUpload,
  finalizeArtifactUpload,
  getArtifactUpload,
  getArtifactUploadPlan,
  putArtifactUploadChunk,
  recordArtifactUploadPart,
  signArtifactUploadPart,
};

interface ProgressReporter {
  readonly waiting: boolean;
  report(progress: ArtifactUploadProgress): void;
  wait(): void;
}

function progressReporter(
  file: File,
  onProgress: UploadOptions["onProgress"],
  request: SessionRequest,
): ProgressReporter {
  let last: ArtifactUploadProgress = {
    phase: "hashing",
    transferredBytes: 0,
    totalBytes: file.size,
  };
  return {
    get waiting() {
      return last.phase === "waiting";
    },
    report(progress) {
      request.assertCurrent();
      last = progress;
      onProgress?.(progress);
    },
    wait() {
      if (last.phase !== "waiting") this.report({ ...last, phase: "waiting" });
    },
  };
}

interface Transfer {
  sessionId: string;
  file: File;
  api: ArtifactUploadApi;
  digest: (blob: Blob) => Promise<string>;
  request: SessionRequest;
  retry: UploadRetry;
  progress: ProgressReporter;
}

async function sendPart(
  { sessionId, api, request, retry }: Transfer,
  plan: ArtifactUploadPlan,
  index: number,
  bytes: Blob,
  checksum: string,
): Promise<void> {
  if (plan.mode !== "native_parts") {
    await api.putArtifactUploadChunk(
      sessionId,
      index,
      index * plan.chunk_size,
      bytes,
      checksum,
      request.signal,
    );
    return;
  }
  const instruction = await retry.run((signal) =>
    api.signArtifactUploadPart(sessionId, index + 1, checksum, signal),
  );
  request.assertCurrent();
  const response = await fetch(instruction.url, {
    method: instruction.method,
    headers: instruction.headers,
    body: bytes,
    signal: request.signal,
  });
  request.assertCurrent();
  if (!response.ok) throw new Error("artifact_upload_part_failed");
  const etag = response.headers.get("etag");
  if (!etag) throw new Error("artifact_upload_receipt_missing");
  await retry.run((signal) =>
    api.recordArtifactUploadPart(
      sessionId,
      index + 1,
      { size_bytes: bytes.size, checksum_sha256: checksum, etag },
      signal,
    ),
  );
}

/** Send what the plan still misses; false when a part was lost and a fresh plan is needed. */
async function sendMissingParts(transfer: Transfer, plan: ArtifactUploadPlan): Promise<boolean> {
  const { file, digest, request, retry, progress } = transfer;
  const uploaded = new Set(plan.uploaded_parts.map((part) => part.index));
  let transferredBytes = plan.uploaded_parts.reduce((total, part) => total + part.size_bytes, 0);
  const report = () =>
    progress.report({ phase: "transferring", transferredBytes, totalBytes: file.size });
  if (progress.waiting) report();
  const parts = Math.ceil(file.size / plan.chunk_size);
  for (let index = 0; index < parts; index += 1) {
    if (uploaded.has(index)) continue;
    request.assertCurrent();
    const offset = index * plan.chunk_size;
    const bytes = file.slice(offset, Math.min(file.size, offset + plan.chunk_size));
    const checksum = await digest(bytes);
    request.assertCurrent();
    try {
      await sendPart(transfer, plan, index, bytes, checksum);
    } catch (cause) {
      await retry.partLost(cause);
      return false;
    }
    request.assertCurrent();
    retry.partAccepted();
    transferredBytes += bytes.size;
    report();
  }
  return true;
}

const isStateConflict = (cause: unknown): cause is ApiError =>
  cause instanceof ApiError && cause.code === "artifact_upload_state_conflict";

const hasOutcome = (session: ArtifactUploadStatus): boolean =>
  session.job_id !== null || session.state === "completed";

const canContinue = (session: ArtifactUploadStatus): boolean =>
  session.state === "failed"
    ? session.retryable
    : session.state !== "aborted" && session.state !== "expired";

/** What another request already did with this upload, or null while it can still go on. */
async function settledElsewhere(
  { sessionId, api, retry }: Transfer,
  conflict: ApiError,
): Promise<ArtifactUploadStatus | null> {
  const session = await retry.run((signal) => api.getArtifactUpload(sessionId, signal));
  if (hasOutcome(session)) return session;
  if (canContinue(session)) return null;
  if (session.error_code === null) throw conflict;
  throw new ApiError(409, session.error_code, session.error_code);
}

async function completeTransfer(transfer: Transfer): Promise<ArtifactUploadStatus> {
  const { sessionId, file, api, request, retry, progress } = transfer;
  for (;;) {
    try {
      const plan = await retry.run((signal) => api.getArtifactUploadPlan(sessionId, signal));
      request.assertCurrent();
      if (!(await sendMissingParts(transfer, plan))) continue;
      progress.report({
        phase: "verifying",
        transferredBytes: file.size,
        totalBytes: file.size,
      });
      const finalized = await retry.run((signal) => api.finalizeArtifactUpload(sessionId, signal));
      if (hasOutcome(finalized)) return finalized;
      await retry.contended(new Error("Upload completed without an ingestion job"));
    } catch (cause) {
      if (!isStateConflict(cause)) throw cause;
      const settled = await settledElsewhere(transfer, cause);
      if (settled !== null) return settled;
      await retry.contended(cause);
    }
  }
}

async function transferFile(
  session: ArtifactUploadStatus,
  file: File,
  options: UploadOptions,
): Promise<ArtifactUploadStatus> {
  return withSessionRequest(async (request) => {
    const progress = progressReporter(file, options.onProgress, request);
    const finalized = await completeTransfer({
      sessionId: session.id,
      file,
      api: options.api ?? defaultArtifactUploadApi,
      digest: options.digest ?? sha256Blob,
      request,
      progress,
      retry: createUploadRetry({
        signal: request.signal,
        pause: options.pause,
        onWaiting: () => progress.wait(),
        expiresAfterMs: Date.parse(session.expires_at) - Date.parse(session.created_at),
      }),
    });
    progress.report({
      phase: finalized.state === "completed" ? "completed" : "ingesting",
      transferredBytes: file.size,
      totalBytes: file.size,
    });
    request.assertCurrent();
    if (finalized.state === "completed") forgetArtifactUpload(finalized.id);
    return finalized;
  }, options.signal);
}

export async function uploadArtifact(
  file: File,
  request: Omit<ArtifactUploadCreate, "filename" | "media_type" | "size_bytes" | "sha256">,
  options: UploadOptions = {},
): Promise<ArtifactUploadStatus> {
  return withSessionRequest(async (transport) => {
    const digest = options.digest ?? sha256Blob;
    const api = options.api ?? defaultArtifactUploadApi;
    const progress = progressReporter(file, options.onProgress, transport);
    progress.report({ phase: "hashing", transferredBytes: 0, totalBytes: file.size });
    const sha256 = await digest(file);
    transport.assertCurrent();
    const retry = createUploadRetry({
      signal: transport.signal,
      pause: options.pause,
      onWaiting: () => progress.wait(),
    });
    const session = await retry.run((signal) =>
      api.createArtifactUpload(
        {
          ...request,
          filename: file.name,
          media_type: file.type || "application/octet-stream",
          size_bytes: file.size,
          sha256,
        },
        signal,
      ),
    );
    transport.assertCurrent();
    if (progress.waiting)
      progress.report({ phase: "transferring", transferredBytes: 0, totalBytes: file.size });
    rememberArtifactUpload(session.id);
    const controlled = controlledOptions(session.id, { ...options, digest }, transport.signal);
    try {
      options.onSession?.(session.id);
      transport.assertCurrent();
      return await transferFile(session, file, controlled);
    } finally {
      releaseArtifactTransfer(session.id, controlled.signal);
    }
  }, options.signal);
}

export async function resumeArtifactUpload(
  id: string,
  file: File,
  options: UploadOptions = {},
): Promise<ArtifactUploadStatus> {
  return withSessionRequest(async (request) => {
    const api = options.api ?? defaultArtifactUploadApi;
    const progress = progressReporter(file, options.onProgress, request);
    const retry = createUploadRetry({
      signal: request.signal,
      pause: options.pause,
      onWaiting: () => progress.wait(),
    });
    const session = await retry.run((signal) => api.getArtifactUpload(id, signal));
    request.assertCurrent();
    if (session.filename !== file.name || session.size_bytes !== file.size) {
      throw new Error("artifact_upload_file_mismatch");
    }
    if (progress.waiting)
      progress.report({ phase: "transferring", transferredBytes: 0, totalBytes: file.size });
    rememberArtifactUpload(id);
    const controlled = controlledOptions(id, options, request.signal);
    try {
      options.onSession?.(id);
      request.assertCurrent();
      return await transferFile(session, file, controlled);
    } finally {
      releaseArtifactTransfer(id, controlled.signal);
    }
  }, options.signal);
}

export interface CancelOptions {
  api?: ArtifactUploadApi;
  pause?: UploadPause;
  /** The server cannot be told yet; the request is repeated until it answers. */
  onWaiting?: () => void;
}

/** Stop the transfer and discard it on the server, unless its import already started. */
export async function cancelArtifactUpload(
  id: string,
  { api = defaultArtifactUploadApi, pause, onWaiting }: CancelOptions = {},
): Promise<ArtifactUploadStatus> {
  return withSessionRequest(async (request) => {
    pauseArtifactUpload(id);
    const retry = createUploadRetry({
      signal: request.signal,
      pause,
      onWaiting: () => onWaiting?.(),
    });
    let session: ArtifactUploadStatus;
    try {
      session = await retry.run(() => api.abortArtifactUpload(id));
    } catch (cause) {
      if (!isStateConflict(cause)) throw cause;
      session = await retry.run((signal) => api.getArtifactUpload(id, signal));
      if (!hasOutcome(session) && canContinue(session)) throw cause;
    }
    request.assertCurrent();
    forgetArtifactUpload(id);
    return session;
  });
}
