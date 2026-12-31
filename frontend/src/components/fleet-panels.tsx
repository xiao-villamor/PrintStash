import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  changesStart,
  newStartDraft,
  upcomingStart,
  useStartSchedule,
  waitsForStart,
} from "@/features/printers/start-schedule";
import { ReleaseBedActions, reviewChanged } from "@/features/printers/outcomes";
import { FLEET_LIVE_REFRESH_MS, refreshFleet } from "@/features/printers/queries";
import { knownUiText } from "@/lib/locale";
import { uiText } from "@/lib/locale";
import { formatMinutes } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import {
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { onAuthChange } from "@/lib/auth-store";
import {
  compatibilityConfirmationRequired,
  mismatchReviewCopy,
  mismatchReviewFacts,
  reviewedMismatches,
  type ReviewedMismatch,
} from "@/features/printers/compatibility-confirmation";
import { Network, Table2, RefreshCw, PackageSearch } from "lucide-react";

import {
  checkFleetCompatibility,
  deleteFleetJob,
  decideFleetOperatorGate,
  retryFleetJob,
  resolveFleetJob,
  resolveDispatchOutcome,
  updateFleetJob,
  reviewPrintJob,
} from "@/lib/api";
import { getFailedDestination, getFocusedFleetJob } from "@/lib/api/fleet";
import {
  groupOptionName,
  groupOptionValue,
  printerGroup,
  WHOLE_FLEET,
  type FleetScope,
} from "@/components/fleet-scope";
import { useAuth } from "@/lib/auth-context";
import { queryKeys } from "@/lib/query-client";
import { isDispatchDestination } from "@/lib/printer-providers";
import { ErrorState } from "@/components/ui/error-state";
import { useFleetQueue, useFleetSummary, useSpoolmanStatus } from "@/lib/queries";
import { useSpoolmanAdministrator } from "@/lib/queries/settings-spoolman";
import { parseApiError, userMessage, type ApiError } from "@/lib/errors";
import { getSessionVersion } from "@/lib/session-transport";
import { toast } from "@/lib/toast";
import type { FleetSummary, PrinterRead, PrintJobRead, QueueJobUpdate } from "@/types";
import { Button } from "@/components/ui/button";
import { ConfirmModal } from "@/components/ui/confirm-modal";
import { inputClasses } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import { Skeleton } from "@/components/ui/skeleton";
import { Localized } from "@/components/ui/localized";
import { jobTitle, reportedTitle } from "@/lib/queue-job-name";
import {
  readQueueOverview,
  rememberQueueOverview,
  type QueueOverview,
} from "@/lib/queue-map-preference";
import { RoutingMap } from "./fleet-routing-canvas";
import { FleetReservationReview } from "./fleet-reservation-review";
import { changesDestination, editDraft, type QueueEditDraft } from "./fleet-queue-draft";
import { QueueEditForm } from "./fleet-queue-edit";
import { QueueSection, StartNowButton, WaitingJobs } from "./fleet-queue-rows";
import { DURATION, useMountTransition } from "@printstash/ui";
import { useMediaQuery } from "@/lib/use-media-query";
import { gcodePlatesOptions } from "@/lib/queries/file-plates";
import { RESTORED_FROM_BACKUP } from "@/lib/queue-holds";
import { lanePosition, placeInLine, visibleQueue } from "@/lib/queue-lanes";
import { blockedReasonText, routingHold } from "@/features/printers/routing-hold";
import { FailedDestinationNote } from "./failed-destination";
import { useElsewhereReview } from "./use-elsewhere-review";
import { useFailedDestination } from "./use-failed-destination";
import { useProjectFeeds } from "./project-feed-picker";
import "./fleet-panels.css";
import "./fleet-queue-workspace.css";

const ACTIVE = new Set(["uploading", "started", "printing", "paused"]);

/**
 * The fleet mutations `FleetQueuePanel` reaches for outside itself. Application
 * code renders the panel without a `deps` prop and gets
 * `REAL_FLEET_QUEUE_DEPS`; a test overrides the entries it wants to observe.
 *
 * The panel's reads are deliberately *not* in here: it calls `useFleetQueue`
 * and `useFleetSummary` directly, so both are statically known Hooks. A test
 * drives them by seeding the `QueryClient` cache it renders the panel under.
 */
export interface FleetQueueDeps {
  deleteJob: typeof deleteFleetJob;
  updateJob: typeof updateFleetJob;
  retryJob: typeof retryFleetJob;
  resolveJob: typeof resolveFleetJob;
  decideOperatorGate: typeof decideFleetOperatorGate;
  reviewJob: typeof reviewPrintJob;
  getFailedDestination: typeof getFailedDestination;
}

const REAL_FLEET_QUEUE_DEPS: FleetQueueDeps = {
  deleteJob: deleteFleetJob,
  updateJob: updateFleetJob,
  retryJob: retryFleetJob,
  resolveJob: resolveFleetJob,
  decideOperatorGate: decideFleetOperatorGate,
  reviewJob: reviewPrintJob,
  getFailedDestination,
};

export type FleetQueueView = "queued" | "active" | "recent";

function FarmDispatchBoard({
  rows,
  queued,
  jobs,
  selected,
  onSelect,
}: {
  rows: FleetSummary["printers"];
  queued: PrintJobRead[];
  jobs: ReadonlyMap<number, PrintJobRead>;
  selected: string;
  onSelect: (id: string, view?: FleetQueueView) => void;
}) {
  if (!rows.length) return null;
  const printing = rows.filter((row) => row.status === "printing").length;
  const laneCounts = new Map<number, number>();
  for (const job of queued) {
    if (job.printer_id != null)
      laneCounts.set(job.printer_id, (laneCounts.get(job.printer_id) ?? 0) + 1);
  }
  return (
    <div className="farm-dispatch-board">
      <table aria-label={uiText("Farm dispatch")}>
        <caption>
          <div className="farm-board-title">
            <span>{uiText("Farm dispatch")}</span>
            <div className="farm-capacity">
              <span>
                {uiText("{running} of {total} printing", { running: printing, total: rows.length })}
              </span>
              <div className="farm-capacity-track" aria-hidden="true">
                {rows.map((row) => (
                  <span key={row.printer_id} data-state={row.status} />
                ))}
              </div>
            </div>
          </div>
        </caption>
        <thead>
          <tr>
            <th scope="col">{uiText("Printer")}</th>
            <th scope="col">{uiText("Current job")}</th>
            <th scope="col">{uiText("Next job")}</th>
            <th scope="col">{uiText("Routing")}</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const id = String(row.printer_id);
            const hold = routingHold(row);
            const next = row.next_job_id != null ? jobs.get(row.next_job_id) : null;
            const depth = laneCounts.get(row.printer_id) ?? 0;
            const running = row.status === "printing" || row.status === "paused";
            const review = !running && row.current_job_id != null;
            const percent =
              running && row.current_job_name && row.progress != null
                ? Math.round(row.progress * 100)
                : null;
            return (
              <tr key={id} data-selected={selected === id}>
                <th scope="row">
                  <Button
                    variant="ghost"
                    size="sm"
                    aria-pressed={selected === id}
                    onClick={() => onSelect(selected === id ? "all" : id)}
                  >
                    {row.name}
                  </Button>
                  <small>{row.group}</small>
                </th>
                <td data-label={uiText("Current job")}>
                  <span
                    className={row.current_job_name ? "farm-job-name" : "text-muted-foreground"}
                  >
                    {row.current_job_name ? (
                      <span title={row.current_job_name}>
                        {reportedTitle(jobs, row.current_job_id, row.current_job_name)}
                      </span>
                    ) : (
                      uiText("No active print")
                    )}
                  </span>
                  {review && (
                    <Button variant="link" size="xs" onClick={() => onSelect(id, "active")}>
                      {uiText("Review active job")}
                    </Button>
                  )}
                  {running && (percent != null || row.remaining_minutes != null) && (
                    <div className="farm-job-progress">
                      {percent != null && (
                        <>
                          <progress aria-label={uiText("Progress")} value={percent} max={100} />
                          <span>{percent}%</span>
                        </>
                      )}
                      {row.remaining_minutes != null && (
                        <small>
                          {uiText("workshop.timeLeft", {
                            value1: formatMinutes(row.remaining_minutes),
                          })}
                        </small>
                      )}
                    </div>
                  )}
                </td>
                <td data-label={uiText("Next job")}>
                  <span className={row.next_job_name ? "farm-job-name" : "text-muted-foreground"}>
                    {row.next_job_name ? (
                      <span title={row.next_job_name}>
                        {reportedTitle(jobs, row.next_job_id, row.next_job_name)}
                      </span>
                    ) : (
                      uiText("No queued job")
                    )}
                  </span>
                  {row.next_job_name && (
                    <small>
                      {[
                        row.next_priority &&
                          row.next_priority !== "normal" &&
                          knownUiText(row.next_priority),
                        upcomingStart(row.next_start_at),
                        depth > 1 && uiText("{value1} queued", { value1: depth }),
                        next?.blocked_reason && blockedReasonText(next.blocked_reason, row.status),
                      ]
                        .filter(Boolean)
                        .join(" · ")}
                    </small>
                  )}
                </td>
                <td data-label={uiText("Routing")}>
                  <strong className="farm-routing-state" data-state={hold ? "held" : row.status}>
                    {hold ?? knownUiText(row.status)}
                  </strong>
                  {hold && <small>{knownUiText(row.status)}</small>}
                  {row.pending_operator_release && (
                    <Button variant="link" size="xs" onClick={() => onSelect(id, "recent")}>
                      {uiText("printers.releaseBed")}
                    </Button>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function queueSnapshot(jobs: PrintJobRead[]) {
  return { jobs, queued: jobs.filter((job) => job.state === "queued") };
}

const NO_START = newStartDraft();
const NO_QUEUED_JOBS: PrintJobRead[] = [];

export function FleetQueuePanel({
  printers,
  initialView = "queued",
  focusJobId,
  focusCatalogReady = false,
  onAdd,
  scope,
  onScopeChange,
  deps,
}: {
  printers: PrinterRead[];
  /** What the address narrows the queue to. Without it the panel keeps its own filters. */
  scope?: FleetScope;
  onScopeChange?: (scope: FleetScope) => void;
  initialView?: FleetQueueView;
  focusJobId?: number;
  focusCatalogReady?: boolean;
  onAdd?: () => void;
  deps?: Partial<FleetQueueDeps>;
}) {
  useUiLocale();
  const commands = { ...REAL_FLEET_QUEUE_DEPS, ...deps };
  const { deleteJob, updateJob, retryJob, resolveJob, decideOperatorGate, reviewJob } = commands;
  // Fitting the full map on a phone makes the stations too small to read or tap.
  // An explicit choice stays in effect through rotation.
  const phone = useMediaQuery("(max-width: 767px)");
  const [chosenOverview, setChosenOverview] = useState(readQueueOverview);
  const mapView = (chosenOverview ?? (phone ? "table" : "map")) === "map";
  function showOverview(view: QueueOverview) {
    setChosenOverview(view);
    rememberQueueOverview(view);
  }
  const [queueView, setQueueView] = useState<FleetQueueView>(initialView);
  const [ownScope, setOwnScope] = useState(WHOLE_FLEET);
  const { printer: printerFilter, group: groupFilter } = scope ?? ownScope;
  const setScope = onScopeChange ?? setOwnScope;
  const [historyLimit, setHistoryLimit] = useState(20);
  const commandClient = useQueryClient();
  const focusMode = focusJobId !== undefined;
  const { user, verified } = useAuth();
  const spoolmanSession = useSpoolmanAdministrator();
  const canCheckStock = verified === true && spoolmanSession !== null;
  // Configuration admission is independent of the live Fleet and stock review queries.
  const spoolman = useSpoolmanStatus({ enabled: canCheckStock });
  const canReviewStock =
    canCheckStock && spoolman.isSuccess && spoolman.data?.enabled && !!spoolman.data.base_url;
  const [stockReview, setStockReview] = useState<{
    session: number;
    instance: number;
    jobId?: number;
    open: boolean;
  } | null>(null);
  const reviewTrigger = useRef<HTMLElement | null>(null);
  const reviewFallback = useRef<HTMLButtonElement>(null);
  const focusedQueue = useRef<HTMLDivElement>(null);
  const queueHeading = useRef<HTMLHeadingElement>(null);
  const stockReviewOpen = !!(
    canReviewStock &&
    stockReview?.open &&
    stockReview.session === spoolmanSession
  );
  const stockDialog = useMountTransition(stockReviewOpen, DURATION.fast);
  if (stockReview?.open && !stockReviewOpen) setStockReview(null);

  const openStockReview = useCallback(
    (trigger: HTMLElement, jobId?: number) => {
      if (!canReviewStock || spoolmanSession === null) return;
      reviewTrigger.current = trigger;
      setStockReview((previous) => ({
        session: spoolmanSession,
        instance: (previous?.instance ?? 0) + 1,
        jobId,
        open: true,
      }));
    },
    [canReviewStock, spoolmanSession],
  );

  function closeStockReview() {
    setStockReview((current) => current && { ...current, open: false });
    queueMicrotask(() => {
      if (!reviewTrigger.current?.isConnected) {
        (reviewFallback.current ?? focusedQueue.current)?.focus({ preventScroll: true });
      }
    });
  }

  const stockReviewAction = useCallback(
    (job: PrintJobRead) => {
      if (!canReviewStock || !job.stock_held) return null;
      const label = uiText("fleet.reservations.reviewFor", {
        name: jobTitle(job),
      });
      return (
        <Button
          size="icon-sm"
          variant="ghost"
          aria-label={label}
          title={label}
          onClick={(event) => openStockReview(event.currentTarget, job.id)}
        >
          <PackageSearch className="h-4 w-4" aria-hidden />
        </Button>
      );
    },
    [canReviewStock, openStockReview],
  );
  const normalQueue = useFleetQueue({
    select: queueSnapshot,
    refetchInterval: FLEET_LIVE_REFRESH_MS,
    historyLimit,
    enabled: !focusMode,
  });
  const focused = useQuery({
    queryKey: [...queryKeys.fleetQueue, "focus", user?.id, focusJobId],
    queryFn: ({ signal }) => {
      if (focusJobId === undefined) throw new Error("A focused job ID is required.");
      return getFocusedFleetJob(focusJobId, { signal });
    },
    enabled: focusMode && user !== null && verified === true,
    staleTime: 0,
    gcTime: 0,
    refetchInterval: FLEET_LIVE_REFRESH_MS,
  });
  const queueQuery = focusMode ? focused : normalQueue;
  const summaryQuery = useFleetSummary({
    enabled: !focusMode,
    refetchInterval: FLEET_LIVE_REFRESH_MS,
  });
  const [deleteTarget, setDeleteTarget] = useState<PrintJobRead | null>(null);
  const [editTarget, setEditTarget] = useState<PrintJobRead | null>(null);
  const [editSession, setEditSession] = useState<number | null>(null);
  const sessionVersion = useSyncExternalStore(onAuthChange, getSessionVersion, getSessionVersion);
  const [editReview, setEditReview] = useState<{
    draft: symbol;
    payload: QueueJobUpdate;
    mismatch: ReviewedMismatch;
  } | null>(null);
  const savingEdit = useRef(false);
  const [resolveTarget, setResolveTarget] = useState<PrintJobRead | null>(null);
  const [draft, setDraft] = useState<QueueEditDraft | null>(null);
  const [busy, setBusy] = useState<number | null>(null);
  const jobs = focusMode
    ? (focused.isError || !focused.isFetchedAfterMount ? [] : (focused.data ?? [])).filter(
        ({ id }) => id === focusJobId,
      )
    : (normalQueue.data?.jobs ?? []);
  const didFocus = useRef(false);
  const focusRow = useCallback((element: HTMLDivElement | null) => {
    if (!element || didFocus.current) return;
    didFocus.current = true;
    if (document.activeElement === document.body) element.focus();
  }, []);
  const printerById = useMemo(
    () => new Map(printers.map((printer) => [printer.id, printer])),
    [printers],
  );
  const destinations = useMemo(() => printers.filter(isDispatchDestination), [printers]);
  const destinationById = useMemo(
    () => new Map(destinations.map((printer) => [printer.id, printer])),
    [destinations],
  );
  function canActOnFocus(job: PrintJobRead) {
    if (!focusCatalogReady) return false;
    if (job.printer_id === null) return user?.is_superuser === true && job.state === "queued";
    const destination = destinationById.get(job.printer_id);
    if (job.error === "dispatch_outcome_unknown") return destination?.access.can_control === true;
    return destination !== undefined;
  }

  const groups = [
    ...new Set([
      ...printers.map((printer) => groupOptionValue(printerGroup(printer))),
      ...(groupFilter === null ? [] : [groupFilter]),
    ]),
  ]
    .map((value) => ({ value, name: groupOptionName(value) }))
    .sort((a, b) => (a.name === null ? 1 : b.name === null ? -1 : a.name.localeCompare(b.name)));
  function showPrinterJobs(id: string, view?: FleetQueueView) {
    setScope({ printer: id === "all" ? null : id, group: groupFilter });
    // Toggling a table row only changes the filter. An explicit link to a
    // queue view should take the user to the results, even on a second click.
    if (!view) return;
    setQueueView(view);
    const heading = queueHeading.current;
    if (!heading) return;
    heading.focus({ preventScroll: true });
    // The empty state can be much shorter than the new result list.
    requestAnimationFrame(() => {
      if (document.activeElement === heading) heading.scrollIntoView({ block: "start" });
    });
  }

  const matchesFilters = useCallback(
    (job: PrintJobRead) => {
      const printer = printers.find(({ id }) => id === job.printer_id);
      const group = job.target_group?.trim() || (printer && printerGroup(printer));
      return (
        (printerFilter === null ||
          (job.printer_id == null ? "unassigned" : String(job.printer_id)) === printerFilter) &&
        (groupFilter === null || (group !== undefined && groupFilter === groupOptionValue(group)))
      );
    },
    [groupFilter, printerFilter, printers],
  );
  const queued = focusMode ? NO_QUEUED_JOBS : (normalQueue.data?.queued ?? NO_QUEUED_JOBS);
  const active = jobs.filter((job) => ACTIVE.has(job.state));
  const farmRows = (summaryQuery.data?.printers ?? []).filter(
    (row) =>
      destinationById.has(row.printer_id) &&
      (groupFilter === null || groupFilter === groupOptionValue(printerGroup(row))),
  );
  const recent = jobs.filter((job) => !ACTIVE.has(job.state) && job.state !== "queued");

  const filtered = printerFilter !== null || groupFilter !== null;
  const emptyState = filtered
    ? uiText("No jobs match these filters.")
    : queueView === "queued"
      ? uiText("The queue is empty")
      : queueView === "active"
        ? uiText("No active prints")
        : uiText("No recent jobs");
  const emptyAction = filtered ? (
    <Button variant="outline" size="sm" onClick={() => setScope(WHOLE_FLEET)}>
      {uiText("Clear filters")}
    </Button>
  ) : queueView === "queued" && active.length ? (
    <Button variant="outline" size="sm" onClick={() => setQueueView("active")}>
      {uiText("View active jobs")}
    </Button>
  ) : queueView === "queued" && recent.length ? (
    <Button variant="outline" size="sm" onClick={() => setQueueView("recent")}>
      {uiText("View recent jobs")}
    </Button>
  ) : queueView === "queued" && onAdd ? (
    <Button variant="outline" size="sm" onClick={onAdd}>
      {uiText("Add to queue")}
    </Button>
  ) : null;
  const allowedFocusId = focusMode && jobs.some(canActOnFocus) ? focusJobId : null;
  const { refetch: refetchFocused } = focused;
  const { refetch: refetchQueue } = normalQueue;
  const { refetch: refetchSummary } = summaryQuery;
  const mutate = useCallback(
    async <T,>(
      jobId: number,
      action: () => Promise<T>,
      onError?: (error: ApiError) => Promise<void>,
    ): Promise<boolean> => {
      if (focusMode && jobId !== allowedFocusId) return false;
      const session = getSessionVersion();
      setBusy(jobId);
      try {
        await action();
        if (session !== getSessionVersion()) return false;
        refreshFleet(commandClient, session);
        if (focusMode) await refetchFocused();
        else await Promise.all([refetchQueue(), refetchSummary()]);
        return session === getSessionVersion();
      } catch (error) {
        if (session === getSessionVersion()) {
          if (onError) await onError(parseApiError(error));
          else toast.error(error);
        }
        return false;
      } finally {
        setBusy(null);
      }
    },
    [allowedFocusId, commandClient, focusMode, refetchFocused, refetchQueue, refetchSummary],
  );

  const [unresolved, setUnresolved] = useState<PrintJobRead | null>(null);
  const draftPrinter =
    draft?.strategy === "manual" ? destinationById.get(Number(draft.printerId)) : undefined;
  const draftPlate = editTarget?.plate_index;
  const draftPlates = useQuery(
    gcodePlatesOptions(draftPlate != null ? (editTarget?.file_id ?? null) : null),
  );
  const feeds = useProjectFeeds(
    `${editTarget?.id}/${editTarget?.updated_at}`,
    draftPrinter?.provider === "bambu_lan" && draftPlate != null ? [draftPrinter] : [],
    draftPlate != null ? (draftPlates.data?.filaments_by_plate?.[draftPlate] ?? []) : [],
    draftPrinter?.id === editTarget?.printer_id ? editTarget?.feed_assignment : undefined,
  );

  const startChanged = !!draft && !!editTarget && changesStart(draft.start, editTarget);
  const start = useStartSchedule({
    draft: draft?.start ?? NO_START,
    target:
      editTarget && draft
        ? {
            fileId: editTarget.file_id,
            plateIndex: draftPlate ?? null,
            strategy: draft.strategy,
            printerId: draftPrinter?.id ?? null,
            targetGroup: draft.targetGroup.trim() || null,
          }
        : null,
    unchanged: !startChanged,
  });

  const editKey =
    editTarget && draft && editSession === sessionVersion
      ? JSON.stringify([
          sessionVersion,
          editTarget.id,
          editTarget.updated_at,
          draft,
          draftPrinter?.access.can_print,
          feeds.assignments,
          feeds.loading,
          feeds.invalid,
        ])
      : null;
  const editIdentity = useMemo(() => (editKey === null ? null : Symbol()), [editKey]);
  const latestEdit = useRef<symbol | null>(null);
  useLayoutEffect(() => {
    latestEdit.current = editIdentity;
    return () => {
      latestEdit.current = null;
    };
  }, [editIdentity]);

  function closeEdit() {
    setEditTarget(null);
    setDraft(null);
    setEditReview(null);
  }

  const beginEdit = useCallback(
    (job: PrintJobRead, destination?: PrinterRead) => {
      setEditSession(getSessionVersion());
      setEditReview(null);
      setEditTarget(job);
      const initial = editDraft(job, lanePosition(queued, job));
      setDraft(
        destination
          ? {
              ...initial,
              strategy: "manual",
              printerId: String(destination.id),
              targetGroup: initial.targetGroup === destination.group ? initial.targetGroup : "",
            }
          : initial,
      );
    },
    [queued],
  );

  async function saveEdit(review?: NonNullable<typeof editReview>) {
    const submittedDraft = latestEdit.current;
    if (
      !editTarget ||
      !draft ||
      submittedDraft === null ||
      savingEdit.current ||
      editSession !== getSessionVersion() ||
      feeds.loading ||
      feeds.invalid ||
      (review && review.draft !== submittedDraft)
    )
      return;
    if (draft.strategy === "manual" && !draftPrinter) return;
    if (startChanged && !start.request) return;
    const payload: QueueJobUpdate = { expected_updated_at: editTarget.updated_at };
    const targetGroup = draft.targetGroup.trim() || null;
    const queuePosition = Math.max(1, Number(draft.queuePosition) || 1);
    const routingChanged =
      draft.strategy !== editTarget.routing_strategy ||
      (draft.strategy === "manual" && Number(draft.printerId) !== editTarget.printer_id) ||
      targetGroup !== (editTarget.target_group ?? null) ||
      draft.compatibilityPolicy !== (editTarget.compatibility_policy ?? "safe");
    if (routingChanged) {
      payload.strategy = draft.strategy;
      payload.printer_id = draft.strategy === "manual" ? Number(draft.printerId) : null;
    }
    if (draft.priority !== (editTarget.priority ?? "normal")) payload.priority = draft.priority;
    if (targetGroup !== (editTarget.target_group ?? null)) payload.target_group = targetGroup;
    if (
      draft.reselectedOverride ||
      draft.compatibilityPolicy !== (editTarget.compatibility_policy ?? "safe")
    ) {
      payload.compatibility_policy = draft.compatibilityPolicy;
    }
    if (startChanged && start.request) payload.start = start.request;
    if (queuePosition !== draft.startedAt) payload.queue_position = queuePosition;
    if (draftPrinter && feeds.assignments[draftPrinter.id]) {
      const assignment = feeds.assignments[draftPrinter.id];
      if (
        assignment.length ||
        (draftPrinter.id === editTarget.printer_id && editTarget.feed_assignment?.length)
      ) {
        payload.feed_assignment = assignment;
      }
    }
    const write = review
      ? {
          ...review.payload,
          compatibility_policy: "allow_mismatch" as const,
          compatibility_confirmation: review.mismatch.compatibility_confirmation,
        }
      : payload;
    const isCurrent = () =>
      latestEdit.current === submittedDraft && editSession === getSessionVersion();
    savingEdit.current = true;
    try {
      const saved = await mutate(
        editTarget.id,
        () => updateJob(editTarget.id, write),
        async (error) => {
          if (!isCurrent()) return;
          if (
            draft.compatibilityPolicy !== "allow_mismatch" ||
            !draftPrinter?.access.can_print ||
            !compatibilityConfirmationRequired(error)
          ) {
            toast.error(error);
            return;
          }
          try {
            const report = await checkFleetCompatibility(
              editTarget.file_id,
              [draftPrinter.id],
              draftPlate ?? undefined,
            );
            if (!isCurrent()) return;
            const mismatch = reviewedMismatches(report, editTarget.file_id, [draftPrinter.id])?.[0];
            if (mismatch) setEditReview({ draft: submittedDraft, payload, mismatch });
            else toast.error(uiText("Compatibility check failed"));
          } catch (readError) {
            if (isCurrent()) toast.error(readError);
          }
        },
      );
      if (saved && isCurrent()) {
        closeEdit();
        toast.success(uiText("Queue job updated"));
      }
    } finally {
      savingEdit.current = false;
    }
  }

  const lastFailure = useFailedDestination(
    draft && editTarget && changesDestination(draft, editTarget) ? editTarget.file_id : null,
    commands,
  );
  const elsewhere = useElsewhereReview(lastFailure, [draftPrinter], editIdentity, saveEdit);

  async function resolveAs(resolution: "cancelled" | "failed") {
    if (!resolveTarget) return;
    const resolved = await mutate(resolveTarget.id, () => resolveJob(resolveTarget.id, resolution));
    if (resolved) setResolveTarget(null);
  }

  const startNowAction = useCallback(
    (job: PrintJobRead) => {
      if (!waitsForStart(job)) return null;
      return (
        <StartNowButton
          job={job}
          disabled={busy === job.id}
          onClick={() =>
            void mutate(job.id, () =>
              updateJob(job.id, {
                start: { mode: "asap" },
                expected_updated_at: job.updated_at,
              }),
            )
          }
        />
      );
    },
    [busy, mutate, updateJob],
  );

  const restoredReleaseAction = useCallback(
    (job: PrintJobRead) => {
      if (job.hold_reason !== RESTORED_FROM_BACKUP) return null;
      const allowed =
        job.printer_id === null ? user?.is_superuser === true : destinationById.has(job.printer_id);
      if (!allowed) return null;
      return (
        <Button
          variant="outline"
          size="sm"
          aria-label={uiText("Release {value1}", { value1: jobTitle(job) })}
          disabled={busy === job.id}
          onClick={() => void mutate(job.id, () => decideOperatorGate(job.id, "release"))}
        >
          {uiText("Release")}
        </Button>
      );
    },
    [busy, decideOperatorGate, destinationById, mutate, user?.is_superuser],
  );

  function recentActions(job: PrintJobRead) {
    return (
      <>
        {job.operator_gate_state === "pending" && (
          <ReleaseBedActions
            job={job}
            disabled={busy === job.id}
            onRelease={(verdict) =>
              void mutate(job.id, async () => {
                if (verdict) {
                  await reviewJob(job.id, { verdict });
                  void reviewChanged(commandClient, job.model_id);
                }
                await decideOperatorGate(job.id, "release");
              })
            }
            onHold={() => void mutate(job.id, () => decideOperatorGate(job.id, "hold"))}
          />
        )}
        {job.error === "dispatch_outcome_unknown" &&
          job.printer_id !== null &&
          destinationById.get(job.printer_id)?.access.can_control && (
            <Button size="sm" variant="outline" onClick={() => setUnresolved(job)}>
              {uiText("Resolve print outcome")}
            </Button>
          )}
        {job.retryable && job.operator_gate_state !== "pending" && (
          <Button
            variant="outline"
            size="sm"
            disabled={busy === job.id}
            onClick={() => void mutate(job.id, () => retryJob(job.id))}
          >
            <RefreshCw className="h-4 w-4" aria-hidden />
            {uiText("Retry")}
          </Button>
        )}
      </>
    );
  }

  const visible = useMemo(() => visibleQueue(queued, matchesFilters), [queued, matchesFilters]);
  const jobById = new Map(jobs.map((job) => [job.id, job]));
  const placeOf = (job: PrintJobRead) =>
    placeInLine(lanePosition(queued, job), job.id === visible.first);

  // A fresh job or printer read can withdraw a control while its dialog is open.
  if (focusMode) {
    const currentJob = jobs[0];
    const canAct = !!currentJob && canActOnFocus(currentJob);
    if (editTarget && (!canAct || currentJob.state !== "queued")) {
      closeEdit();
    }
    if (unresolved && (!canAct || currentJob.error !== "dispatch_outcome_unknown"))
      setUnresolved(null);
  }

  if (!focusMode && queueQuery.isLoading) {
    return (
      <Localized>
        <div className="space-y-3">
          {Array.from({ length: 3 }).map((_, index) => (
            <Skeleton key={index} className="h-20 w-full" />
          ))}
        </div>
      </Localized>
    );
  }

  return (
    <Localized>
      <div className="fleet-panels space-y-4">
        {canReviewStock && stockDialog.mounted && stockReview?.session === spoolmanSession && (
          <FleetReservationReview
            key={stockReview.instance}
            open={stockReviewOpen}
            session={stockReview.session}
            jobId={stockReview.jobId}
            onClose={closeStockReview}
            printers={printers}
            jobs={jobs}
          />
        )}
        <ConfirmModal
          open={deleteTarget !== null}
          onClose={() => setDeleteTarget(null)}
          onConfirm={() => {
            if (!deleteTarget) return;
            const id = deleteTarget.id;
            setDeleteTarget(null);
            void mutate(id, () => deleteJob(id));
          }}
          title={uiText("Delete queued job?")}
          description={uiText(
            "This permanently removes the pending job from the queue. It does not cancel an active printer.",
          )}
          confirmLabel={uiText("Delete job")}
        />
        <Modal
          open={resolveTarget !== null}
          variant="confirmation"
          dismissible={resolveTarget === null || busy !== resolveTarget.id}
          onClose={() => setResolveTarget(null)}
          title={uiText("Resolve stale job")}
          description={
            resolveTarget &&
            uiText(
              "Use this only when the printer is no longer running {value1}. This updates PrintStash history; it does not send a command to the printer.",
              { value1: jobTitle(resolveTarget) },
            )
          }
          footer={
            resolveTarget && (
              <>
                <Button
                  variant="outline"
                  className="border-input"
                  disabled={busy === resolveTarget.id}
                  data-autofocus={busy === resolveTarget.id ? undefined : ""}
                  onClick={() => setResolveTarget(null)}
                >
                  {uiText("Cancel")}
                </Button>
                <Button
                  variant="outline"
                  disabled={busy === resolveTarget.id}
                  onClick={() => void resolveAs("cancelled")}
                >
                  {uiText("Mark cancelled")}
                </Button>
                <Button
                  disabled={busy === resolveTarget.id}
                  onClick={() => void resolveAs("failed")}
                >
                  {uiText("Mark failed")}
                </Button>
              </>
            )
          }
        />
        <Modal
          open={unresolved !== null}
          onClose={() => setUnresolved(null)}
          title={uiText("Resolve print outcome")}
          description={uiText("Check the printer before recording whether this job printed.")}
          dismissible={busy !== unresolved?.id}
          footer={
            unresolved && (
              <>
                <Button
                  variant="outline"
                  disabled={busy === unresolved.id}
                  onClick={() => setUnresolved(null)}
                >
                  {uiText("Cancel")}
                </Button>
                {(["did_not_print", "printed"] as const).map((outcome) => (
                  <Button
                    key={outcome}
                    variant={outcome === "printed" ? "default" : "outline"}
                    disabled={busy === unresolved.id}
                    onClick={() =>
                      void mutate(unresolved.id, () =>
                        resolveDispatchOutcome(unresolved.id, outcome),
                      ).then((saved) => {
                        if (saved) setUnresolved(null);
                      })
                    }
                  >
                    {outcome === "printed" ? uiText("Printed") : uiText("Did not print")}
                  </Button>
                ))}
              </>
            )
          }
        />
        <Modal
          open={editIdentity !== null}
          onClose={() => {
            if (busy !== editTarget?.id) closeEdit();
          }}
          title={uiText("Edit queue job")}
          description={uiText(
            "Adjust the queue without changing the Model’s recommended Revision.",
          )}
          footer={
            editTarget && draft ? (
              <>
                <Button variant="outline" onClick={closeEdit} disabled={busy === editTarget.id}>
                  {uiText("Cancel")}
                </Button>
                <Button
                  onClick={elsewhere.ask}
                  loading={busy === editTarget.id}
                  disabled={
                    (draft.strategy === "manual" && !draftPrinter) ||
                    start.problem !== null ||
                    lastFailure.problem !== null ||
                    !Number.isInteger(Number(draft.queuePosition)) ||
                    Number(draft.queuePosition) < 1 ||
                    feeds.loading ||
                    feeds.invalid ||
                    (draftPlate != null &&
                      draftPrinter?.provider === "bambu_lan" &&
                      draftPlates.isPending)
                  }
                >
                  {uiText("Save job")}
                </Button>
              </>
            ) : undefined
          }
        >
          <FailedDestinationNote {...lastFailure} />
          {editTarget && draft && (
            <QueueEditForm
              job={editTarget}
              draft={draft}
              destinations={destinations}
              assigned={printers.find((printer) => printer.id === editTarget.printer_id)}
              feedFields={feeds.fields}
              start={start}
              startChanged={startChanged}
              onChange={setDraft}
            />
          )}
        </Modal>
        {elsewhere.dialog}
        <ConfirmModal
          open={editReview !== null && editReview.draft === editIdentity}
          onClose={() => setEditReview(null)}
          onConfirm={() => {
            setEditReview(null);
            if (editReview) elsewhere.recheck(() => void saveEdit(editReview));
          }}
          {...mismatchReviewCopy(editReview ? [editReview.mismatch] : [])}
          confirmLabel={uiText("Print anyway")}
        >
          {editReview && editTarget && (
            <ul className="space-y-1 text-sm wrap-anywhere">
              {mismatchReviewFacts(
                editTarget.display_name,
                draftPlate ?? null,
                [editReview.mismatch],
                (id) => printerById.get(id)?.name,
              ).map(({ key, text }) => (
                <li key={key}>{text}</li>
              ))}
            </ul>
          )}
        </ConfirmModal>
        {focusMode ? (
          <div className="queue-register" ref={focusedQueue} tabIndex={-1}>
            {focused.isError ? (
              <ErrorState
                message={uiText("workshop.focusUnavailable")}
                retryLabel={uiText("Retry")}
                onRetry={() => void focused.refetch()}
              />
            ) : focused.isPending || !focused.isFetchedAfterMount ? (
              <p role="status" className="p-4 text-sm text-muted-foreground">
                {uiText("Loading…")}
              </p>
            ) : (
              <QueueSection
                title={uiText("workshop.focusJob")}
                emptyState={uiText("workshop.focusGone")}
                emptyAction={null}
                jobs={jobs}
                printers={printerById}
                busy={busy}
                focusRow={focusRow}
                actions={(job) =>
                  !canActOnFocus(job) ? null : job.state === "queued" ? (
                    <>
                      {startNowAction(job)}
                      {restoredReleaseAction(job)}
                      {stockReviewAction(job)}
                      <Button variant="outline" size="sm" onClick={() => beginEdit(job)}>
                        {uiText("Edit")}
                      </Button>
                    </>
                  ) : (
                    recentActions(job)
                  )
                }
              />
            )}
          </div>
        ) : (
          <>
            {summaryQuery.isError && (
              <div role="alert">
                {userMessage(summaryQuery.error)}{" "}
                <Button size="sm" variant="outline" onClick={() => void summaryQuery.refetch()}>
                  {uiText("Retry")}
                </Button>
              </div>
            )}
            {farmRows.length > 0 && (
              <section className="routing-map-shell" aria-label={uiText("Farm routing")}>
                <header className="routing-map-title">
                  <h2 className="routing-map-heading">{uiText("Farm routing")}</h2>
                  <div className="routing-map-actions">
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-pressed={mapView}
                      onClick={() => showOverview("map")}
                    >
                      <Network />
                      {uiText("Map")}
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      aria-pressed={!mapView}
                      onClick={() => showOverview("table")}
                    >
                      <Table2 />
                      {uiText("Table")}
                    </Button>
                  </div>
                </header>
                {mapView ? (
                  <RoutingMap
                    rows={farmRows}
                    printers={destinations}
                    jobs={visible.jobs}
                    listed={jobById}
                    placeOf={placeOf}
                    onEdit={beginEdit}
                    onAdd={onAdd}
                    onJobs={(id, running) => showPrinterJobs(id, running ? "active" : "queued")}
                  />
                ) : (
                  <FarmDispatchBoard
                    queued={queued}
                    jobs={jobById}
                    rows={farmRows}
                    selected={printerFilter ?? "all"}
                    onSelect={showPrinterJobs}
                  />
                )}
              </section>
            )}
            <div className="queue-register">
              <div className="fleet-filter-row queue-register-toolbar">
                <h2 ref={queueHeading} tabIndex={-1} className="scroll-mt-3">
                  {uiText("Print queue")}
                </h2>
                <div
                  className="farm-queue-scopes"
                  role="group"
                  aria-label={uiText("fleet.queueView")}
                >
                  {(["queued", "active", "recent"] as const).map((view) => {
                    const label =
                      view === "queued"
                        ? uiText("Queued")
                        : view === "active"
                          ? uiText("Active")
                          : uiText("queue.recent");
                    return (
                      <Button
                        key={view}
                        size="sm"
                        variant="ghost"
                        className="aria-pressed:bg-accent aria-pressed:text-accent-foreground"
                        aria-label={label}
                        aria-pressed={queueView === view}
                        onClick={() => setQueueView(view)}
                      >
                        {label}
                        {view !== "recent" && (
                          <span>
                            {view === "queued"
                              ? visible.jobs.length
                              : active.filter(matchesFilters).length}
                          </span>
                        )}
                      </Button>
                    );
                  })}
                </div>
                <label>
                  {uiText("Printer")}
                  <select
                    className={inputClasses}
                    aria-label={uiText("Printer")}
                    value={printerFilter ?? "all"}
                    onChange={(event) => showPrinterJobs(event.target.value)}
                  >
                    <option value="all">{uiText("All printers")}</option>
                    <option value="unassigned">{uiText("Unassigned")}</option>
                    {printers.map((printer) => (
                      <option key={printer.id} value={printer.id}>
                        {printer.name}
                      </option>
                    ))}
                    {printerFilter !== null &&
                      printerFilter !== "unassigned" &&
                      !printerById.has(Number(printerFilter)) && (
                        <option value={printerFilter}>
                          {uiText("Printer {value1}", { value1: printerFilter })}
                        </option>
                      )}
                  </select>
                </label>
                <label>
                  {uiText("Group")}
                  <select
                    className={inputClasses}
                    aria-label={uiText("Group")}
                    value={groupFilter ?? "all"}
                    onChange={({ target: { value } }) =>
                      setScope({ printer: null, group: value === "all" ? null : value })
                    }
                  >
                    <option value="all">{uiText("All groups")}</option>
                    {groups.map(({ value, name }) => (
                      <option key={value} value={value}>
                        {name ?? uiText("Ungrouped")}
                      </option>
                    ))}
                  </select>
                </label>
                {canReviewStock && (
                  <Button
                    ref={reviewFallback}
                    size="sm"
                    variant="outline"
                    onClick={(event) => openStockReview(event.currentTarget)}
                  >
                    {uiText("fleet.reservations.review")}
                  </Button>
                )}
              </div>
              {queueQuery.isError && (
                <div role="alert" className="space-y-2 text-sm text-destructive">
                  <p>{userMessage(queueQuery.error)}</p>
                  <Button variant="outline" size="sm" onClick={() => void queueQuery.refetch()}>
                    {uiText("Retry")}
                  </Button>
                </div>
              )}
              {queueView === "queued" && (
                <WaitingJobs
                  emptyState={emptyState}
                  emptyHelp={filtered ? undefined : uiText("queue.emptyHelp")}
                  emptyAction={visible.jobs.length ? null : emptyAction}
                  queue={visible}
                  printers={printerById}
                  busy={busy}
                  releaseAction={restoredReleaseAction}
                  startAction={startNowAction}
                  stockAction={stockReviewAction}
                  mutate={mutate}
                  updateJob={updateJob}
                  onEdit={beginEdit}
                  onDelete={setDeleteTarget}
                />
              )}
              {queueView === "active" && (
                <QueueSection
                  emptyState={emptyState}
                  emptyAction={emptyAction}
                  title={uiText("Active")}
                  jobs={active.filter(matchesFilters)}
                  printers={printerById}
                  busy={busy}
                  actions={(job) =>
                    job.printer_id != null &&
                    destinationById.get(job.printer_id)?.access.can_control ? (
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busy === job.id}
                        onClick={() => setResolveTarget(job)}
                      >
                        {uiText("Resolve")}
                      </Button>
                    ) : null
                  }
                />
              )}
              {queueView === "recent" && (
                <QueueSection
                  emptyState={emptyState}
                  emptyAction={emptyAction}
                  title={uiText("queue.recent")}
                  jobs={recent.filter(matchesFilters)}
                  printers={printerById}
                  busy={busy}
                  actions={recentActions}
                />
              )}
              {queueView === "recent" && recent.length >= historyLimit && historyLimit < 100 && (
                <div className="flex justify-center">
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => setHistoryLimit((value) => Math.min(value + 20, 100))}
                  >
                    {uiText("Load older jobs")}
                  </Button>
                </div>
              )}
            </div>
          </>
        )}
      </div>
    </Localized>
  );
}
