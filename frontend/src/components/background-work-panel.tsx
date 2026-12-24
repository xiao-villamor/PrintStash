/**
 * Settings → Background work: what every job-running process is doing.
 *
 * One framed work surface (DESIGN.md): current activity and the path to a
 * model's own preview status come first. Queue tools and worker controls are
 * separate views below. It refreshes when the events socket reports a Job
 * change, and on a slow interval as a fallback, because a notice can be dropped.
 */
import type * as React from "react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { Activity, AlertTriangle, Cpu, Layers, Server, RefreshCw } from "lucide-react";
import { listingLocation } from "@/lib/task-center";
import { Link } from "@/lib/link";

import { SettingsCard, SettingsEmptyRow, SettingsSwitch } from "@/components/settings-card";
import { Badge } from "@/components/ui/badge";
import { Button, buttonVariants } from "@/components/ui/button";
import {} from "@/components/ui/card";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { TabBar } from "@/components/ui/tabs";
import { MeshWorkersSection } from "@/components/mesh-workers-section";
import { meshWorkersApi } from "@/lib/api/mesh-workers";
import {
  useBackgroundWork,
  useWorkMutation,
  workApi,
  type BackgroundWorkApi,
  type WorkChange,
  type WorkOutcome,
  type WorkJobsPresentation,
} from "@/features/work/queries";
import { onAuthChange } from "@/lib/auth-store";
import { getSessionVersion, withSessionRequest } from "@/lib/session-transport";
export type { BackgroundWorkApi } from "@/features/work/queries";
import { getErrorMessage, userMessage } from "@/lib/errors";
import { useUiLocale } from "@/lib/i18n";
import { currentLocale, knownUiText, uiText, type MessageKey } from "@/lib/locale";
import { toast } from "@/lib/toast";
import type { DerivativeKind, JobStatus, WorkDefinition, WorkLane } from "@/types";

const COLLAPSED_FAILURE_COUNT = 5;

const LANE_LABELS = {
  captions: "work.lane.captions",
  "derive.light": "work.lane.derive.light",
  "derive.native": "work.lane.derive.native",
  expansion: "work.lane.expansion",
  ingest: "work.lane.ingest",
  maintenance: "work.lane.maintenance",
  network: "work.lane.network",
  notify: "work.lane.notify",
  periodic: "work.lane.periodic",
  printing: "work.lane.printing",
  reconcile: "work.lane.reconcile",
  search: "work.lane.search",
  similarity: "work.lane.similarity",
} satisfies Record<WorkLane["name"], MessageKey>;

const JOB_LABELS = {
  "administration.audit": "Vault audits",
  "analytics.project": "Print analytics projection",
  "analytics.telemetry": "Printer telemetry samples",
  "analytics.telemetry_summary": "Print telemetry summary",
  "analytics.insights": "Print insights",
  "backups.automatic": "Automatic backups",
  "backups.create": "Backups",
  "backups.retry_destination": "Backup destination retries",
  "backups.trash_gc": "Trash and storage garbage collection",
  "derivatives.canonical_3mf": "Compact 3MF downloads",
  "derivatives.gcode": "Sliced-file metadata and thumbnails",
  "derivatives.mesh": "Mesh geometry and thumbnails",
  "derivatives.previews": "Multi-angle previews",
  "derivatives.project_conversion": "Slicer project conversions",
  "derivatives.plates": "3MF plates",
  "derivatives.project_profile": "3MF project settings",
  "derivatives.toolpath": "Toolpath previews",
  "derivatives.viewer_mesh": "Compact 3D viewer meshes",
  "derivatives.viewer_stl": "3D viewer previews",
  "identity.retention": "Session token retention",
  "inference.model_download": "Model downloads",
  "ingestion.archive_inspect": "Archive inspection",
  "ingestion.archive_selection": "Archive imports",
  "ingestion.artifact_upload": "Resumable uploads",
  "ingestion.collection": "Collection imports",
  "ingestion.inbox_import": "Pending Imports",
  "ingestion.inbox_resolve": "Pending Import resolution",
  "ingestion.inbox_retention": "Pending Import retention",
  "ingestion.library_import": "Library imports",
  "ingestion.upload": "Uploads",
  "ingestion.upload_recovery": "Resumable upload expiry",
  "ingestion.url": "URL imports",
  "ingestion.url_selection": "Model page imports",
  "ingestion.samples": "Sample collection",
  "ingestion.scratch_cleanup": "Ingestion temporary files",
  "notifications.deliver": "Notifications",
  "notifications.retention": "Notification history retention",
  "printing.dispatch": "Fleet dispatch",
  "printing.history_sync": "Printer history sync",
  "printing.energy": "energy.jobLabel",
  "printing.settle": "energy.settleLabel",
  "printing.backfill": "energy.backfillLabel",
  "printing.energy_retention": "energy.retentionLabel",
  "search.caption": "Captions",
  "search.caption_queue": "Caption queue",
  "search.expand": "Search expansion",
  "search.generation": "Search index builds",
  "search.index": "Search indexing",
  "search.project": "Search projection",
  "search.repair": "Search repair",
  "similarity.analyze": "Similarity analysis",
  "similarity.verify": "Similarity verification",
  "sources.scan": "Library scans",
  "storage.inventory": "Storage inventory",
  "storage.migrate": "Vault migrations",
  "work.housekeeping": "Background work upkeep",
} satisfies Record<JobStatus["kind"], MessageKey>;

function jobTitle(job: JobStatus): string {
  return job.label ? knownUiText(job.label) : uiText(JOB_LABELS[job.kind]);
}

function formatDateTime(value: string): string {
  return new Intl.DateTimeFormat(currentLocale(), {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function derivativeLabel(kind: DerivativeKind): string {
  switch (kind) {
    case "metadata":
      return uiText("File details");
    case "thumbnail":
      return uiText("Model images");
    case "viewer_stl":
      return uiText("3D preview");
    case "viewer_mesh":
      return uiText("Compact 3D mesh");
    case "previews":
      return uiText("modelPreview.gallery");
    case "project_profile":
      return uiText("3MF project settings");
    case "plates":
      return uiText("3MF plates");
    case "toolpath":
      return uiText("Toolpath previews");
    case "canonical_3mf":
      return uiText("Compact 3MF");
    case "project_conversion":
      return uiText("Slicer conversion");
  }
}

const POLICY_SETTINGS = {
  "derivatives.mesh": "derivatives_mesh_enabled",
  "derivatives.previews": "derivatives_previews_enabled",
  "derivatives.viewer_stl": "derivatives_mesh_enabled",
  "derivatives.viewer_mesh": "derivatives_mesh_enabled",
  "derivatives.canonical_3mf": "derivatives_mesh_enabled",
  "derivatives.project_conversion": "derivatives_mesh_enabled",
  "derivatives.plates": "derivatives_mesh_enabled",
  "derivatives.project_profile": "derivatives_mesh_enabled",
  "derivatives.gcode": "derivatives_gcode_enabled",
  "derivatives.toolpath": "derivatives_toolpath_enabled",
} as const;

function policyPurpose(name: string): string {
  switch (name) {
    case "derivatives.viewer_stl":
      return uiText("3D preview");
    case "derivatives.canonical_3mf":
      return uiText("Compact 3MF downloads");
    case "derivatives.viewer_mesh":
      return uiText("Compact 3D viewer meshes");
    case "derivatives.project_conversion":
      return uiText("Slicer project conversions");
    case "derivatives.mesh":
      return uiText("Mesh metadata and preview images");
    case "derivatives.previews":
      return uiText("Multi-angle Model card views");
    case "derivatives.project_profile":
      return uiText("3MF project settings");
    case "derivatives.plates":
      return uiText("Plates of slicer project 3MFs");
    case "derivatives.gcode":
      return uiText("G-code metadata and embedded thumbnails");
    case "derivatives.toolpath":
      return uiText("Binary G-code toolpath previews");
    default:
      return name;
  }
}

type Pending =
  | { kind: "cancel"; definition: WorkDefinition }
  | { kind: "cancel-job"; job: JobStatus }
  | { kind: "regenerate"; derivative: DerivativeKind };

function SectionHeader({
  icon: Icon,
  title,
  description,
  action,
}: {
  icon: typeof Activity;
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex items-start gap-3 border-t border-border px-4 pb-3 pt-4 first:border-t-0 sm:px-5">
      <div className="flex h-8 w-8 shrink-0 items-center justify-center bg-muted text-foreground">
        <Icon className="h-4 w-4" aria-hidden />
      </div>
      <div className="min-w-0 flex-1">
        <h3 className="text-sm font-semibold">{title}</h3>
        <p className="mt-0.5 max-w-[72ch] text-xs leading-normal text-muted-foreground">
          {description}
        </p>
      </div>
      {action && <div className="shrink-0">{action}</div>}
    </div>
  );
}

function LaneRow({
  lane,
  busy,
  onSave,
}: {
  lane: WorkLane;
  busy: boolean;
  onSave: (concurrency: number | null) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const latestDraft = useRef(draft);
  const updateDraft = (value: string | null) => {
    latestDraft.current = value;
    setDraft(value);
  };
  const value = draft ?? String(lane.concurrency);
  const parsed = Number(value);
  async function save(concurrency: number | null) {
    const submitted = latestDraft.current;
    if (await onSave(concurrency)) {
      if (latestDraft.current === submitted) updateDraft(null);
    }
  }
  const label = uiText(LANE_LABELS[lane.name]);
  const valid = Number.isInteger(parsed) && parsed >= 1 && parsed <= 64;
  return (
    <li className="flex flex-col gap-3 px-4 py-3 @min-[36rem]:flex-row @min-[36rem]:items-center sm:px-5">
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm">{label}</span>
          {lane.overridden && <Badge variant="secondary">{uiText("Overridden")}</Badge>}
          {lane.partitioned && <Badge variant="outline">{uiText("Per partition")}</Badge>}
        </div>
        <p className="text-xs text-muted-foreground">
          {uiText("{running} running · {queued} queued · default {default}", {
            running: lane.running,
            queued: lane.queued,
            default: lane.default_concurrency,
          })}
        </p>
      </div>
      <div className="flex items-center gap-2">
        <Input
          type="number"
          min={1}
          max={64}
          className="w-20"
          value={value}
          aria-label={uiText("Concurrency for {lane}", { lane: label })}
          onChange={(event) => updateDraft(event.target.value)}
        />
        <Button
          size="sm"
          variant="outline"
          disabled={!valid || parsed === lane.concurrency || busy}
          onClick={() => void save(parsed)}
        >
          {uiText("Save")}
        </Button>
        {lane.overridden && (
          <Button size="sm" variant="ghost" disabled={busy} onClick={() => void save(null)}>
            {uiText("Reset")}
          </Button>
        )}
      </div>
    </li>
  );
}

export function BackgroundWorkPanel({
  api = workApi,
  meshApi = meshWorkersApi,
}: {
  api?: BackgroundWorkApi;
  meshApi?: typeof meshWorkersApi;
}) {
  const session = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const work = useBackgroundWork(api);
  return (
    <BackgroundWorkView
      key={`${session}:${work.allowed}`}
      api={api}
      meshApi={meshApi}
      work={work}
    />
  );
}

function BackgroundWorkView({
  api,
  meshApi,
  work,
}: {
  api: BackgroundWorkApi;
  meshApi: typeof meshWorkersApi;
  work: ReturnType<typeof useBackgroundWork>;
}) {
  useUiLocale();
  const { overview, jobsState, error: readError, loading, refresh } = work;
  const error = readError ? userMessage(readError) : null;
  const mutation = useWorkMutation(api);
  const [showAllFailures, setShowAllFailures] = useState(false);
  const [busy, setBusy] = useState<Set<string>>(new Set());
  const [pending, setPending] = useState<Pending | null>(null);
  const [activeView, setActiveView] = useState<"types" | "workers">("types");
  const viewRequests = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    viewRequests.current = controller;
    return () => controller.abort(new DOMException("work_view_disposed", "AbortError"));
  }, []);

  const derivativeKinds = useMemo(
    () => [...new Set((overview?.definitions ?? []).flatMap((d) => d.derivative_kinds))].sort(),
    [overview],
  );
  const running = overview?.definitions.reduce((total, d) => total + d.running, 0);
  const waiting = overview?.definitions.reduce((total, d) => total + d.queued, 0);
  const staleWorkers = overview?.executors.filter((executor) => executor.stale).length;

  async function act(
    key: string,
    change: WorkChange,
    onSaved: (outcome: WorkOutcome) => void,
  ): Promise<boolean> {
    const controller = viewRequests.current;
    if (!controller || controller.signal.aborted) return false;
    const session = getSessionVersion();
    setBusy((current) => new Set(current).add(key));
    try {
      await withSessionRequest(async (request) => {
        const outcome = await mutation.mutateAsync({ ...change, signal: request.signal });
        request.assertCurrent();
        onSaved(outcome);
      }, controller.signal);
      return true;
    } catch (cause) {
      if (!controller.signal.aborted && session === getSessionVersion()) toast.error(cause);
      return false;
    } finally {
      if (!controller.signal.aborted && session === getSessionVersion())
        setBusy((current) => {
          const next = new Set(current);
          next.delete(key);
          return next;
        });
    }
  }

  function setAllPolicies(value: boolean) {
    if (!overview) return;
    for (const definition of overview.definitions) {
      if (definition.name in POLICY_SETTINGS && definition.enabled !== value) {
        savePolicy(definition, value);
      }
    }
  }

  function savePolicy(definition: WorkDefinition, value: boolean | null) {
    if (!(definition.name in POLICY_SETTINGS)) return;
    // SAFETY: the membership guard restricts the key to derivative policy fields.
    const setting = POLICY_SETTINGS[definition.name as keyof typeof POLICY_SETTINGS];
    void act(`policy:${definition.name}`, { kind: "policy", body: { [setting]: value } }, () => {});
  }

  function saveLane(lane: WorkLane, concurrency: number | null) {
    return act(`lane:${lane.name}`, { kind: "lane", lane: lane.name, concurrency }, () => {
      toast.success(uiText("Lane {lane} updated", { lane: uiText(LANE_LABELS[lane.name]) }));
    });
  }

  function confirmPending() {
    const action = pending;
    if (!action) return;
    const change: WorkChange =
      action.kind === "cancel"
        ? { kind: "cancel-queued", definition: action.definition.name }
        : action.kind === "cancel-job"
          ? { kind: "cancel-job", jobId: action.job.job_id }
          : { kind: "regenerate", derivative: action.derivative, mode: "all" };
    void act("confirm", change, (outcome) => {
      if (outcome.kind === "cancel-queued")
        toast.success(uiText("{count} queued Jobs cancelled", { count: outcome.cancelled }));
      else if (action.kind === "cancel-job") toast.success(uiText("Job cancelled"));
      else if (action.kind === "regenerate")
        toast.success(uiText("Re-deriving every {kind}", { kind: action.derivative }));
      setPending(null);
    });
  }

  function deriveMissing(kind: DerivativeKind) {
    void act(`missing:${kind}`, { kind: "regenerate", derivative: kind, mode: "missing" }, () =>
      toast.success(uiText("Deriving missing {kind}", { kind })),
    );
  }

  function retry(job: JobStatus) {
    void act(`retry:${job.job_id}`, { kind: "retry", jobId: job.job_id }, () =>
      toast.success(uiText("Job queued again")),
    );
  }

  return (
    <div className="settings-grouped">
      {error && (
        <div className="flex items-center justify-between gap-3 border-b px-4 py-3 text-sm sm:px-5">
          <div role="alert" className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 text-warning" aria-hidden />
            {error}
          </div>
          {!overview && (
            <Button size="sm" variant="outline" onClick={() => void refresh()}>
              <RefreshCw className="h-4 w-4" aria-hidden />
              {uiText("Refresh")}
            </Button>
          )}
        </div>
      )}

      {!overview && jobsState.status === "ready" && jobsState.jobs.length > 0 && (
        <ActiveWorkJobs
          jobsState={jobsState}
          onCancel={(job) => setPending({ kind: "cancel-job", job })}
        />
      )}
      {!overview && loading && !error ? (
        <div className="space-y-3 p-4 sm:p-5" aria-busy="true">
          <Skeleton className="h-6 w-1/3" />
          <Skeleton className="h-12 w-full" />
          <Skeleton className="h-12 w-full" />
        </div>
      ) : overview ? (
        <>
          <div className="grid grid-cols-1 gap-3 rounded-lg border border-border bg-card px-4 py-4 sm:grid-cols-3 sm:px-5">
            {[
              { label: uiText("Running now"), value: running, icon: Activity },
              { label: uiText("Waiting to start"), value: waiting, icon: Layers },
              {
                label: uiText("Failed previews and metadata"),
                value: overview.failed_derivatives,
                icon: AlertTriangle,
              },
            ].map(({ label, value, icon: Icon }) => (
              <div
                key={label}
                className="py-2 sm:border-l sm:border-border sm:px-4 sm:first:border-0 sm:first:pl-0"
              >
                <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <span>{label}</span>
                  <Icon className="h-4 w-4" aria-hidden />
                </div>
                <p className="mt-2 text-2xl font-semibold tabular-nums">{value}</p>
              </div>
            ))}
          </div>
          <SettingsCard
            action={
              <>
                <Button size="sm" variant="outline" onClick={() => setAllPolicies(true)}>
                  {uiText("Enable all")}
                </Button>
                <Button size="sm" variant="outline" onClick={() => setAllPolicies(false)}>
                  {uiText("Disable all")}
                </Button>
                <Button size="sm" variant="ghost" onClick={() => void refresh()}>
                  <RefreshCw className="h-4 w-4" aria-hidden />
                  {uiText("Refresh")}
                </Button>
              </>
            }
            title={uiText("Preview and metadata processing")}
            description={uiText(
              "Disabling keeps existing previews and lets current processing finish. Re-enabling may start a backfill.",
            )}
          >
            <ul>
              {overview.definitions
                .filter((definition) => definition.name in POLICY_SETTINGS)
                .map((definition) => (
                  <li key={definition.name} className="settings-list-row">
                    <div className="min-w-0">
                      <span className="settings-list-title">{policyPurpose(definition.name)}</span>
                      <span className="settings-list-meta block">
                        {uiText("Deployment default: {value}", {
                          value: definition.default_enabled
                            ? uiText("Enabled")
                            : uiText("Disabled"),
                        })}
                      </span>
                    </div>
                    <div>
                      {definition.overridden && (
                        <Badge variant="secondary">{uiText("Overrides default")}</Badge>
                      )}
                      {definition.overridden && (
                        <Button
                          size="sm"
                          variant="ghost"
                          disabled={busy.has(`policy:${definition.name}`)}
                          onClick={() => savePolicy(definition, null)}
                        >
                          {uiText("Use deployment default")}
                        </Button>
                      )}
                      <SettingsSwitch
                        checked={definition.enabled}
                        disabled={busy.has(`policy:${definition.name}`)}
                        onChange={(next) => savePolicy(definition, next)}
                        label={policyPurpose(definition.name)}
                      />
                    </div>
                  </li>
                ))}
            </ul>
          </SettingsCard>
          <SettingsCard
            title={uiText("Checking a model's preview?")}
            description={uiText("This page shows totals for the whole vault.")}
            action={
              <Link
                href="/?type=all"
                className={buttonVariants({ variant: "outline", size: "sm" })}
              >
                {uiText("Browse models")}
              </Link>
            }
          >
            <div className="max-w-[80ch] space-y-2 py-3 text-sm">
              <p>
                {uiText(
                  "Open the model and look in Files. Preparing or failed previews appear beside the file, with a retry option when available.",
                )}
              </p>
              <p className="text-xs text-muted-foreground">
                {uiText("Uploads and imports also appear in the Tasks menu.")}
              </p>
            </div>
          </SettingsCard>

          <ActiveWorkJobs
            jobsState={jobsState}
            onCancel={(job) => setPending({ kind: "cancel-job", job })}
          />

          {staleWorkers ? (
            <div
              role="alert"
              className="flex flex-wrap items-center gap-2 border-b px-4 py-3 text-sm sm:px-5"
            >
              <AlertTriangle className="h-4 w-4 text-warning" aria-hidden />
              <span>{uiText("Workers not responding: {count}.", { count: staleWorkers })}</span>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => {
                  setActiveView("workers");
                }}
              >
                {uiText("View workers")}
              </Button>
            </div>
          ) : null}

          <SettingsCard
            title={uiText("Recent failures")}
            description={uiText(
              "The latest failed work of any kind, backups included. Preview or metadata failures across the library: {count}.",
              { count: overview.failed_derivatives },
            )}
          >
            {overview.failed_jobs.length === 0 ? (
              <p className="border-b px-4 py-4 text-sm text-muted-foreground sm:px-5">
                {uiText("No recent failures.")}
              </p>
            ) : (
              <div className="border-b">
                <ul className="divide-y divide-border">
                  {(showAllFailures
                    ? overview.failed_jobs
                    : overview.failed_jobs.slice(0, COLLAPSED_FAILURE_COUNT)
                  ).map((job) => {
                    const title = jobTitle(job);
                    const retryName = job.artifact
                      ? `${job.artifact.model_name} · ${job.artifact.filename}`
                      : (job.current_item ?? title);
                    const failedAt = job.finished_at ?? job.updated_at;
                    return (
                      <li
                        key={job.job_id}
                        className="flex flex-col gap-2 px-4 py-3 @min-[36rem]:flex-row @min-[36rem]:items-start sm:px-5"
                      >
                        <div className="min-w-0 flex-1">
                          {job.artifact ? (
                            <>
                              <Link
                                href={`/models/${job.artifact.model_id}?tab=files`}
                                className="break-words text-sm font-medium hover:underline"
                              >
                                {job.artifact.model_name}
                              </Link>
                              <p className="break-words text-xs text-muted-foreground">
                                {job.artifact.filename}
                              </p>
                            </>
                          ) : (
                            <p className="break-words text-sm font-medium">
                              {job.current_item ?? title}
                            </p>
                          )}
                          <p className="mt-1 text-xs text-muted-foreground">
                            {getErrorMessage(job.error ?? "unknown")}
                          </p>
                          <time dateTime={failedAt} className="text-xs text-muted-foreground">
                            {uiText("Failed {when}", { when: formatDateTime(failedAt) })}
                          </time>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {uiText("Work type")}: <span>{uiText(JOB_LABELS[job.kind])}</span>
                          </p>
                        </div>
                        {job.retryable && (
                          <Button
                            size="sm"
                            variant="outline"
                            aria-label={uiText("Retry {name}", { name: retryName })}
                            loading={busy.has(`retry:${job.job_id}`)}
                            onClick={() => retry(job)}
                          >
                            <RefreshCw className="h-4 w-4" aria-hidden />
                            {uiText("Retry")}
                          </Button>
                        )}
                      </li>
                    );
                  })}
                </ul>
                {overview.failed_jobs.length > COLLAPSED_FAILURE_COUNT && (
                  <div className="px-4 py-2 sm:px-5">
                    <Button
                      size="sm"
                      variant="outline"
                      aria-expanded={showAllFailures}
                      onClick={() => setShowAllFailures((shown) => !shown)}
                    >
                      {uiText(showAllFailures ? "Show fewer failures" : "Show more failures")}
                    </Button>
                  </div>
                )}
              </div>
            )}
          </SettingsCard>

          <section className="overflow-hidden rounded-lg border border-border bg-card">
            <div className="px-4 py-4 sm:px-5">
              <h3 className="text-sm font-semibold">{uiText("Advanced controls")}</h3>
              <p className="text-xs text-muted-foreground">
                {uiText("Review every queue, rebuild previews, or adjust worker limits.")}
              </p>
            </div>
            <div className="border-y bg-muted/30 p-3">
              <TabBar
                variant="framed"
                tabs={[
                  { key: "types", label: uiText("All work types") },
                  { key: "workers", label: uiText("Worker settings") },
                ]}
                active={activeView}
                onChange={setActiveView}
              />
            </div>

            {activeView === "workers" ? (
              <>
                <SectionHeader
                  icon={Cpu}
                  title={uiText("Mesh processing")}
                  description={uiText(
                    "More models at once finish imports sooner and use more memory. Memory admission still holds back what does not fit.",
                  )}
                />
                <MeshWorkersSection api={meshApi} />

                <SectionHeader
                  icon={Layers}
                  title={uiText("How many jobs run at once")}
                  description={uiText(
                    "Advanced limits for each work lane. Changes apply to every worker immediately.",
                  )}
                />
                <ul className="divide-y divide-border border-b">
                  {overview.lanes.map((lane) => (
                    <LaneRow
                      key={lane.name}
                      lane={lane}
                      busy={busy.has(`lane:${lane.name}`)}
                      onSave={(concurrency) => saveLane(lane, concurrency)}
                    />
                  ))}
                </ul>

                <SectionHeader
                  icon={Server}
                  title={uiText("Worker processes")}
                  description={uiText("The processes currently handling background work.")}
                />
                <ul className="divide-y divide-border">
                  {overview.executors.map((executor) => (
                    <li
                      key={executor.executor_id}
                      className="flex flex-wrap items-center gap-2 px-4 py-3 sm:px-5"
                    >
                      <span className="text-sm font-medium">{executor.hostname}</span>
                      <Badge variant="outline">{executor.role}</Badge>
                      <span className="text-2xs text-muted-foreground">
                        {uiText("v{value1}", { value1: executor.app_version })}
                      </span>
                      {executor.stale ? (
                        <Badge variant="warning">{uiText("Not responding")}</Badge>
                      ) : (
                        <Badge variant="success">{uiText("Healthy")}</Badge>
                      )}
                    </li>
                  ))}
                </ul>
              </>
            ) : (
              <>
                <SectionHeader
                  icon={Activity}
                  title={uiText("Queues by type")}
                  description={uiText("Every kind of work, including ones with nothing waiting.")}
                />
                <ul className="divide-y divide-border border-b">
                  {overview.definitions.map((definition) => (
                    <li
                      key={definition.name}
                      className="flex flex-col gap-2 px-4 py-3 @min-[36rem]:flex-row @min-[36rem]:items-center sm:px-5"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-medium">
                            {knownUiText(definition.label)}
                          </span>
                          <span className="text-2xs text-muted-foreground">
                            {uiText(LANE_LABELS[definition.lane])}
                          </span>
                          {definition.failed > 0 && (
                            <Badge variant="warning">
                              {uiText("{count} failed", { count: definition.failed })}
                            </Badge>
                          )}
                        </div>
                        <p className="text-xs text-muted-foreground">
                          {uiText("{running} running · {queued} queued · {completed} completed", {
                            running: definition.running,
                            queued: definition.queued,
                            completed: definition.completed,
                          })}
                          {definition.next_due_at
                            ? ` · ${uiText("next {when}", { when: formatDateTime(definition.next_due_at) })}`
                            : ""}
                        </p>
                      </div>
                      {definition.queued > 0 && (
                        <Button
                          size="sm"
                          variant="outline"
                          onClick={() => setPending({ kind: "cancel", definition })}
                        >
                          {uiText("Cancel queued")}
                        </Button>
                      )}
                    </li>
                  ))}
                </ul>

                {derivativeKinds.length > 0 && (
                  <>
                    <SectionHeader
                      icon={Cpu}
                      title={uiText("Rebuild previews and details")}
                      description={uiText(
                        "Previews and metadata derived from each Artifact. Current outputs stay visible until their replacements are ready.",
                      )}
                    />
                    <ul className="divide-y divide-border border-b">
                      {derivativeKinds.map((kind) => (
                        <li
                          key={kind}
                          className="flex flex-col gap-2 px-4 py-3 @min-[36rem]:flex-row @min-[36rem]:items-center sm:px-5"
                        >
                          <span className="min-w-0 flex-1">
                            <span className="block text-sm font-medium">
                              {derivativeLabel(kind)}
                            </span>
                            <span className="text-2xs text-muted-foreground">{kind}</span>
                          </span>
                          <div className="flex flex-wrap gap-2">
                            <Button
                              size="sm"
                              variant="outline"
                              loading={busy.has(`missing:${kind}`)}
                              onClick={() => deriveMissing(kind)}
                            >
                              {uiText("Derive missing")}
                            </Button>
                            <Button
                              size="sm"
                              variant="outline"
                              onClick={() => setPending({ kind: "regenerate", derivative: kind })}
                            >
                              {uiText("Regenerate all")}
                            </Button>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </>
                )}
              </>
            )}
          </section>
        </>
      ) : null}

      <ConfirmModal
        open={pending !== null}
        variant={pending?.kind === "regenerate" ? "default" : "destructive"}
        onClose={() => setPending(null)}
        onConfirm={confirmPending}
        busy={busy.has("confirm")}
        title={
          pending?.kind === "cancel"
            ? uiText("Cancel queued {label} Jobs?", {
                label: knownUiText(pending.definition.label),
              })
            : pending?.kind === "cancel-job"
              ? uiText("Cancel {label}?", { label: jobTitle(pending.job) })
              : uiText("Regenerate every {kind}?", {
                  kind: pending?.kind === "regenerate" ? pending.derivative : "",
                })
        }
        description={
          pending?.kind === "cancel"
            ? uiText("Jobs that have not started are withdrawn. Running Jobs finish normally.")
            : pending?.kind === "cancel-job"
              ? uiText("This stops the selected job and releases its pending work.")
              : uiText(
                  "Every Artifact is derived again in the background. Current outputs stay visible until their replacements are ready.",
                )
        }
        confirmLabel={
          pending?.kind === "cancel"
            ? uiText("Cancel queued")
            : pending?.kind === "cancel-job"
              ? uiText("Cancel job")
              : uiText("Regenerate")
        }
      />
    </div>
  );
}

function ActiveWorkJobs({
  jobsState,
  onCancel,
}: {
  jobsState: WorkJobsPresentation;
  onCancel: (job: JobStatus) => void;
}) {
  return (
    <SettingsCard
      title={uiText("In progress")}
      description={uiText("Work that is running or waiting to start.")}
    >
      {jobsState.status !== "ready" && (
        <p
          className="py-3.5 text-sm text-muted-foreground"
          aria-busy={jobsState.status === "loading"}
        >
          {jobsState.status === "loading"
            ? uiText("Loading…")
            : uiText("Could not load this list.")}
        </p>
      )}
      {jobsState.status === "ready" && jobsState.jobs.length > 0 && (
        <ul>
          {jobsState.jobs.map((job) => (
            <li key={job.job_id} className="settings-list-row">
              <div className="min-w-0 flex-1">
                <p className="settings-list-title">{jobTitle(job)}</p>
                <p className="settings-list-meta">
                  {job.kind === "backups.create" || job.kind === "backups.automatic" ? (
                    <>
                      {job.stage ? uiText(job.stage) : uiText("Waiting for a worker")}
                      {job.stage === "publishing" && job.current_item
                        ? ` · ${job.current_item}`
                        : ""}
                      {job.total !== null && job.stage === "archiving"
                        ? ` · ${job.processed} / ${job.total}`
                        : ""}
                    </>
                  ) : (
                    <>
                      {job.current_item
                        ? job.kind === "sources.scan" && job.stage === "discovering"
                          ? listingLocation(job.current_item)
                          : job.current_item
                        : job.stage
                          ? uiText(job.stage)
                          : uiText("Waiting for a worker")}
                      {job.total !== null ? ` · ${job.processed} / ${job.total}` : ""}
                    </>
                  )}
                  {job.progress !== null ? ` · ${Math.round(job.progress)}%` : ""}
                </p>
                <p className="settings-list-meta">
                  {job.started_at
                    ? uiText("Started {when}", { when: formatDateTime(job.started_at) })
                    : uiText("Queued {when}", { when: formatDateTime(job.created_at) })}
                </p>
                {job.progress !== null && (
                  <div
                    role="progressbar"
                    aria-label={jobTitle(job)}
                    aria-valuenow={job.progress}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    className="mt-2 h-0.5 max-w-md overflow-hidden bg-muted"
                  >
                    <div className="h-full bg-primary" style={{ width: `${job.progress}%` }} />
                  </div>
                )}
              </div>
              <div>
                <span className="settings-status">
                  {job.state === "running" ? uiText("Running now") : uiText("Waiting to start")}
                </span>
                {job.model_id !== null && (
                  <Link
                    href={`/models/${job.model_id}`}
                    className={buttonVariants({ variant: "outline", size: "sm" })}
                  >
                    {uiText("Open model")}
                  </Link>
                )}
                <Button size="sm" variant="outline" onClick={() => onCancel(job)}>
                  {uiText("Cancel job")}
                </Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {jobsState.status === "ready" && jobsState.jobs.length === 0 && (
        <SettingsEmptyRow>{uiText("Nothing is running or waiting right now.")}</SettingsEmptyRow>
      )}
    </SettingsCard>
  );
}
