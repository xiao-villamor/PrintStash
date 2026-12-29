import { expectOk, getJson, jsonHeaders, requestApi, type GetJsonOptions } from "@/lib/api/request";
import type { JobAccepted, JobStatus, StorageOperations } from "@/types";

export type BackupRunOutcome = "running" | "completed" | "partial" | "failed";

export interface BackupDestinationResult {
  id: string;
  run_id: string;
  name: string;
  kind: string;
  outcome: "pending" | "publishing" | "completed" | "failed";
  error_code: string | null;
  published_at: string | null;
  verified_at: string | null;
}

export interface BackupRun {
  id: string;
  backup_id: string;
  outcome: BackupRunOutcome;
  created_at: string;
  archive_sha256: string | null;
  destinations: BackupDestinationResult[];
}

export function listBackupRuns(options: GetJsonOptions = {}): Promise<BackupRun[]> {
  return getJson<BackupRun[]>("/api/v1/backups/runs", { ...options });
}

/** Queues a retry Job for one failed destination; follow it by `job_id`. */
export function retryBackupDestination(
  id: string,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<JobAccepted> {
  return requestApi<JobAccepted>(
    `/api/v1/backups/runs/destinations/${encodeURIComponent(id)}/retry`,
    { method: "POST", headers: jsonHeaders(), signal: options.signal },
  );
}

export interface BackupMeta {
  run_id?: string | null;
  outcome?: BackupRunOutcome | null;
  destination_results?: BackupDestinationResult[] | null;
  operations?: StorageOperations;
  backup_id: string;
  created_at: string;
  size_bytes: number;
  file_count: number;
  storage_backend: string;
  app_version: string;
  location: string;
  /** Opaque locator for one exact source. Never use backup_id as a locator. */
  source_ref?: string | null;
  /** Opaque, credential-free provider identity safe to show to an administrator. */
  provider_ref?: string | null;
  namespace?: string | null;
  /** Exact object key (or local archive path) returned by the API. */
  key?: string | null;
  /** Configured object prefix for remote sources. */
  prefix?: string | null;
  /** Why a candidate is present, when the API supplies one. */
  candidate_kind?: string | null;
  canonical?: boolean;
  precedence?: number;
  archive_sha256?: string | null;
}

/** A validated local archive not yet registered in the ownership ledger. */
export interface UnownedBackupCandidate extends BackupMeta {
  filename: string;
}

/** A validated remote archive awaiting explicit administrator adoption. */
export interface UnownedS3BackupCandidate extends BackupMeta {
  key: string;
  prefix: string;
  provider_ref?: string | null;
  candidate_kind?: string | null;
}

/** A validated archive found through a configured OpenDAL connection. */
export interface UnownedRemoteBackupCandidate extends BackupMeta {
  connection_id: number;
  connection_name: string;
  provider: string;
  key: string;
  prefix: string;
}

/** What a restore can find encrypted with a key the server does not have. */
export type LostCredentialKind =
  | "storage"
  | "sign_in_provider"
  | "backup_storage"
  | "spoolman"
  | "printer"
  | "camera"
  | "energy_meter"
  | "failure_detector"
  | "storage_connection"
  | "storage_migration"
  | "notification_channel"
  | "telegram_bot"
  | "model_site"
  | "ai_endpoint"
  | "import";

/** A credential to enter again; `name` is null when there is only one of its kind. */
export interface LostCredential {
  kind: LostCredentialKind;
  name: string | null;
}

export interface BackupRestoreResult {
  backup_id: string;
  restored_files: number;
  lost_credentials: LostCredential[];
}

/** Queue a manual backup; a second request while one runs is 409 `backup_in_progress`. */
export function createBackup(options: Pick<GetJsonOptions, "signal"> = {}): Promise<JobAccepted> {
  return requestApi<JobAccepted>("/api/v1/backups", {
    method: "POST",
    headers: jsonHeaders(),
    signal: options.signal,
  });
}

/** The backup a completed `backups.create` Job produced, or null if it produced none. */
export function backupFromJob(job: JobStatus): BackupMeta | null {
  const result = job.result;
  if (
    job.state !== "completed" ||
    !result?.backup_id ||
    !result.created_at ||
    result.size_bytes === undefined ||
    result.file_count === undefined ||
    !result.location
  ) {
    return null;
  }
  return {
    backup_id: result.backup_id,
    created_at: result.created_at,
    size_bytes: result.size_bytes,
    file_count: result.file_count,
    storage_backend: result.storage_backend ?? "",
    app_version: result.app_version ?? "",
    location: result.location,
    source_ref: result.source_ref ?? null,
    provider_ref: result.provider_ref ?? null,
    namespace: result.namespace ?? null,
    run_id: result.run_id ?? null,
    outcome: result.outcome ?? null,
  };
}

export function uploadBackup(
  file: File,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<BackupMeta> {
  const body = new FormData();
  body.append("file", file);
  return requestApi<BackupMeta>("/api/v1/backups/upload", {
    method: "POST",
    body,
    signal: options.signal,
  });
}

export function listBackups(): Promise<BackupMeta[]> {
  return getJson<BackupMeta[]>("/api/v1/backups");
}

/** List every exact source, including replicas and ambiguous collisions. */
export function listBackupSources(options: GetJsonOptions = {}): Promise<BackupMeta[]> {
  return getJson<BackupMeta[]>("/api/v1/backups/sources", options);
}

export function listUnownedLocalBackups(
  options: GetJsonOptions = {},
): Promise<UnownedBackupCandidate[]> {
  return getJson<UnownedBackupCandidate[]>("/api/v1/backups/unowned-local", options);
}

export function adoptLocalBackup(
  filename: string,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<BackupMeta> {
  return requestApi<BackupMeta>(
    `/api/v1/backups/adopt-local?filename=${encodeURIComponent(filename)}`,
    { method: "POST", headers: jsonHeaders(), signal: options.signal },
  );
}

export function listUnownedS3Backups(
  options: GetJsonOptions = {},
): Promise<UnownedS3BackupCandidate[]> {
  return getJson<UnownedS3BackupCandidate[]>("/api/v1/backups/unowned-s3", options);
}

export function listUnownedRemoteBackups(
  options: GetJsonOptions = {},
): Promise<UnownedRemoteBackupCandidate[]> {
  return getJson<UnownedRemoteBackupCandidate[]>("/api/v1/backups/unowned-remote", options);
}

export function adoptS3Backup(
  key: string,
  sourceRef: string,
  expectedArchiveSha256: string,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<BackupMeta> {
  const params = new URLSearchParams({
    key,
    source_ref: sourceRef,
    expected_archive_sha256: expectedArchiveSha256,
  });
  return requestApi<BackupMeta>(`/api/v1/backups/adopt-s3?${params.toString()}`, {
    method: "POST",
    headers: jsonHeaders(),
    signal: options.signal,
  });
}

export function adoptRemoteBackup(
  connectionId: number,
  key: string,
  sourceRef: string,
  expectedArchiveSha256: string,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<BackupMeta> {
  const params = new URLSearchParams({
    connection_id: String(connectionId),
    key,
    source_ref: sourceRef,
    expected_archive_sha256: expectedArchiveSha256,
  });
  return requestApi<BackupMeta>(`/api/v1/backups/adopt-remote?${params.toString()}`, {
    method: "POST",
    headers: jsonHeaders(),
    signal: options.signal,
  });
}

function sourceQuery(sourceRef?: string | null): string {
  return sourceRef ? `?source_ref=${encodeURIComponent(sourceRef)}` : "";
}

export function restoreBackup(
  backupId: string,
  sourceRef?: string | null,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<BackupRestoreResult> {
  return requestApi<BackupRestoreResult>(
    `/api/v1/backups/${encodeURIComponent(backupId)}/restore${sourceQuery(sourceRef)}`,
    { method: "POST", headers: jsonHeaders(), body: JSON.stringify({}), signal: options.signal },
  );
}

export function deleteBackup(
  backupId: string,
  sourceRef?: string | null,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<void> {
  return requestApi<void>(
    `/api/v1/backups/${encodeURIComponent(backupId)}${sourceQuery(sourceRef)}`,
    { method: "DELETE", signal: options.signal },
    async (response, session) => {
      await expectOk(response, session);
      session.assertCurrent();
    },
  );
}

export async function downloadBackup(
  backupId: string,
  sourceRef?: string | null,
  options: Pick<GetJsonOptions, "signal"> = {},
): Promise<void> {
  return requestApi(
    `/api/v1/backups/${encodeURIComponent(backupId)}/download${sourceQuery(sourceRef)}`,
    { cache: "no-store", signal: options.signal },
    async (res, session) => {
      await expectOk(res, session);
      const blob = await res.blob();
      session.assertCurrent();
      const disposition = res.headers.get("content-disposition") ?? "";
      const filename =
        disposition.match(/filename="([^"]+)"/)?.[1] ?? `printstash-backup-${backupId}.tar.gz`;
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    },
  );
}
