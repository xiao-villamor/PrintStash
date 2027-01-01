import { useCallback, useId, useLayoutEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { FleetReservationAccounting } from "@/components/fleet-reservation-accounting";
import { FleetReservationOverview, RollFacts } from "@/components/fleet-reservation-overview";
import { FleetReservationPlan } from "@/components/fleet-reservation-plan";
import {
  formatReservationGrams,
  isReservationReleaseBlocker,
  reservationReasonLabel,
  reservationReleaseBlockerLabel,
} from "@/components/reservation-stock";
import { Button, buttonVariants } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Modal } from "@/components/ui/modal";
import {
  reservationKeys,
  reservationObservationHasExpired,
  useReservationCommands,
  useReservationObservationExpiry,
  useReservationQueue,
} from "@/features/printers/spool-reservations";
import { useAuth } from "@/lib/auth-context";
import { getUser } from "@/lib/auth-store";
import { parseApiError } from "@/lib/errors";
import { parseApiInstant } from "@/lib/format";
import { useUiLocale } from "@/lib/i18n";
import { Link } from "@/lib/link";
import { uiText, type MessageKey } from "@/lib/locale";
import { queryKeys } from "@/lib/query-client";
import { useSpoolmanAdministrator } from "@/lib/queries/settings-spoolman";
import { getSessionVersion } from "@/lib/session-transport";
import type { PrinterRead, PrintJobRead } from "@/types";
import type {
  ReservationAccountingItem,
  ReservationMargin,
  ReservationQueueIdentity,
  ReservationQueueReview,
  ReservationQueueRow,
  ReservationReleaseBlocker,
} from "@/types/spool-reservations";

type Edit =
  | { kind: "margin"; base: ReservationMargin }
  | { kind: "reselect" | "release"; base: ReservationQueueRow }
  | { kind: "account"; base: ReservationAccountingItem };

type Notice =
  | "recheckWrite"
  | "recordChanged"
  | "replacementMaterial"
  | "replacementFeed"
  | "replacementSelection"
  | "replacementInventory"
  | "replacementDemand"
  | "replacementAccounting"
  | "replacementSaved"
  | "released"
  | "marginSaved"
  | "accountingSaved";

const notices = {
  recheckWrite: "fleet.reservations.recheckWrite",
  recordChanged: "fleet.reservations.recordChanged",
  replacementMaterial: "fleet.reservations.chooseMatchingMaterial",
  replacementFeed: "fleet.reservations.feedSpoolConflict",
  replacementSelection: "reservations.reason.selectionChanged",
  replacementInventory: "fleet.reservations.recheckReplacementInventory",
  replacementDemand: "reservations.reason.demandUnverified",
  replacementAccounting: "reservations.reason.accountingPending",
  replacementSaved: "fleet.reservations.replacementSaved",
  released: "fleet.reservations.released",
  marginSaved: "fleet.reservations.marginSaved",
  accountingSaved: "fleet.reservations.accountingSaved",
} satisfies Record<Notice, MessageKey>;

function isAccessRefusal(status: number) {
  return status === 401 || status === 403;
}

function replacementRefusal(code: string): Notice {
  switch (code) {
    case "material_changed":
      return "replacementMaterial";
    case "feed_spool_mapping_conflict":
      return "replacementFeed";
    case "stock_selection_changed":
      return "replacementSelection";
    case "spool_selection_target_changed":
    case "stock_unavailable":
    case "stock_observation_stale":
      return "replacementInventory";
    case "stock_demand_unknown":
      return "replacementDemand";
    case "stock_accounting_pending":
      return "replacementAccounting";
    default:
      return "recheckWrite";
  }
}

type AssessmentContext = Pick<
  ReservationQueueIdentity,
  "printer_id" | "printer_name" | "plate_index"
>;
function printerLabel(id: number, name: string | null, printers: readonly PrinterRead[]) {
  return (
    name ??
    printers.find((printer) => printer.id === id)?.name ??
    uiText("Printer {value1}", { value1: String(id) })
  );
}

function loadDestination(job: AssessmentContext, printers: readonly PrinterRead[]) {
  return job.printer_id === null ? null : printerLabel(job.printer_id, job.printer_name, printers);
}

function contextLabel(context: AssessmentContext, printers: readonly PrinterRead[]) {
  const { printer_id: id, printer_name: name, plate_index: plate } = context;
  const destination = id === null ? uiText("Unassigned") : printerLabel(id, name, printers);
  return plate === null ? destination : `${destination} · ${uiText("Sliced plate")} ${plate}`;
}

function jobLabel(row: ReservationQueueIdentity, jobs: readonly PrintJobRead[]) {
  const local = jobs.find((job) => job.id === row.job_id && job.file_id === row.file_id);
  return [
    uiText("fleet.reservations.job", { id: row.job_id }),
    local ? local.display_name : uiText("fleet.reservations.file", { id: row.file_id }),
  ].join(" · ");
}

function sameJobPlan(before: ReservationQueueRow, after: ReservationQueueRow) {
  return (
    before.file_id === after.file_id &&
    before.plate_index === after.plate_index &&
    before.printer_id === after.printer_id &&
    before.selection_target === after.selection_target &&
    before.planned.length === after.planned.length &&
    before.planned.every((original) =>
      after.planned.some(
        (saved) =>
          saved.tool_index === original.tool_index &&
          saved.spool_id === original.spool_id &&
          saved.spool_filament_id === original.spool_filament_id,
      ),
    )
  );
}

function currentEdit(edit: Edit, data: ReservationQueueReview): Edit | null {
  if (edit.kind === "margin") return { kind: "margin", base: data.margin };
  if (edit.kind === "account") {
    const item = data.accounting.find(({ attempt_id }) => attempt_id === edit.base.attempt_id);
    if (
      !item?.can_account ||
      item.receipt_id !== null ||
      item.spool_ids.length !== edit.base.spool_ids.length ||
      !item.spool_ids.every((id) => edit.base.spool_ids.includes(id))
    )
      return null;
    return { kind: "account", base: item };
  }
  const job = data.jobs.find(({ job_id }) => job_id === edit.base.job_id);
  return job?.actions.includes(edit.kind) &&
    (edit.kind !== "release" || !job.release_blocker) &&
    sameJobPlan(edit.base, job)
    ? { kind: edit.kind, base: job }
    : null;
}

function sameHistory(before: string, after: string) {
  // A restore can reuse a numeric ID. Compare the resource and epoch from
  // the wire tag, and always send the complete tag returned by the server.
  const history = /^("spool-reservation-[a-z0-9-]+-e[0-9a-f]{32})-v\d+"$/;
  const previous = history.exec(before)?.[1];
  return previous !== undefined && previous === history.exec(after)?.[1];
}

function marginInputValue(value: string, locale: string) {
  return isWireDecimal(value)
    ? new Intl.NumberFormat(locale, { useGrouping: false, maximumFractionDigits: 12 }).format(value)
    : value;
}

function isWireDecimal(value: string): value is `${number}` {
  return /^\d+(?:\.\d+)?(?:e[+-]?\d+)?$/i.test(value);
}

function decimalMargin(value: string, separator: string) {
  const decimal = value.trim().replace(separator, ".");
  return /^(?:\d{1,12}(?:\.\d{0,12})?|\.\d{1,12})$/.test(decimal) ? decimal : null;
}

export function FleetReservationReview({
  open = true,
  session,
  jobId,
  onClose,
  printers,
  jobs,
}: {
  open?: boolean;
  session: number;
  jobId?: number;
  onClose: () => void;
  printers: readonly PrinterRead[];
  jobs: readonly PrintJobRead[];
}) {
  const { verified } = useAuth();
  const activeSession = useSpoolmanAdministrator();
  if (verified !== true || activeSession !== session) return null;
  return (
    <ReservationReviewDialog
      key={session}
      session={session}
      open={open}
      initialJobId={jobId}
      onClose={onClose}
      printers={printers}
      jobs={jobs}
    />
  );
}

function ReservationReviewDialog({
  session,
  open,
  initialJobId,
  onClose,
  printers,
  jobs,
}: {
  session: number;
  open: boolean;
  initialJobId?: number;
  onClose: () => void;
  printers: readonly PrinterRead[];
  jobs: readonly PrintJobRead[];
}) {
  const locale = useUiLocale();
  const decimalSeparator =
    new Intl.NumberFormat(locale).formatToParts(1.1).find((part) => part.type === "decimal")
      ?.value ?? ".";
  const reviewId = useId();
  const [balancesOpen, setBalancesOpen] = useState(false);
  const marginInput = useId();
  const [offsets, setOffsets] = useState([0]);
  const [closingData, setClosingData] = useState<ReservationQueueReview>();
  const [jobId, setJobId] = useState(initialJobId);
  const [edit, setEdit] = useState<Edit | null>(null);
  const [marginText, setMarginText] = useState("");
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [releaseRefusal, setReleaseRefusal] = useState<{
    jobId: number;
    blocker: ReservationReleaseBlocker;
  } | null>(null);
  const focusEditor = useCallback((element: HTMLElement | null) => {
    element?.focus({ preventScroll: true });
  }, []);
  const pendingWrite = useRef(false);
  const editGeneration = useRef(0);
  const headingFocus = useRef<HTMLDivElement>(null);
  const editOpener = useRef<string | null>(null);
  const restoreEditOpener = useRef(false);
  const jobOpener = useRef<number | undefined>(undefined);
  const recheckButton = useRef<HTMLButtonElement>(null);
  const releaseRecheckButton = useRef<HTMLButtonElement>(null);
  const releaseCancelButton = useRef<HTMLButtonElement>(null);
  const noticeFocus = useRef<HTMLParagraphElement>(null);
  const restoreReleaseFocus = useRef(false);
  const offset = offsets.at(-1) ?? 0;
  const filter = jobId !== undefined ? { job_id: jobId } : offset === 0 ? {} : { offset };
  const query = useReservationQueue(filter, open && !refused);
  const commands = useReservationCommands();
  const client = useQueryClient();
  const denied = refused || isAccessRefusal(parseApiError(query.error).status);
  const data = denied ? undefined : open ? query.data : closingData;
  const observation = data?.observation;
  const expired = useReservationObservationExpiry(observation);
  const canAct =
    open && !!data && query.isSuccess && query.fetchStatus === "idle" && !busy && !expired;
  const focused = jobId === undefined ? undefined : data?.jobs.find((job) => job.job_id === jobId);
  const editMatchesRead = !!(edit && data && currentEdit(edit, data)?.base.etag === edit.base.etag);
  const changed = !busy && query.isSuccess && edit !== null && !editMatchesRead;
  const visibleNotice = notice ?? (changed ? "recordChanged" : null);
  const focusedBlocker =
    focused?.release_blocker ??
    (releaseRefusal && releaseRefusal.jobId === jobId ? releaseRefusal.blocker : null);
  const releaseBlocker = edit?.kind === "release" ? focusedBlocker : null;
  const blocked =
    releaseBlocker !== null ||
    visibleNotice === "recheckWrite" ||
    visibleNotice === "recordChanged" ||
    visibleNotice === "replacementInventory" ||
    visibleNotice === "replacementDemand";
  const refusal =
    blocked ||
    visibleNotice === "replacementMaterial" ||
    visibleNotice === "replacementFeed" ||
    visibleNotice === "replacementSelection" ||
    visibleNotice === "replacementAccounting";
  const observed = observation?.observed_at ? parseApiInstant(observation.observed_at) : null;
  const parsedMargin = decimalMargin(marginText, decimalSeparator);
  const invalidMargin = marginText.trim() !== "" && parsedMargin === null;
  const releaseOpen = open && !denied && edit?.kind === "release";
  const releaseRecovery = expired || blocked || query.isError;

  useLayoutEffect(() => {
    return () => {
      editGeneration.current += 1;
    };
  }, [open]);

  useLayoutEffect(() => {
    if (edit || !restoreEditOpener.current || !open) return;
    restoreEditOpener.current = false;
    const trigger = editOpener.current && document.getElementById(editOpener.current);
    if (trigger && !trigger.matches(":disabled")) trigger.focus({ preventScroll: true });
    else headingFocus.current?.focus({ preventScroll: true });
  }, [edit, open]);

  useLayoutEffect(() => {
    if (!releaseOpen || releaseRecovery || !restoreReleaseFocus.current) return;
    restoreReleaseFocus.current = false;
    if (document.activeElement === document.body || document.activeElement?.matches(":disabled"))
      releaseCancelButton.current?.focus({ preventScroll: true });
  }, [releaseOpen, releaseRecovery]);

  useLayoutEffect(() => {
    if (!open || busy || (!expired && !refusal && !query.isError)) return;
    if (document.activeElement === document.body || document.activeElement?.matches(":disabled")) {
      const target =
        refusal && !blocked && !expired
          ? noticeFocus.current
          : releaseOpen
            ? releaseRecheckButton.current
            : recheckButton.current;
      if (target && !target.matches(":disabled")) target.focus({ preventScroll: true });
    }
  }, [open, busy, expired, refusal, blocked, query.isError, releaseOpen]);

  function stopEdit(nextNotice: Notice | null = null) {
    editGeneration.current += 1;
    restoreEditOpener.current = true;
    restoreReleaseFocus.current = false;
    setEdit(null);
    setNotice(nextNotice);
  }

  function beginEdit(next: Edit, trigger: HTMLElement) {
    if (!sameSession() || reservationObservationHasExpired(observation)) return;
    editGeneration.current += 1;
    editOpener.current = trigger.id;
    setNotice(null);
    setEdit(next);
    if (next.kind === "margin") {
      setMarginText(marginInputValue(next.base.margin_g, locale));
    }
  }

  const withholdReview = useCallback(() => {
    editGeneration.current += 1;
    setRefused(true);
  }, []);

  function sameSession() {
    return session === getSessionVersion() && getUser()?.is_superuser === true;
  }

  async function write(command: () => Promise<object>, saved: Notice) {
    if (!canAct || blocked || pendingWrite.current || !edit || !sameSession()) return;
    const current = client.getQueryState<ReservationQueueReview>(
      reservationKeys.queue(session, filter),
    );
    if (
      current?.status !== "success" ||
      current.fetchStatus !== "idle" ||
      !current.data ||
      reservationObservationHasExpired(current.data.observation) ||
      currentEdit(edit, current.data)?.base.etag !== edit.base.etag
    )
      return;

    const generation = editGeneration.current;
    pendingWrite.current = true;
    setBusy(true);
    setNotice(null);
    try {
      await command();
      if (generation === editGeneration.current && sameSession()) stopEdit(saved);
    } catch (error) {
      if (generation !== editGeneration.current || !sameSession()) return;
      const { status, code } = parseApiError(error);
      if (isAccessRefusal(status)) withholdReview();
      else if (edit.kind === "release" && status === 409 && isReservationReleaseBlocker(code))
        setReleaseRefusal({ jobId: edit.base.job_id, blocker: { code, slot_key: null } });
      else setNotice(saved === "replacementSaved" ? replacementRefusal(code) : "recheckWrite");
    } finally {
      pendingWrite.current = false;
      setBusy(false);
    }
  }

  async function recheck() {
    if (!open || denied || pendingWrite.current || query.isFetching || !sameSession()) return;
    const generation = editGeneration.current;
    const latest = await query.refetch({ cancelRefetch: false });
    if (sameSession() && isAccessRefusal(parseApiError(latest.error).status)) {
      withholdReview();
      return;
    }
    if (
      generation !== editGeneration.current ||
      !sameSession() ||
      latest.isError ||
      !latest.data ||
      reservationObservationHasExpired(latest.data.observation)
    )
      return;

    if (jobId !== undefined && (edit?.kind === "release" || releaseRefusal?.jobId === jobId)) {
      const current = latest.data.jobs.find(({ job_id }) => job_id === jobId);
      const blocker = current?.release_blocker;
      setReleaseRefusal(blocker ? { jobId, blocker } : null);
      if (edit?.kind === "release") {
        if (blocker) {
          setNotice(null);
          return;
        }
        if (releaseBlocker) {
          stopEdit();
          return;
        }
      }
    }

    if (!edit) return;
    const next = currentEdit(edit, latest.data);
    if (!next || !sameHistory(edit.base.etag, next.base.etag)) {
      setNotice("recordChanged");
      return;
    }
    setEdit(next);
    if (next.kind === "reselect")
      void client.refetchQueries({ queryKey: queryKeys.spools, exact: true, type: "active" });
    setNotice(null);
  }

  function focusQueueHeading() {
    jobOpener.current = undefined;
    headingFocus.current?.focus({ preventScroll: true });
  }

  function showJob(next: number | undefined) {
    if (reservationObservationHasExpired(observation)) return;
    editGeneration.current += 1;
    focusQueueHeading();
    if (next === undefined) jobOpener.current = jobId;
    setReleaseRefusal(null);
    setJobId(next);
  }

  function restoreJobFocus(id: number, element: HTMLButtonElement | null) {
    if (jobOpener.current !== id || !element || element.disabled) return;
    jobOpener.current = undefined;
    if (document.activeElement === headingFocus.current) element.focus({ preventScroll: true });
  }

  function closeReview() {
    editGeneration.current += 1;
    // Keep the outgoing panel's size while its query is cancelled.
    setClosingData(data);
    onClose();
  }

  function recheckControl(inConfirmation = false) {
    return (
      <Button
        ref={inConfirmation ? releaseRecheckButton : recheckButton}
        size="sm"
        variant="outline"
        disabled={busy || query.isFetching}
        onClick={() => {
          if (inConfirmation) restoreReleaseFocus.current = true;
          void recheck();
        }}
      >
        {uiText("fleet.reservations.recheck")}
      </Button>
    );
  }

  const expiryNotice = expired && (
    <p role="status" className="text-sm text-warning">
      {uiText("reservations.previewExpired")}
    </p>
  );

  function noticeText() {
    const text = releaseBlocker
      ? reservationReleaseBlockerLabel(releaseBlocker)
      : visibleNotice && uiText(notices[visibleNotice]);
    return text === null ? null : (
      <p
        ref={noticeFocus}
        tabIndex={-1}
        role={refusal ? "alert" : "status"}
        className={refusal ? "text-sm text-warning" : "text-sm"}
      >
        {text}
      </p>
    );
  }

  return (
    <>
      <Modal
        open={open}
        title={uiText("fleet.reservations.review")}
        onClose={() => {
          if (!denied && edit && !pendingWrite.current) stopEdit();
          else closeReview();
        }}
        dismissible={!releaseOpen}
        className="h-192"
        bodyClassName="space-y-4"
      >
        {denied ? (
          <div ref={focusEditor} tabIndex={-1}>
            <ErrorState message={uiText("fleet.reservations.accessUnavailable")} />
          </div>
        ) : (
          <>
            <div
              className="flex flex-wrap items-center justify-between gap-2 outline-none"
              ref={headingFocus}
              tabIndex={-1}
            >
              <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
                {jobId !== undefined && initialJobId === undefined && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy || expired || edit !== null}
                    onClick={() => showJob(undefined)}
                  >
                    {uiText("fleet.reservations.back")}
                  </Button>
                )}
                {observation?.state === "unavailable" &&
                  uiText("fleet.reservations.stockUnavailable")}
                {observation?.state === "disabled" && uiText("fleet.reservations.stockDisabled")}
                {observation?.state === "fresh" && observed && (
                  <time dateTime={observation.observed_at ?? undefined}>
                    {uiText("fleet.reservations.stockAsOf", {
                      time: new Intl.DateTimeFormat(locale, {
                        dateStyle: "medium",
                        timeStyle: "short",
                      }).format(observed),
                    })}
                  </time>
                )}
              </div>
              {!releaseOpen && recheckControl()}
            </div>
            {!releaseOpen && expiryNotice}
            {edit?.kind !== "release" && noticeText()}
            {open && query.isPending && <p role="status">{uiText("Loading…")}</p>}
            {query.isError && <ErrorState message={uiText("fleet.reservations.readFailed")} />}
            {data && (
              <>
                {focused && (
                  <section className="space-y-2 rounded-md border border-border p-3 text-sm">
                    <h3 className="wrap-anywhere font-semibold">{jobLabel(focused, jobs)}</h3>
                    <p className="text-muted-foreground">{contextLabel(focused, printers)}</p>
                    {!expired && focused.reason && <p>{reservationReasonLabel(focused.reason)}</p>}
                    {!releaseOpen && focusedBlocker && (
                      <p className="text-sm text-warning">
                        {reservationReleaseBlockerLabel(focusedBlocker)}
                      </p>
                    )}
                    {!expired && !!focused.rolls.length && (
                      <>
                        <p className="text-sm text-muted-foreground">
                          {uiText("fleet.reservations.reservedAhead")}
                        </p>
                        <RollFacts
                          rolls={focused.rolls}
                          destination={loadDestination(focused, printers)}
                        />
                      </>
                    )}
                    {edit?.kind === "reselect" ? (
                      <div
                        ref={focusEditor}
                        tabIndex={-1}
                        className="space-y-2 border-t border-border pt-3 outline-none"
                      >
                        <FleetReservationPlan
                          job={edit.base}
                          destination={loadDestination(focused, printers)}
                          disabled={!canAct || blocked || !editMatchesRead}
                          busy={busy}
                          expired={expired}
                          onDenied={withholdReview}
                          onCancel={() => stopEdit()}
                          onSave={(plan) =>
                            void write(
                              () => commands.decideJob(edit.base.job_id, plan, edit.base.etag),
                              "replacementSaved",
                            )
                          }
                        />
                      </div>
                    ) : (
                      <div className="flex flex-wrap gap-2">
                        {focused.actions.includes("reselect") && (
                          <Button
                            id={`${reviewId}-reselect`}
                            size="sm"
                            variant="outline"
                            disabled={!canAct || edit !== null}
                            onClick={(event) =>
                              beginEdit({ kind: "reselect", base: focused }, event.currentTarget)
                            }
                          >
                            {uiText("fleet.reservations.reselect")}
                          </Button>
                        )}
                        {focused.actions.includes("release") && !focusedBlocker && (
                          <Button
                            id={`${reviewId}-release`}
                            size="sm"
                            variant="outline"
                            disabled={!canAct || edit !== null}
                            onClick={(event) =>
                              beginEdit({ kind: "release", base: focused }, event.currentTarget)
                            }
                          >
                            {uiText("fleet.reservations.release")}
                          </Button>
                        )}
                      </div>
                    )}
                  </section>
                )}
                {jobId === undefined && (
                  <>
                    <FleetReservationOverview
                      data={data}
                      showStock={!expired}
                      canNavigate={canAct && edit === null}
                      hasPreviousPage={offsets.length > 1}
                      balancesOpen={balancesOpen}
                      describeJob={(job) => ({
                        name: jobLabel(job, jobs),
                        context: contextLabel(job, printers),
                        destination: loadDestination(job, printers),
                      })}
                      onToggleBalances={() => setBalancesOpen((open) => !open)}
                      onReviewJob={showJob}
                      onPreviousPage={() => {
                        if (reservationObservationHasExpired(observation)) return;
                        focusQueueHeading();
                        setOffsets((previous) => previous.slice(0, -1));
                      }}
                      onNextPage={(next) => {
                        if (reservationObservationHasExpired(observation)) return;
                        focusQueueHeading();
                        setOffsets((previous) => [...previous, next]);
                      }}
                      onJobTrigger={restoreJobFocus}
                    />
                    <section className="space-y-2 rounded-md border border-border p-3 text-sm">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                          <h3 className="font-semibold">
                            {uiText("fleet.reservations.marginValue", {
                              weight: formatReservationGrams(data.margin.margin_g, locale),
                            })}
                          </h3>
                          <p className="text-sm text-muted-foreground">
                            {uiText("fleet.reservations.marginHelp")}
                          </p>
                        </div>
                        {edit?.kind !== "margin" && (
                          <Button
                            id={`${reviewId}-margin`}
                            size="sm"
                            variant="outline"
                            disabled={!canAct || edit !== null}
                            onClick={(event) =>
                              beginEdit({ kind: "margin", base: data.margin }, event.currentTarget)
                            }
                          >
                            {uiText("fleet.reservations.editMargin")}
                          </Button>
                        )}
                      </div>
                      {edit?.kind === "margin" && (
                        <form
                          className="space-y-2"
                          noValidate
                          onSubmit={(event) => {
                            event.preventDefault();
                            if (parsedMargin !== null)
                              void write(
                                () => commands.saveMargin(parsedMargin, edit.base.etag),
                                "marginSaved",
                              );
                          }}
                        >
                          <div
                            ref={focusEditor}
                            tabIndex={-1}
                            className="flex flex-wrap items-center gap-2 outline-none"
                          >
                            <label htmlFor={marginInput}>
                              {uiText("fleet.reservations.marginField")}
                            </label>
                            <Input
                              id={marginInput}
                              aria-invalid={invalidMargin || undefined}
                              aria-describedby={invalidMargin ? `${marginInput}-error` : undefined}
                              inputMode="decimal"
                              value={marginText}
                              disabled={busy || expired}
                              onChange={(event) => setMarginText(event.target.value)}
                            />
                          </div>
                          {invalidMargin && (
                            <p id={`${marginInput}-error`} className="text-sm text-destructive">
                              {uiText("Enter zero or a positive amount.")}
                            </p>
                          )}
                          <div className="flex flex-wrap gap-2">
                            <Button
                              type="submit"
                              size="sm"
                              disabled={
                                !canAct || blocked || parsedMargin === null || !editMatchesRead
                              }
                            >
                              {uiText("fleet.reservations.saveMargin")}
                            </Button>
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              disabled={busy}
                              onClick={() => stopEdit()}
                            >
                              {uiText("Cancel")}
                            </Button>
                          </div>
                        </form>
                      )}
                    </section>
                    {!!data.accounting.length && (
                      <section className="space-y-2 rounded-md border border-border p-3 text-sm">
                        <h3 className="font-semibold">{uiText("fleet.reservations.accounting")}</h3>
                        <ul className="divide-y divide-border">
                          {data.accounting.map((item) => {
                            const active =
                              edit?.kind === "account" && edit.base.attempt_id === item.attempt_id
                                ? edit
                                : null;
                            return (
                              <li key={item.attempt_id} className="space-y-2 py-2">
                                <div className="flex flex-wrap items-start justify-between gap-2">
                                  <div>
                                    <p className="font-medium">
                                      {uiText("fleet.reservations.attempt", {
                                        id: item.attempt_id,
                                      })}
                                    </p>
                                    <p className="text-xs text-muted-foreground">
                                      {[
                                        item.job_id === null
                                          ? null
                                          : uiText("fleet.reservations.job", { id: item.job_id }),
                                        item.file_id === null
                                          ? null
                                          : uiText("fleet.reservations.file", { id: item.file_id }),
                                        contextLabel(item, printers),
                                        ...item.spool_ids.map((id) =>
                                          uiText("Spool {value1}", { value1: String(id) }),
                                        ),
                                      ]
                                        .filter(Boolean)
                                        .join(" · ")}
                                    </p>
                                  </div>
                                  {item.receipt_id !== null ? (
                                    expired || busy ? (
                                      <Button size="sm" variant="outline" disabled>
                                        {uiText("fleet.reservations.reviewReceipt")}
                                      </Button>
                                    ) : (
                                      <Link
                                        href="/settings?section=spoolman"
                                        className={buttonVariants({
                                          variant: "outline",
                                          size: "sm",
                                        })}
                                      >
                                        {uiText("fleet.reservations.reviewReceipt")}
                                      </Link>
                                    )
                                  ) : item.can_account && !active ? (
                                    <Button
                                      id={`${reviewId}-account-${item.attempt_id}`}
                                      size="sm"
                                      variant="outline"
                                      disabled={!canAct || edit !== null}
                                      onClick={(event) =>
                                        beginEdit(
                                          { kind: "account", base: item },
                                          event.currentTarget,
                                        )
                                      }
                                    >
                                      {uiText("fleet.reservations.reviewAccounting")}
                                    </Button>
                                  ) : null}
                                </div>
                                {active && item.receipt_id === null && item.can_account && (
                                  <FleetReservationAccounting
                                    spoolIds={active.base.spool_ids}
                                    localRolls={active.base.local_rolls}
                                    focusRef={focusEditor}
                                    busy={busy}
                                    expired={expired}
                                    blocked={!canAct || blocked || !editMatchesRead}
                                    onSave={(input) =>
                                      void write(
                                        () =>
                                          commands.accountAttempt(
                                            item.attempt_id,
                                            input,
                                            active.base.etag,
                                          ),
                                        "accountingSaved",
                                      )
                                    }
                                    onCancel={() => stopEdit()}
                                  />
                                )}
                              </li>
                            );
                          })}
                        </ul>
                      </section>
                    )}
                  </>
                )}
                {((edit?.kind === "account" &&
                  !data.accounting.some(
                    ({ attempt_id, receipt_id, can_account }) =>
                      attempt_id === edit.base.attempt_id && receipt_id === null && can_account,
                  )) ||
                  (edit?.kind === "reselect" && !focused)) && (
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => stopEdit()}>
                    {uiText("Cancel")}
                  </Button>
                )}
              </>
            )}
          </>
        )}
      </Modal>
      {!denied && (
        <Modal
          open={releaseOpen}
          title={uiText("fleet.reservations.confirmRelease")}
          description={uiText("fleet.reservations.releaseEffect")}
          variant="confirmation"
          onClose={() => {
            if (pendingWrite.current) closeReview();
            else stopEdit();
          }}
          footer={
            <>
              <Button
                ref={releaseCancelButton}
                data-autofocus
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => stopEdit()}
              >
                {uiText("Cancel")}
              </Button>
              <Button
                size="sm"
                loading={busy}
                disabled={!canAct || blocked || !editMatchesRead}
                onClick={() => {
                  if (edit?.kind === "release")
                    void write(
                      () =>
                        commands.decideJob(edit.base.job_id, { action: "release" }, edit.base.etag),
                      "released",
                    );
                }}
              >
                {uiText("fleet.reservations.release")}
              </Button>
            </>
          }
        >
          {focused && (
            <p className="text-sm">
              {jobLabel(focused, jobs)} · {contextLabel(focused, printers)}
            </p>
          )}
          {releaseRecovery && (
            <div className="mt-2 space-y-2">
              {expiryNotice}
              {query.isError && <ErrorState message={uiText("fleet.reservations.readFailed")} />}
              {noticeText()}
              {recheckControl(true)}
            </div>
          )}
        </Modal>
      )}
    </>
  );
}
