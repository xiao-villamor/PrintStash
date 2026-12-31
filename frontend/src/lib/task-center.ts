"use client";

import { uploadedModelForJobs, type UploadedModelResult } from "@/lib/model-upload-result";

import { isEarlierApiInstant, parseApiInstant } from "./format";
import { getErrorMessage, isConnectionFailure } from "./errors";
import { getUser, isLoggedIn, onAuthChange } from "./auth-store";
import { getSessionVersion, requireSessionVersion, withSessionRequest } from "./session-transport";

import { listJobs } from "@/lib/api/jobs";
import { getSimilarityRun } from "@/lib/api/similarity";
import { isEventSocketOpen, subscribeEvents } from "@/lib/events";
import type { CollectionNodeRead, DocumentsHome, JobState, JobStatus } from "@/types";
import type { JobKind } from "@/types/models";
import type { LeftOutPieces } from "@/types/multipart-exports";
import type { SimilarityRun } from "@/types/similarity";
import { uiText, knownUiText, uiMessage, type MessageDescriptor } from "./locale";

export type TaskStatus = "pending" | "running" | "completed" | "failed";

/** How the Task Center reads the server's list of the user's Jobs. */
export type JobSource = (trackedJobIds: string[]) => Promise<JobStatus[]>;

let jobSource: JobSource = listJobs;
let similarityRunSource: (id: number) => Promise<SimilarityRun> = getSimilarityRun;

/**
 * Point the Task Center at a different job source. Production keeps the default
 * (`listJobs`); tests inject a stub so the sync state machine can be driven
 * without a network.
 */
export function setJobSource(source: JobSource): void {
  jobSource = source;
}

/** Replace the run reader in tests; production reads the durable Similarity Run. */
export function setSimilarityRunSource(source: (id: number) => Promise<SimilarityRun>): void {
  similarityRunSource = source;
}

/**
 * A Job's state as a task row shows it. `interrupted` is a Job about to run
 * again after its process stopped, so it reads as waiting, not failed; a
 * cancelled Job is finished without a result.
 */
export function taskStatusOf(state: JobState): TaskStatus {
  switch (state) {
    case "queued":
    case "interrupted":
      return "pending";
    case "running":
      return "running";
    case "completed":
      return "completed";
    case "failed":
    case "cancelled":
      return "failed";
  }
}

/**
 * A remote listing reports `<folder> · <n> folders` as one server string. The
 * count is ours to translate; the folder is the user's and stays as written.
 */
export function listingLocation(currentItem: string): string {
  const match = /^(.*) · (\d+) folders$/.exec(currentItem);
  if (!match) return currentItem;
  const [, folder, count] = match;
  return `${folder} · ${uiText("counts.listedFolders", { count: Number(count) })}`;
}

export function multipartExportTitle(name: string): MessageDescriptor {
  return uiMessage("multipart.export.task", { name });
}

function multipartExportOf(job: JobStatus): MultipartExportFile | undefined {
  const { export_id: id, filename, size_bytes: sizeBytes, left_out: leftOut } = job.result ?? {};
  const { placed_pieces: placed, requested_pieces: requested } = job.result ?? {};
  if (id === undefined || filename === undefined || sizeBytes === undefined) return undefined;
  const pieces =
    placed === undefined || requested === undefined ? undefined : { placed, requested };
  return { id, filename, sizeBytes, leftOut: leftOut ?? [], ...(pieces && { pieces }) };
}

function titleForJob(job: JobStatus): MessageDescriptor | string {
  if (job.kind === "library.multipart_export") {
    return job.current_item
      ? multipartExportTitle(job.current_item)
      : uiMessage("multipart.export.action");
  }
  if (job.kind === "ingestion.archive_inspect") return uiMessage("Prepare archive");
  if (job.kind === "printing.slicer_queue") {
    return job.current_item
      ? uiMessage("slicer.taskTitle", { name: job.current_item })
      : uiMessage("slicer.jobLabel");
  }
  if (job.kind.startsWith("ingestion.") && job.kind !== "ingestion.scratch_cleanup") {
    return uiMessage("Import");
  }
  return job.label ?? job.kind;
}

export interface MultipartExportFile {
  id: string;
  filename: string;
  sizeBytes: number;
  leftOut: LeftOutPieces[];
  pieces?: { placed: number; requested: number };
}

export interface ArchiveReviewDraft {
  selected: string[];
  mode: "separate" | "multipart";
  groupName: string | null;
  partNames: Record<string, string>;
  cover: string | null;
  documents: string[];
  collection: CollectionNodeRead | "none" | null;
  restoresTrashed?: boolean;
}

export interface TaskItem {
  id: string;
  title: string;
  detail?: string;
  titleMessage?: MessageDescriptor;
  detailMessage?: MessageDescriptor;
  status: TaskStatus;
  progress: number;
  createdAt: number;
  updatedAt: number;
  uploadedModel?: UploadedModelResult;
  multipartModelId?: number;
  multipartExport?: MultipartExportFile;
  importedDocuments?: { name: string; document_id: number }[];
  documentsHome?: DocumentsHome;
  jobId?: string;
  jobKind?: JobStatus["kind"];
  jobIds?: string[];
  similarityRunId?: number;
  expectedJobCount?: number;
  stage?: JobStatus["stage"];
  processed?: number;
  total?: number | null;
  succeeded?: number;
  deduplicated?: number;
  skipped?: number;
  failed?: number;
  completion?: JobStatus["completion"];
  /** The Job's own state; `interrupted` and `cancelled` refine `status`. */
  jobState?: JobState;
  jobReason?: string | null;
  currentItem?: string | null;
  error?: string | null;
  serverUpdatedAt?: string | null;
  retryable?: boolean;
  uploadSessionId?: string;
  uploadPaused?: boolean;
  uploadWaiting?: boolean;
  staging?: JobStatus["staging"];
  failedItems?: Array<{ name: string; reason: string; retryable: boolean }>;
  archiveCollection?: string | null;
  archiveTags?: string[];
  archiveReviewDone?: boolean;
  archiveDraft?: ArchiveReviewDraft;
  archiveUploading?: boolean;
  archiveSizeBytes?: number;
  archiveTransferredBytes?: number;
  archiveSpeedBytesPerSecond?: number;
  archiveEtaSeconds?: number;
  /** Mirrors work the server does by itself; never kept across a reload. */
  ambient?: boolean;
}

export function needsArchiveReview(task: TaskItem): boolean {
  return (
    task.jobKind === "ingestion.archive_inspect" &&
    task.status === "completed" &&
    !task.archiveReviewDone &&
    task.jobId !== undefined
  );
}

export function finishedPartially(task: TaskItem): boolean {
  return task.status === "completed" && (task.failed ?? 0) > 0;
}

const REVIEWED_IN_PENDING_IMPORTS: ReadonlySet<JobKind> = new Set([
  "ingestion.inbox_import",
  "ingestion.inbox_resolve",
]);

/**
 * How unfinished work goes on. Its own Job resumes only what is missing; a direct
 * upload needs its file again, which the upload controls ask for.
 */
export function retryRoute(task: TaskItem): "job" | "pending-imports" | null {
  if (task.status !== "failed" && !finishedPartially(task)) return null;
  if (!task.retryable || !task.jobId || !task.jobKind || task.uploadSessionId) return null;
  if (task.jobKind === "ingestion.artifact_upload") return null;
  return REVIEWED_IN_PENDING_IMPORTS.has(task.jobKind) ? "pending-imports" : "job";
}

const TASK_EVENT = "printstash:tasks-changed";
const OWNER_KEY = "printstash:task-owner:v1";
const STORAGE_KEY = "printstash:import-tasks:v1";
const DISMISSED_JOBS_KEY = "printstash:dismissed-import-jobs:v1";
const TERMINAL_EVENT = "printstash:import-job-terminal";
const EMITTED_TERMINALS_KEY = "printstash:emitted-import-terminals:v1";
const UNSEEN_JOB_NOTICE_MS = 24 * 60 * 60 * 1000;

declare global {
  interface WindowEventMap {
    /** Dispatched by `publishTerminal` with the job that reached a terminal state. */
    [TERMINAL_EVENT]: CustomEvent<JobStatus>;
  }
}

/**
 * True when this module runs against a real DOM. Task Center state lives in
 * `localStorage` and `window` events, so every entry point that touches either
 * checks this first and degrades to a no-op during server-side rendering.
 */
const isBrowser = (): boolean => "window" in globalThis;

let tasks: TaskItem[] = loadTasks();
const dismissedJobIds = loadDismissedJobIds();
const emittedTerminalJobIds = loadIdSet(EMITTED_TERMINALS_KEY);
const terminalJobs = new Map<string, JobStatus>();
let jobsEndedBeforePageOpened: ReadonlySet<string> | null = null;
let pageOpenedAt = Date.now();
interface TerminalWaiter {
  resolve: (job: JobStatus) => void;
  reject: (error: Error) => void;
}
const terminalWaiters = new Map<string, Set<TerminalWaiter>>();

/** The server no longer reports a Job this browser was waiting on. */
export class JobStatusUnavailableError extends Error {
  constructor(readonly jobId: string) {
    super("job_status_unavailable");
    this.name = "JobStatusUnavailableError";
  }
}
const JOB_NOTICE_BATCH_MS = 250;
// A running Job reports progress several times a second (a library scan does
// for hours). Its row's counts refresh at this pace; a new Job or a change of
// state still refreshes within the batch window.
const JOB_PROGRESS_SNAPSHOT_MS = 2_000;
const CONNECTED_JOB_POLL_MS = 10_000;
const DISCONNECTED_JOB_POLL_MS = 1_000;

let syncTimer: ReturnType<typeof setTimeout> | null = null;
let syncDueAt: number | null = null;
let syncRetryAt: number | null = null;
let syncSubscribers = 0;
let syncFailures = 0;
let serverUnreachable = false;
let syncInFlight = false;
let lastSnapshotAt: number | null = null;
let syncWakePending: number | null = null;
let taskStoreEpoch = 0;
let syncFlight: { epoch: number; promise: Promise<boolean> } | null = null;

interface TaskScope {
  epoch: number;
  version: number;
}
const terminalEventScopes = new WeakMap<Event, TaskScope>();

function isCurrentScope(scope: TaskScope): boolean {
  return scope.epoch === taskStoreEpoch && scope.version === getSessionVersion();
}

function assertTaskScope(scope: TaskScope): void {
  requireSessionVersion(scope.version);
  if (scope.epoch !== taskStoreEpoch) throw new DOMException("task_scope_changed", "AbortError");
}

function clearPersistedTasks(): void {
  if (!isBrowser()) return;
  try {
    // Invalidate ownership first even when a browser refuses individual removals.
    localStorage.setItem(OWNER_KEY, "null");
  } catch {
    // Storage can be unavailable; in-memory retirement still takes effect.
  }
  for (const key of [STORAGE_KEY, DISMISSED_JOBS_KEY, EMITTED_TERMINALS_KEY, OWNER_KEY]) {
    try {
      localStorage.removeItem(key);
    } catch {
      // Attempt every key even when another removal was blocked.
    }
  }
}

function ownsPersistedTasks(): boolean {
  const owner = getUser();
  if (owner && localStorage.getItem(OWNER_KEY) === JSON.stringify(owner.id)) return true;
  clearPersistedTasks();
  return false;
}

function persistOwner(): void {
  localStorage.setItem(OWNER_KEY, JSON.stringify(getUser()?.id ?? null));
}

function loadTasks(): TaskItem[] {
  if (!isBrowser()) return [];
  try {
    // Only `persist()` writes this key, so the stored payload is a TaskItem[]
    // snapshot; a hand-edited or truncated value falls through to the catch.
    if (!ownsPersistedTasks()) return [];
    const parsed: TaskItem[] | null = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "[]");
    return Array.isArray(parsed)
      ? keepVisibleTasks(parsed.filter((task) => !task.ambient)).map(recoverTaskAfterReload)
      : [];
  } catch {
    return [];
  }
}

/** Browser work loses its files and execution loop when the tab reloads. */
function recoverTaskAfterReload(task: TaskItem): TaskItem {
  if (task.status !== "pending" && task.status !== "running") return task;
  if (
    !task.archiveUploading &&
    (task.jobId !== undefined || !!task.jobIds?.length || task.similarityRunId !== undefined)
  )
    return task;

  const resumable = task.uploadSessionId !== undefined && !task.archiveUploading;
  const message = task.archiveUploading
    ? "ZIP upload interrupted. Select the file again."
    : resumable
      ? "Upload interrupted. Select the same file to resume."
      : "Task interrupted. Start it again.";
  return {
    ...task,
    archiveUploading: false,
    status: "failed",
    // Restoring persisted work runs before the locale catalog is loaded.
    // taskDetail translates the descriptor when the task is displayed.
    detail: message,
    detailMessage: uiMessage(message),
    error: null,
    progress: 100,
    retryable: resumable,
    uploadPaused: resumable,
    uploadWaiting: false,
  };
}

function keepVisibleTasks(items: TaskItem[]): TaskItem[] {
  let ordinary = 0;
  return items.filter((item) => needsArchiveReview(item) || ordinary++ < 20);
}

function loadDismissedJobIds(): Set<string> {
  return loadIdSet(DISMISSED_JOBS_KEY);
}

function loadIdSet(key: string): Set<string> {
  if (!isBrowser()) return new Set();
  try {
    // Written only by `persistIdSet`, which stores an array of job ids.
    if (!ownsPersistedTasks()) return new Set();
    const parsed: string[] | null = JSON.parse(localStorage.getItem(key) ?? "[]");
    return new Set(Array.isArray(parsed) ? parsed.slice(0, 200) : []);
  } catch {
    return new Set();
  }
}

function persistIdSet(key: string, values: Set<string>): void {
  if (!isBrowser()) return;
  persistOwner();
  localStorage.setItem(key, JSON.stringify([...values].slice(-200)));
}

function persist(): void {
  if (!isBrowser()) return;
  persistOwner();
  localStorage.setItem(STORAGE_KEY, JSON.stringify(tasks));
}

function persistDismissedJobIds(): void {
  persistIdSet(DISMISSED_JOBS_KEY, dismissedJobIds);
}

function emit() {
  if (!isBrowser()) return;
  window.dispatchEvent(new CustomEvent(TASK_EVENT));
}

function clampProgress(progress: number): number {
  return Math.max(0, Math.min(100, Math.round(progress)));
}

let newestFirst: { of: TaskItem[]; list: TaskItem[] } | null = null;

/** The tasks, newest first. Every read returns the same list until one changes. */
export function listTasks(): TaskItem[] {
  if (newestFirst?.of !== tasks)
    newestFirst = { of: tasks, list: tasks.toSorted((a, b) => b.updatedAt - a.updatedAt) };
  return newestFirst.list;
}

type TaskText = string | MessageDescriptor;
type TaskPatch = Partial<Omit<TaskItem, "id" | "title" | "detail" | "createdAt" | "updatedAt">> & {
  title?: TaskText;
  detail?: TaskText;
};

function taskTextPatch(input: TaskPatch): Partial<TaskItem> {
  const { title, detail, ...rest } = input;
  if (title !== undefined) {
    rest.titleMessage = title instanceof Object ? title : undefined;
  }
  if (detail !== undefined) {
    rest.detailMessage = detail instanceof Object ? detail : undefined;
  }
  const result: Partial<TaskItem> = { ...rest };
  if (title !== undefined)
    result.title = title instanceof Object ? uiText(title.key, title.values) : title;
  if (detail !== undefined)
    result.detail = detail instanceof Object ? uiText(detail.key, detail.values) : detail;
  return result;
}

export function taskTitle(task: TaskItem): string {
  return task.titleMessage
    ? uiText(task.titleMessage.key, task.titleMessage.values)
    : knownUiText(task.title);
}

export function taskDetail(task: TaskItem): string | undefined {
  if (task.detailMessage) return uiText(task.detailMessage.key, task.detailMessage.values);
  if (task.archiveReviewDone) return uiText("Files selected for import");
  if (task.status === "failed" && task.error)
    return task.jobKind === "backups.snapshot"
      ? detailForJob({ kind: task.jobKind, state: task.jobState ?? "failed" })
      : getErrorMessage(task.error);
  if (
    (task.jobId || task.jobIds?.length) &&
    (task.stage || task.jobState) &&
    task.status !== "failed"
  ) {
    return detailForJob({
      job_id: task.jobId,
      kind: task.jobKind,
      state: task.jobState ?? (task.status === "pending" ? "queued" : task.status),
      stage: task.stage,
      processed: task.processed,
      total: task.total,
      succeeded: task.succeeded,
      deduplicated: task.deduplicated,
      skipped: task.skipped,
      failed: task.failed,
      completion: task.completion,
      current_item: task.currentItem,
      error: task.error,
    });
  }
  return task.detail
    ? task.status === "failed"
      ? getErrorMessage(task.detail)
      : knownUiText(task.detail)
    : undefined;
}

export function createTask(input: TaskPatch & { title: TaskText }): string {
  const now = Date.now();
  const id = `${now}-${Math.random().toString(36).slice(2, 8)}`;
  tasks = keepVisibleTasks([
    {
      id,
      ...taskTextPatch(input),
      title:
        input.title instanceof Object ? uiText(input.title.key, input.title.values) : input.title,
      status: input.status ?? "pending",
      progress: clampProgress(input.progress ?? 0),
      createdAt: now,
      updatedAt: now,
    },
    ...tasks,
  ]);
  persist();
  emit();
  return id;
}

export function updateTask(id: string, patch: TaskPatch): void {
  const now = Date.now();
  tasks = tasks.map((task) => {
    if (task.id !== id) return task;
    const next: TaskItem = { ...task, ...taskTextPatch(patch), updatedAt: now };
    next.progress = patch.progress === undefined ? task.progress : clampProgress(patch.progress);
    // A completed task always reads as fully done, whatever progress it reported.
    if (patch.status === "completed") next.progress = 100;
    return next;
  });
  persist();
  emit();
}

/**
 * Keep an unfinished review with its task, without announcing a change of the task.
 * It outlives a reload only while the browser's storage has room for it.
 */
export function keepArchiveDraft(taskId: string, draft: ArchiveReviewDraft): boolean {
  tasks = tasks.map((task) => (task.id === taskId ? { ...task, archiveDraft: draft } : task));
  try {
    persist();
    return true;
  } catch {
    return false;
  }
}

export function linkTaskToJob(taskId: string, jobId: string): void {
  const task = tasks.find((item) => item.id === taskId);
  if (!task) return;
  const jobIds = [...new Set([...(task.jobIds ?? []), jobId])];
  dismissedJobIds.delete(jobId);
  persistDismissedJobIds();
  updateTask(taskId, { jobIds });
  wakeImportJobSync();
}

/** Attach a one-job import to an existing browser task without losing its review metadata. */
export function attachTaskToImportJob(taskId: string, jobId: string): void {
  if (!tasks.some((task) => task.id === taskId)) return;
  // A socket snapshot may discover the Job before the upload receipt arrives.
  // The local workflow owns its name and review destination; adopt that Job.
  tasks = tasks.filter((task) => task.id === taskId || task.jobId !== jobId);
  dismissedJobIds.delete(jobId);
  persistDismissedJobIds();
  updateTask(taskId, {
    jobId,
    archiveUploading: false,
    archiveSpeedBytesPerSecond: undefined,
    archiveEtaSeconds: undefined,
    status: "pending",
    detail: uiMessage("Queued · continues in background"),
  });
  const terminal = terminalJobs.get(jobId);
  if (terminal)
    applyJob(terminal, new Set(), { epoch: taskStoreEpoch, version: getSessionVersion() });
  wakeImportJobSync();
}

export function clearCompletedTasks(): void {
  for (const task of tasks) {
    if ((task.status !== "completed" && task.status !== "failed") || needsArchiveReview(task))
      continue;
    if (task.jobId) dismissedJobIds.add(task.jobId);
    for (const jobId of task.jobIds ?? []) dismissedJobIds.add(jobId);
  }
  tasks = tasks.filter((task) =>
    task.status !== "completed" && task.status !== "failed" ? true : needsArchiveReview(task),
  );
  persistDismissedJobIds();
  persist();
  emit();
}

/** Forget browser projections without cancelling durable server Jobs. */
function retireTasks(errorForWaiter: (jobId: string) => Error): void {
  taskStoreEpoch += 1;
  syncFlight = null;
  syncInFlight = false;
  syncWakePending = null;
  syncFailures = 0;
  serverUnreachable = false;
  syncRetryAt = null;
  clearSyncTimer();
  tasks = [];
  dismissedJobIds.clear();
  emittedTerminalJobIds.clear();
  terminalJobs.clear();
  jobsEndedBeforePageOpened = null;
  pageOpenedAt = Date.now();
  const waiters = [...terminalWaiters.entries()];
  terminalWaiters.clear();
  for (const [jobId, entries] of waiters)
    for (const waiter of entries) waiter.reject(errorForWaiter(jobId));
  clearPersistedTasks();
  emit();
}

/** A successful first-run setup starts a new database with no prior Jobs. */
export function resetTasksForNewSetup(): void {
  retireTasks((jobId) => new JobStatusUnavailableError(jobId));
}

/** Bootstrap owns this listener outside React's mount/unmount lifecycle. */
export function startTaskCenterSessionScope(): () => void {
  return onAuthChange(() => {
    retireTasks(() => new DOMException("task_session_changed", "AbortError"));
    if (isLoggedIn()) scheduleImportJobSync(0);
  });
}

function detailForJob(job: Pick<JobStatus, "state"> & Partial<JobStatus>): string {
  if (job.state === "cancelled" && job.error === "derivative_group_disabled")
    return uiText("Processing disabled");
  if (job.state === "cancelled") return uiText("Cancelled");
  if (job.state === "interrupted") return uiText("Interrupted · resumes automatically");
  if (job.kind === "backups.create" || job.kind === "backups.automatic") {
    if (job.state === "completed") {
      return job.completion === "partial"
        ? uiText("Backup created; some destinations failed")
        : uiText("Backup created");
    }
    if (job.state === "failed")
      return job.error ? getErrorMessage(job.error) : uiText("Backup failed");
    if (job.stage === null || job.stage === undefined) return uiText("Waiting for backup worker");
    switch (job.stage) {
      case "snapshotting":
        return uiText("Snapshotting database · continues in background");
      case "archiving":
        return job.total === null || job.total === undefined
          ? uiText("Archiving files · continues in background")
          : uiText("Archiving {processed} of {total} files · continues in background", {
              processed: job.processed ?? 0,
              total: job.total,
            });
      case "verifying":
        return uiText("Verifying backup archive · continues in background");
      case "publishing":
        return job.current_item
          ? uiText("Publishing backup to {destination} · continues in background", {
              destination: job.current_item,
            })
          : uiText("Publishing backup · continues in background");
      case "finalizing":
        return uiText("Finishing backup · continues in background");
      default:
        throw new Error(`invalid_backup_stage:${job.stage}`);
    }
  }
  if (job.kind === "backups.snapshot" && job.state === "completed") return uiText("completed");
  if (job.kind === "backups.snapshot" && job.state === "failed")
    return uiText("snapshots.jobFailed");
  if (job.kind === "sources.scan" && job.stage === "discovering") {
    const found = job.processed ?? 0;
    const where = job.current_item ? listingLocation(job.current_item) : null;
    return where
      ? uiText(
          "Listing the remote source · {found} files found · {where} · continues in background",
          { found, where },
        )
      : uiText("Listing the remote source · {found} files found · continues in background", {
          found,
        });
  }
  if (job.kind === "library.multipart_export" && job.state === "queued")
    return uiText("Waiting to start");
  if (job.kind === "library.multipart_export" && job.state === "running") {
    return uiText(
      job.stage === "archiving" ? "multipart.export.writing" : "multipart.export.measuring",
    );
  }
  const stage = knownUiText(job.stage ?? (job.state === "queued" ? "pending" : job.state));
  const count = job.total == null ? "" : ` ${job.processed ?? 0}/${job.total}`;
  const item = job.current_item ? ` · ${job.current_item}` : "";
  if (job.state === "completed") {
    if (job.kind === "ingestion.archive_inspect") return uiText("Ready to choose ZIP files");
    if (job.kind === "library.multipart_export") {
      return uiText(
        job.completion === "partial" ? "multipart.export.readyPartial" : "multipart.export.ready",
      );
    }
    if (job.completion === "partial") {
      return uiText("{succeeded} succeeded · {failed} failed", {
        succeeded: job.succeeded ?? 0,
        failed: job.failed ?? 0,
      });
    }
    return uiText(
      "{succeeded} succeeded, {deduplicated} deduplicated, {skipped} skipped, {failed} failed",
      {
        succeeded: job.succeeded ?? 0,
        deduplicated: job.deduplicated ?? 0,
        skipped: job.skipped ?? 0,
        failed: job.failed ?? 0,
      },
    );
  }
  if (job.state === "failed")
    return job.error
      ? getErrorMessage(job.error)
      : uiText("Import failed before anything was added");
  if (job.kind === "ingestion.archive_selection" && job.stage === "ingesting" && job.total != null)
    return uiText("{succeeded} of {total} models imported · continues in background", {
      succeeded: job.succeeded ?? 0,
      total: job.total,
    });
  return uiText("{stage}{count}{item} · continues in background", { stage, count, item });
}

function isTerminal(job: JobStatus): boolean {
  return job.state === "completed" || job.state === "failed" || job.state === "cancelled";
}

function isActive(job: JobStatus): boolean {
  return !isTerminal(job);
}

function publishTerminal(job: JobStatus, scope: TaskScope): void {
  assertTaskScope(scope);
  if (!isTerminal(job)) return;
  terminalJobs.set(job.job_id, job);
  for (const waiter of terminalWaiters.get(job.job_id) ?? []) {
    assertTaskScope(scope);
    waiter.resolve(job);
  }
  assertTaskScope(scope);
  terminalWaiters.delete(job.job_id);
  if (emittedTerminalJobIds.has(job.job_id) || !isBrowser()) return;
  emittedTerminalJobIds.add(job.job_id);
  persistIdSet(EMITTED_TERMINALS_KEY, emittedTerminalJobIds);
  if (job.error !== "derivative_group_disabled") {
    const event = new CustomEvent<JobStatus>(TERMINAL_EVENT, { detail: job });
    terminalEventScopes.set(event, scope);
    window.dispatchEvent(event);
    assertTaskScope(scope);
  }
}

/** A Job that vanished has no status to report: its waiters fail, nobody is told it completed. */
function rejectLostJob(jobId: string): void {
  for (const waiter of terminalWaiters.get(jobId) ?? []) {
    waiter.reject(new JobStatusUnavailableError(jobId));
  }
  terminalWaiters.delete(jobId);
}

/** Follows a failed task's Job again after the server accepted its retry. */
export function resumeRetriedJob(taskId: string, job: JobStatus): void {
  terminalJobs.delete(job.job_id);
  emittedTerminalJobIds.delete(job.job_id);
  persistIdSet(EMITTED_TERMINALS_KEY, emittedTerminalJobIds);
  updateTask(taskId, {
    completion: job.completion,
    failed: job.failed,
    failedItems: undefined,
    status: taskStatusOf(job.state),
    jobState: job.state,
    jobReason: job.error,
    detail: detailForJob(job),
    progress: 0,
    retryable: job.retryable,
    error: job.error,
    serverUpdatedAt: job.updated_at,
  });
  wakeImportJobSync();
}

function isRefusedSlicerPrint(job: JobStatus): boolean {
  return job.kind === "printing.slicer_queue" && job.state === "failed";
}

function endedRecently(job: JobStatus): boolean {
  const endedAt = parseApiInstant(job.updated_at);
  return endedAt !== null && Date.now() - endedAt.getTime() <= UNSEEN_JOB_NOTICE_MS;
}

function applyJob(job: JobStatus, unseenNoticeIds: ReadonlySet<string>, scope: TaskScope): void {
  assertTaskScope(scope);
  if (dismissedJobIds.has(job.job_id)) return;
  const existing = tasks.find(
    (task) => task.jobId === job.job_id || task.jobIds?.includes(job.job_id),
  );
  // The reconnect endpoint includes a bounded terminal history so a locally
  // tracked job can still observe completion after a reload. Do not turn that
  // history into new Task Center rows: repeated syncs could otherwise evict
  // freshly queued browser-local uploads before they receive their job IDs.
  if (!existing && isTerminal(job) && !unseenNoticeIds.has(job.job_id)) {
    if (!jobsEndedBeforePageOpened?.has(job.job_id)) publishTerminal(job, scope);
    return;
  }
  if (existing?.status === "completed" || existing?.status === "failed") {
    if (isTerminal(job)) publishTerminal(job, scope);
    return;
  }
  // A late, older snapshot must not undo newer progress. A terminal status
  // always ends an unfinished task, whatever its stamp: the server's clock may
  // step back between two writes (an NTP or VM resync) and stamp the end of a
  // Job before its start.
  if (
    !isTerminal(job) &&
    existing?.serverUpdatedAt &&
    job.updated_at &&
    isEarlierApiInstant(job.updated_at, existing.serverUpdatedAt)
  )
    return;
  const status =
    job.state === "cancelled" && job.error === "derivative_group_disabled"
      ? "completed"
      : taskStatusOf(job.state);
  const patch = {
    uploadedModel: uploadedModelForJobs([job]),
    multipartModelId: job.result?.multipart_model_id,
    multipartExport: multipartExportOf(job),
    importedDocuments: job.result?.documents,
    documentsHome: job.result?.documents_home,
    jobId: job.job_id,
    jobKind: job.kind,
    status,
    jobState: job.state,
    jobReason: job.error,
    progress: job.progress ?? (job.total ? ((job.processed ?? 0) / job.total) * 100 : 0),
    detail: detailForJob(job),
    stage: job.stage,
    processed: job.processed,
    total: job.total,
    succeeded: job.succeeded,
    deduplicated: job.deduplicated,
    skipped: job.skipped,
    failed: job.failed,
    completion: job.completion,
    retryable: job.retryable,
    failedItems: job.failed_items,
    staging: job.staging,
    currentItem: job.current_item,
    error: job.error,
    serverUpdatedAt: job.updated_at,
  };
  if (existing) updateTask(existing.id, patch);
  else createTask({ title: titleForJob(job), ...patch });
  publishTerminal(job, scope);
}

function applyGroupedJobs(task: TaskItem, jobs: JobStatus[], scope: TaskScope): void {
  for (const job of jobs) publishTerminal(job, scope);
  assertTaskScope(scope);
  if (task.status === "completed" || task.status === "failed") return;
  const expected = Math.max(task.expectedJobCount ?? task.jobIds?.length ?? 1, 1);
  const failedJob = jobs.find(
    (job) =>
      job.state === "failed" ||
      (job.state === "cancelled" && job.error !== "derivative_group_disabled"),
  );
  if (failedJob) {
    updateTask(task.id, {
      status: "failed",
      progress: 100,
      detail: failedJob.state === "cancelled" ? "Cancelled" : (failedJob.error ?? "Upload failed"),
    });
    return;
  }

  const allCompleted =
    jobs.length >= expected &&
    jobs.every(
      (job) =>
        job.state === "completed" ||
        (job.state === "cancelled" && job.error === "derivative_group_disabled"),
    );
  if (allCompleted) {
    const disabled = jobs.some((job) => job.error === "derivative_group_disabled");
    updateTask(task.id, {
      uploadedModel: uploadedModelForJobs(jobs),
      jobReason: disabled ? "derivative_group_disabled" : null,
      status: "completed",
      progress: 100,
      detail: disabled
        ? uiMessage("Processing disabled")
        : expected === 1
          ? uiMessage("Upload processed")
          : uiMessage("files.processed", { count: expected }),
    });
    return;
  }

  const current = [...jobs].reverse().find(isActive);
  const completedProgress = jobs.reduce(
    (sum, job) => sum + (job.state === "completed" ? 100 : (job.progress ?? 0)),
    0,
  );
  updateTask(task.id, {
    status: jobs.some((job) => job.state === "running" || job.state === "completed")
      ? "running"
      : "pending",
    progress: completedProgress / expected,
    detail: current ? detailForJob(current) : (task.detailMessage ?? task.detail),
    jobState: current?.state,
    stage: current?.stage,
    currentItem: current?.current_item,
    processed: current?.processed,
    total: current?.total,
  });
}

export function trackImportJob(jobId: string, title: TaskText): string {
  const existing = tasks.find((task) => task.jobId === jobId || task.jobIds?.includes(jobId));
  if (existing) return existing.id;
  const taskId = createTask({
    title,
    detail: uiMessage("Queued · continues in background"),
    status: "pending",
    progress: 0,
    jobId,
  });
  wakeImportJobSync();
  return taskId;
}

function similarityTaskStatus(run: SimilarityRun): TaskStatus {
  switch (run.state) {
    case "queued":
      return "pending";
    case "running":
    case "cancelling":
      return "running";
    case "completed":
      return "completed";
    case "cancelled":
    case "failed":
      return "failed";
  }
}

function similarityTaskDetail(run: SimilarityRun): MessageDescriptor {
  switch (run.state) {
    case "queued":
      return uiMessage("similarity.run.queued");
    case "running":
      return uiMessage("similarity.progress", {
        processed: run.counters.artifacts_processed ?? 0,
        verified: run.counters.verified ?? 0,
      });
    case "cancelling":
      return uiMessage("similarity.run.cancelling");
    case "completed":
      return uiMessage("similarity.run.completed");
    case "cancelled":
      return uiMessage("similarity.run.cancelled");
    case "failed":
      return uiMessage("similarity.runFailed");
  }
}

function applySimilarityRun(run: SimilarityRun): void {
  const task = tasks.find((item) => item.similarityRunId === run.id);
  if (!task || task.status === "completed" || task.status === "failed") return;
  updateTask(task.id, {
    status: similarityTaskStatus(run),
    detail: similarityTaskDetail(run),
    progress: run.state === "completed" ? 100 : task.progress,
  });
}

/** One Task follows the complete scan, even when the engine uses several Jobs. */
export function trackSimilarityRun(run: SimilarityRun): string {
  const existing = tasks.find((task) => task.similarityRunId === run.id);
  if (existing) {
    applySimilarityRun(run);
    return existing.id;
  }
  const id = createTask({
    title: uiMessage("similarity.taskTitle"),
    detail: similarityTaskDetail(run),
    status: similarityTaskStatus(run),
    progress: run.state === "completed" ? 100 : 0,
    similarityRunId: run.id,
  });
  wakeImportJobSync();
  return id;
}

export function waitForImportJob(
  jobId: string,
  title: TaskText = "Import",
  timeoutMs = 15 * 60_000,
): Promise<JobStatus> {
  trackImportJob(jobId, title);
  const scope = { epoch: taskStoreEpoch, version: getSessionVersion() };
  const known = terminalJobs.get(jobId);
  if (known)
    return withSessionRequest(async () => {
      await Promise.resolve();
      assertTaskScope(scope);
      return known;
    });
  return withSessionRequest(() =>
    new Promise<JobStatus>((resolve, reject) => {
      const stopSync = startImportJobSync();
      const settle = () => {
        clearTimeout(timeout);
        stopSync();
      };
      const waiter: TerminalWaiter = {
        resolve: (job) => {
          settle();
          resolve(job);
        },
        reject: (error) => {
          settle();
          reject(error);
        },
      };
      const expire = () => {
        if (serverUnreachable) {
          timeout = setTimeout(expire, timeoutMs);
          return;
        }
        terminalWaiters.get(jobId)?.delete(waiter);
        stopSync();
        reject(new Error("Timed out waiting for ingestion to complete"));
      };
      let timeout = setTimeout(expire, timeoutMs);
      const waiters = terminalWaiters.get(jobId) ?? new Set();
      waiters.add(waiter);
      terminalWaiters.set(jobId, waiters);
      void syncImportJobs().catch(() => {
        if (isCurrentScope(scope)) wakeImportJobSync();
      });
    }).then((job) => {
      assertTaskScope(scope);
      return job;
    }),
  );
}

function reconcileLinkedJobDuplicates(): void {
  const workflowOwners = new Map<string, string>();
  for (const task of tasks) {
    for (const jobId of task.jobIds ?? []) workflowOwners.set(jobId, task.id);
    if (task.jobId && task.archiveSizeBytes !== undefined) workflowOwners.set(task.jobId, task.id);
  }
  const next = tasks.filter(
    (task) =>
      task.jobId === undefined ||
      workflowOwners.get(task.jobId) === undefined ||
      workflowOwners.get(task.jobId) === task.id,
  );
  if (next.length === tasks.length) return;
  tasks = next;
  persist();
  emit();
}

export function syncImportJobs(): Promise<boolean> {
  if (!isLoggedIn()) return Promise.resolve(false);
  if (syncFlight?.epoch === taskStoreEpoch) return syncFlight.promise;
  const scope = { epoch: taskStoreEpoch, version: getSessionVersion() };
  const readJobs = jobSource;
  const readRun = similarityRunSource;
  const promise = withSessionRequest(async (request) => {
    const active = await readSnapshot(scope, readJobs, readRun);
    request.assertCurrent();
    return active;
  }).finally(() => {
    if (syncFlight?.promise === promise) syncFlight = null;
  });
  syncFlight = { epoch: scope.epoch, promise };
  return promise;
}

async function readSnapshot(
  scope: TaskScope,
  readJobs: JobSource,
  readRun: (id: number) => Promise<SimilarityRun>,
): Promise<boolean> {
  assertTaskScope(scope);
  // Older clients created a generic server-job row even after the same job had
  // been linked to its user-facing upload task. The grouped owner is the richer
  // record; remove the duplicate before claiming jobs so persisted stuck rows
  // repair themselves on the first sync after an upgrade.
  reconcileLinkedJobDuplicates();
  assertTaskScope(scope);
  const trackedJobIds = [
    ...new Set(
      tasks
        .filter((task) => task.status === "pending" || task.status === "running")
        .flatMap((task) => task.jobIds ?? (task.jobId ? [task.jobId] : [])),
    ),
  ].slice(0, 20);
  const requestedJobIds = new Set(trackedJobIds);
  const activeRunIds = tasks
    .filter((task) => task.status === "pending" || task.status === "running")
    .flatMap((task) => (task.similarityRunId === undefined ? [] : [task.similarityRunId]));
  const [response, similarityRuns] = await Promise.all([
    readJobs(trackedJobIds),
    Promise.all(activeRunIds.map((id) => readRun(id))),
  ]);
  requireSessionVersion(scope.version);
  if (scope.epoch !== taskStoreEpoch) return false;
  for (const run of similarityRuns) {
    assertTaskScope(scope);
    applySimilarityRun(run);
  }
  const latestScheduledTerminal = response
    .filter((job) => job.kind === "backups.automatic" && isTerminal(job))
    .reduce<JobStatus | null>(
      (latest, job) =>
        latest === null || isEarlierApiInstant(latest.updated_at, job.updated_at) ? job : latest,
      null,
    );
  const unseenNoticeIds = new Set(
    response
      .filter(
        (job) =>
          (job === latestScheduledTerminal || isRefusedSlicerPrint(job)) && endedRecently(job),
      )
      .map((job) => job.job_id),
  );
  jobsEndedBeforePageOpened ??= new Set(
    response
      .filter((job) => {
        if (!isTerminal(job)) return false;
        const endedAt = parseApiInstant(job.updated_at);
        return endedAt !== null && endedAt.getTime() < pageOpenedAt;
      })
      .map((job) => job.job_id),
  );
  const jobs = response.filter((job) => !dismissedJobIds.has(job.job_id));
  const jobsById = new Map(jobs.map((job) => [job.job_id, job]));
  const claimedJobIds = new Set<string>();

  for (const task of tasks) {
    if (!task.jobIds?.length) continue;
    const groupedJobs = task.jobIds
      .map((jobId) => jobsById.get(jobId))
      .filter((job): job is JobStatus => job !== undefined);
    task.jobIds.forEach((jobId) => claimedJobIds.add(jobId));
    assertTaskScope(scope);
    if (groupedJobs.length) applyGroupedJobs(task, groupedJobs, scope);
  }

  jobs
    .filter((job) => !claimedJobIds.has(job.job_id))
    .forEach((job) => applyJob(job, unseenNoticeIds, scope));

  const unavailableDetail =
    "Task status is no longer available. It may have finished while this browser was disconnected.";
  for (const task of tasks) {
    assertTaskScope(scope);
    if (task.status !== "pending" && task.status !== "running") continue;
    const linkedJobIds = task.jobIds ?? (task.jobId ? [task.jobId] : []);
    const missingJobIds = linkedJobIds.filter(
      (jobId) => requestedJobIds.has(jobId) && !jobsById.has(jobId),
    );
    if (!missingJobIds.length) continue;
    updateTask(task.id, {
      status: "failed",
      progress: 100,
      detail: unavailableDetail,
      retryable: true,
    });
    for (const jobId of missingJobIds) {
      assertTaskScope(scope);
      rejectLostJob(jobId);
    }
  }
  return (
    jobs.some(isActive) ||
    similarityRuns.some(
      (run) => similarityTaskStatus(run) === "running" || similarityTaskStatus(run) === "pending",
    )
  );
}

function hasTrackedActiveJobs(): boolean {
  return tasks.some(
    (task) =>
      (task.status === "pending" || task.status === "running") &&
      (!!task.jobId || !!task.jobIds?.length || task.similarityRunId !== undefined),
  );
}

function clearSyncTimer(): void {
  syncDueAt = null;
  if (syncTimer !== null) {
    clearTimeout(syncTimer);
    syncTimer = null;
  }
}

function scheduleImportJobSync(delay: number): void {
  if (
    !isBrowser() ||
    !isLoggedIn() ||
    syncSubscribers === 0 ||
    document.visibilityState === "hidden"
  ) {
    return;
  }
  const dueAt = Math.max(Date.now() + delay, syncRetryAt ?? 0);
  // Keep the first notice's deadline: a steady stream must not postpone the
  // snapshot, and a recovery poll must not replace an earlier event refresh.
  if (syncDueAt !== null && syncDueAt <= dueAt) return;
  clearSyncTimer();
  syncDueAt = dueAt;
  syncTimer = setTimeout(
    () => {
      syncTimer = null;
      syncDueAt = null;
      void pollImportJobs();
    },
    Math.max(0, dueAt - Date.now()),
  );
}

async function pollImportJobs(): Promise<void> {
  if (syncInFlight || syncSubscribers === 0 || document.visibilityState === "hidden") {
    return;
  }
  syncInFlight = true;
  lastSnapshotAt = Date.now();
  const scope = { epoch: taskStoreEpoch, version: getSessionVersion() };
  try {
    const serverHasActiveJobs = await syncImportJobs();
    if (!isCurrentScope(scope)) return;
    syncFailures = 0;
    serverUnreachable = false;
    syncRetryAt = null;
    if (serverHasActiveJobs || hasTrackedActiveJobs()) {
      scheduleImportJobSync(isEventSocketOpen() ? CONNECTED_JOB_POLL_MS : DISCONNECTED_JOB_POLL_MS);
    }
  } catch (cause) {
    if (!isCurrentScope(scope)) return;
    syncFailures += 1;
    serverUnreachable = isConnectionFailure(cause);
    // We could not learn whether the server has active work. Retry at a
    // bounded backoff even when this browser has no local task record.
    const delay = Math.min(30_000, 1_000 * 2 ** Math.max(0, syncFailures - 1));
    syncRetryAt = Date.now() + delay;
    clearSyncTimer();
    scheduleImportJobSync(delay);
  } finally {
    if (isCurrentScope(scope)) {
      syncInFlight = false;
      if (syncWakePending !== null) {
        const delay = syncWakePending;
        syncWakePending = null;
        scheduleImportJobSync(delay);
      }
    }
  }
}

function wakeImportJobSync(delay = 0): void {
  if (syncSubscribers === 0) return;
  if (syncInFlight) {
    syncWakePending = Math.min(syncWakePending ?? delay, delay);
    return;
  }
  scheduleImportJobSync(delay);
}

/** How soon a visible Job notice needs a snapshot. */
function jobNoticeDelay(notice: { job_id: string; state: JobState }): number {
  const progressOnly =
    notice.state === "running" &&
    tasks.some(
      (task) =>
        task.status === "running" &&
        (task.jobId === notice.job_id || task.jobIds?.includes(notice.job_id)),
    );
  if (!progressOnly || lastSnapshotAt === null) return JOB_NOTICE_BATCH_MS;
  return Math.max(JOB_NOTICE_BATCH_MS, lastSnapshotAt + JOB_PROGRESS_SNAPSHOT_MS - Date.now());
}

function onVisibilityChange(): void {
  if (document.visibilityState === "hidden") clearSyncTimer();
  else scheduleImportJobSync(0);
}

function onConnectivityRestored(): void {
  syncRetryAt = null;
  wakeImportJobSync();
}

let stopEvents: (() => void) | null = null;

/**
 * Keep the Task Center in step with the server while anyone shows it. The
 * events socket batches Job notices into a snapshot within 250 ms, and the
 * progress of a Job already shown running into one every 2 s. Active
 * work has a 10s recovery poll for missed notices, or 1s without a connection.
 * Reconnects and locally tracked work request an immediate snapshot.
 */
export function startImportJobSync(): () => void {
  if (!isBrowser()) return () => {};
  syncSubscribers += 1;
  if (syncSubscribers === 1) {
    document.addEventListener("visibilitychange", onVisibilityChange);
    window.addEventListener("online", onConnectivityRestored);
    stopEvents = subscribeEvents((notice) => {
      // Administrators receive system maintenance on the shared socket, but
      // /jobs omits it. Older servers omit the hint, so keep their resync behavior.
      if (notice.type === "resync") {
        syncRetryAt = null;
        wakeImportJobSync();
      } else if (notice.type === "job" && notice.task_visible !== false) {
        wakeImportJobSync(jobNoticeDelay(notice));
      }
    });
    // The server's first resync owns the first snapshot. If no socket notice
    // arrives, this bounded fallback still discovers server-owned work.
    scheduleImportJobSync(1_000);
  }
  let stopped = false;
  return () => {
    if (stopped) return;
    stopped = true;
    syncSubscribers = Math.max(0, syncSubscribers - 1);
    if (syncSubscribers === 0) {
      clearSyncTimer();
      syncWakePending = null;
      stopEvents?.();
      stopEvents = null;
      document.removeEventListener("visibilitychange", onVisibilityChange);
      window.removeEventListener("online", onConnectivityRestored);
    }
  };
}

/** Show a new Job under a title this browser knows, also when it was cleared before. */
export function followJob(jobId: string, title: TaskText): void {
  attachTaskToImportJob(createTask({ title }), jobId);
}

export function taskForJob(jobId: string): TaskItem | undefined {
  return tasks.find((task) => task.jobId === jobId);
}

export function subscribeTasks(callback: () => void): () => void {
  if (!isBrowser()) return () => {};
  window.addEventListener(TASK_EVENT, callback);
  return () => window.removeEventListener(TASK_EVENT, callback);
}

export function subscribeImportJobCompletions(
  callback: (job: JobStatus) => void | Promise<void>,
): () => void {
  if (!isBrowser()) return () => {};
  const listener = (event: CustomEvent<JobStatus>) => {
    const scope = terminalEventScopes.get(event);
    if (scope && !isCurrentScope(scope)) return;
    void callback(event.detail);
  };
  window.addEventListener(TERMINAL_EVENT, listener);
  return () => window.removeEventListener(TERMINAL_EVENT, listener);
}
