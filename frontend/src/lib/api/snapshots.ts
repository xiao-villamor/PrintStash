import type { BackupRestoreResult } from "@/lib/api/backup";
import {
  downloadAuthenticatedFile,
  getJson,
  jsonHeaders,
  requestApi,
  type GetJsonOptions,
} from "@/lib/api/request";
import type { JobAccepted } from "@/types";

const ROOT = "/api/v1/snapshots";

type Cancellable = Pick<GetJsonOptions, "signal">;

export type SnapshotRepositoryState = "pending" | "ready" | "failed" | "locked";
export type SnapshotOutcome = "queued" | "publishing" | "completed" | "failed" | "cancelled";
export type SnapshotAction = "refresh" | "create" | "check" | "verify" | "export" | "retry";

/** A failure that stands until the same kind of work succeeds. */
export interface SnapshotRepositoryProblem {
  kind: "snapshot" | "copy" | "check" | "damage" | "contents";
  code: string;
  at: string;
}

export interface SnapshotRepository {
  id: string;
  name: string;
  location: string;
  connection_id: number | null;
  rustic_id: string | null;
  state: SnapshotRepositoryState;
  primary_id: string | null;
  revision: number;
  enabled: boolean;
  automatic: boolean;
  time_utc: string;
  checked_at: string | null;
  last_snapshot_at: string | null;
  problems: SnapshotRepositoryProblem[];
  error_code: string | null;
  same_disk: boolean;
  latest_job_id: string | null;
  latest_outcome: SnapshotOutcome | null;
}

export interface SnapshotOverview {
  available: boolean;
  reason: string | null;
  root: string;
  retention_enabled: boolean;
  repositories: SnapshotRepository[];
}

export interface SnapshotEntry {
  snapshot_id: string;
  created_at: string;
  verified_at: string | null;
  failed_check_at: string | null;
  size_bytes: number;
  added_bytes: number;
  backup_id: string;
  original: string | null;
}

export interface SnapshotPage {
  items: SnapshotEntry[];
  total: number;
}

/** A checked copy on the server: ready to restore, or the one a stopped restore needs. */
export interface PreparedSnapshot {
  export_id: string;
  snapshot_id: string;
  repository_name: string | null;
  created_at: string;
  size_bytes: number;
  expires_at: string;
  interrupted: boolean;
}

export interface SnapshotEnrollment {
  mode: "create" | "open";
  name: string;
  location: string;
  connection_id: number | null;
  primary_id: string | null;
  password: string;
  confirmed: boolean;
}

export interface SnapshotRepositoryUpdate {
  revision: number;
  enabled: boolean;
  automatic: boolean;
  time_utc: string;
}

export interface SnapshotActionRequest {
  revision: number;
  snapshot_id?: string;
}

const repositoryUrl = (id: string) => `${ROOT}/repositories/${encodeURIComponent(id)}`;
const exportUrl = (id: string) => `${ROOT}/exports/${encodeURIComponent(id)}`;

function post<T>(url: string, body: string, options: Cancellable): Promise<T> {
  return requestApi<T>(url, {
    method: "POST",
    headers: jsonHeaders(),
    body,
    signal: options.signal,
  });
}

export function getSnapshotOverview(options: GetJsonOptions = {}): Promise<SnapshotOverview> {
  return getJson<SnapshotOverview>(ROOT, options);
}

export function listSnapshotEntries(
  repositoryId: string,
  page: { offset: number; limit: number },
  options: GetJsonOptions = {},
): Promise<SnapshotPage> {
  return getJson<SnapshotPage>(
    `${repositoryUrl(repositoryId)}/entries?offset=${page.offset}&limit=${page.limit}`,
    options,
  );
}

export async function createSnapshotPassword(options: Cancellable = {}): Promise<string> {
  const { password } = await requestApi<{ password: string }>(`${ROOT}/password`, {
    method: "POST",
    headers: jsonHeaders(),
    cache: "no-store",
    signal: options.signal,
  });
  return password;
}

export function enrollSnapshotRepository(
  body: SnapshotEnrollment,
  options: Cancellable = {},
): Promise<JobAccepted> {
  return post<JobAccepted>(`${ROOT}/repositories`, JSON.stringify(body), options);
}

export function unlockSnapshotRepository(
  id: string,
  body: { revision: number; password: string },
  options: Cancellable = {},
): Promise<JobAccepted> {
  return post<JobAccepted>(`${repositoryUrl(id)}/unlock`, JSON.stringify(body), options);
}

export function updateSnapshotRepository(
  id: string,
  body: SnapshotRepositoryUpdate,
  options: Cancellable = {},
): Promise<SnapshotRepository> {
  return requestApi<SnapshotRepository>(repositoryUrl(id), {
    method: "PATCH",
    headers: jsonHeaders(),
    body: JSON.stringify(body),
    signal: options.signal,
  });
}

export function disconnectSnapshotRepository(
  id: string,
  revision: number,
  options: Cancellable = {},
): Promise<void> {
  return requestApi<void>(`${repositoryUrl(id)}?revision=${revision}`, {
    method: "DELETE",
    signal: options.signal,
  });
}

export function startSnapshotAction(
  id: string,
  action: SnapshotAction,
  body: SnapshotActionRequest,
  options: Cancellable = {},
): Promise<JobAccepted> {
  return post<JobAccepted>(`${repositoryUrl(id)}/${action}`, JSON.stringify(body), options);
}

export function listPreparedSnapshots(options: GetJsonOptions = {}): Promise<PreparedSnapshot[]> {
  return getJson<PreparedSnapshot[]>(`${ROOT}/exports`, options);
}

export function downloadSnapshotExport(exportId: string): Promise<void> {
  return downloadAuthenticatedFile(`${exportUrl(exportId)}/download`);
}

export function restoreSnapshotExport(
  exportId: string,
  options: Cancellable = {},
): Promise<BackupRestoreResult> {
  return post<BackupRestoreResult>(
    `${exportUrl(exportId)}/restore`,
    JSON.stringify({ confirmed: true }),
    options,
  );
}
